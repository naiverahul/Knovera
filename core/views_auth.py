"""Login with Google Authenticator, trusted computers, and the device list.

Login is two steps once 2FA is on: password first, then the 6-digit code from
the Authenticator app — unless this computer was remembered earlier.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth import views as auth_views
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import security, totp, two_factor_policy
from .models import TrustedDevice, TwoFactorDevice, UserSession

PENDING_USER_KEY = "pending_2fa_user"
PENDING_AT_KEY = "pending_2fa_started"
PENDING_NEXT_KEY = "pending_2fa_next"
PENDING_FAILS_KEY = "pending_2fa_fails"
PENDING_MAX_AGE = 300  # seconds to finish the code step
MAX_CODE_ATTEMPTS = 5


def owner_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        from .access import has_access

        need = "devices" if request.resolver_match and request.resolver_match.url_name == "device-list" else "users"
        if not has_access(request.user, need):
            messages.error(request, "You do not have access to that screen.")
            return redirect("dashboard")
        return view(request, *args, **kwargs)

    return wrapped


def _clear_pending(session):
    for key in (PENDING_USER_KEY, PENDING_AT_KEY, PENDING_NEXT_KEY, PENDING_FAILS_KEY):
        session.pop(key, None)


def _issuer() -> str:
    from django.conf import settings

    return getattr(settings, "APP_DISPLAY_NAME", "Orflax ERP")


# ---------------------------------------------------------------- login

class StockflowLoginView(auth_views.LoginView):
    """Password step. Hands over to the code step when 2FA is on and this
    computer is not already trusted."""

    template_name = "core/login.html"

    def get_template_names(self):
        from .mobile_host import wants_mobile_chrome

        if wants_mobile_chrome(self.request):
            return ["core/mobile/login.html"]
        return [self.template_name]

    def get_success_url(self):
        from .mobile_host import post_login_path

        return post_login_path(self.request)

    def get_default_redirect_url(self):
        from .mobile_host import post_login_path

        return post_login_path(self.request)

    def post(self, request, *args, **kwargs):
        left = security.login_lockout_seconds(request, request.POST.get("username", ""))
        if left:
            # Do not even check the password while locked out.
            context = self.get_context_data(form=self.get_form_class()(request))
            context["lockout_message"] = (
                f"Too many failed sign-ins. Try again in {max(left // 60, 1)} minute(s)."
            )
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        username = self.request.POST.get("username", "")
        if not security.login_lockout_seconds(self.request, username):
            security.note_login_failure(self.request, username)
        return super().form_invalid(form)

    def form_valid(self, form):
        user = form.get_user()
        security.clear_login_failures(self.request, user.get_username())
        trusted = security.find_trusted_device(self.request, user)
        if two_factor_policy.login_needs_verification(user) and not trusted:
            self.request.session[PENDING_USER_KEY] = user.pk
            self.request.session[PENDING_AT_KEY] = timezone.now().isoformat()
            self.request.session[PENDING_FAILS_KEY] = 0
            self.request.session[PENDING_NEXT_KEY] = self.get_success_url()
            return redirect("two-factor-verify")

        auth_login(self.request, user)
        if trusted:
            security.touch_trusted_device(trusted)
        security.record_session(self.request, user, trusted)
        return redirect(self.get_success_url())


SSO_MAX_AGE = 60  # seconds the ERP's hand-over link stays valid
# Pages the ERP may open directly ("to" in the token). Access ticks still apply there.
SSO_LANDING = {"gate": "gate-scan-page", "booking-sale": "booking-list", "booking-purchase": "booking-list"}
SSO_LANDING_QUERY = {"booking-sale": "?kind=sale", "booking-purchase": "?kind=purchase"}


def sso_login(request):
    """Sign in a person sent over from Orflax ERP with a signed token."""
    from django.conf import settings
    from django.core import signing
    from django.http import Http404

    key = getattr(settings, "SSO_KEY", "")
    if not key:
        raise Http404
    try:
        data = signing.loads(
            request.GET.get("t", ""), key=key, salt="orflax-accounts-sso", max_age=SSO_MAX_AGE,
        )
    except signing.BadSignature:
        messages.error(request, "That link from the ERP has expired. Open Accounts again.")
        return redirect("login")

    username = (data.get("u") or "").strip()
    if not username:
        return redirect("login")
    user, created = User.objects.get_or_create(username=username)
    # The ERP only signs a token for someone it lets into Accounts right now.
    user.is_active = True
    if created:
        user.set_unusable_password()
    user.first_name = data.get("fn") or user.first_name
    user.last_name = data.get("ln") or user.last_name
    user.email = data.get("em") or user.email
    owner = bool(data.get("su"))
    user.is_superuser = user.is_staff = owner
    user.save()
    if not owner:
        from .access import ALL_KEYS
        from .models import UserAccess

        keys = sorted(k for k in data.get("k") or [] if k in ALL_KEYS)
        UserAccess.objects.update_or_create(user=user, defaults={"keys": keys})

    auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    security.record_session(request, user)
    _sync_from_erp()
    to = data.get("to") or ""
    name = SSO_LANDING.get(to, "dashboard")
    return redirect(reverse(name) + SSO_LANDING_QUERY.get(to, ""))


def _sync_from_erp():
    """Pick up ERP changes made since the last timed sync. Never blocks login."""
    import logging

    from . import erp_sync

    if not erp_sync.configured():
        return
    try:
        erp_sync.run()
    except Exception:
        logging.getLogger(__name__).exception("ERP sync on Accounts open failed")


@login_required
def experience_choose(request):
    """After login: Mobile PWA or desktop ERP. Optional long-lived cookie."""
    from .mobile_host import DESKTOP, MOBILE, apply_experience, experience_path

    if request.method == "POST":
        choice = (request.POST.get("experience") or "").strip()
        if choice not in {MOBILE, DESKTOP}:
            return render(request, "core/experience_choose.html", {
                "error": "Pick Mobile or Desktop.",
            }, status=400)
        remember = request.POST.get("remember") == "1"
        response = redirect(experience_path(choice))
        apply_experience(request, response, choice, remember)
        return response
    return render(request, "core/experience_choose.html")


def two_factor_verify(request):
    """Second login step: 6-digit Authenticator code or a recovery code."""
    if not two_factor_policy.is_enabled():
        return redirect("login")

    user_id = request.session.get(PENDING_USER_KEY)
    started = request.session.get(PENDING_AT_KEY)
    if not user_id or not started:
        return redirect("login")

    age = (timezone.now() - timezone.datetime.fromisoformat(started)).total_seconds()
    if age > PENDING_MAX_AGE:
        _clear_pending(request.session)
        messages.error(request, "Login timed out. Please sign in again.")
        return redirect("login")

    user = User.objects.filter(pk=user_id, is_active=True).first()
    device = security.active_device(user) if user else None
    if not device:
        _clear_pending(request.session)
        return redirect("login")

    error = ""
    if request.method == "POST":
        entered = request.POST.get("code", "")
        counter = totp.verify(device.secret, entered, after_counter=device.last_counter)
        used_recovery = False
        if counter is None:
            used_recovery = security.consume_recovery_code(user, entered)

        if counter is not None or used_recovery:
            if counter is not None:
                device.last_counter = counter
            device.last_used_at = timezone.now()
            device.save(update_fields=["last_counter", "last_used_at"])

            from .mobile_host import post_login_path

            _clear_pending(request.session)
            auth_login(request, user)
            response = redirect(post_login_path(request))

            trusted = None
            if request.POST.get("remember"):
                trusted = security.remember_device(request, response, user)
            security.record_session(request, user, trusted)

            if used_recovery:
                left = security.unused_recovery_count(user)
                messages.warning(
                    request,
                    f"Recovery code used. {left} left — generate new ones from Security.",
                )
            return response

        fails = request.session.get(PENDING_FAILS_KEY, 0) + 1
        request.session[PENDING_FAILS_KEY] = fails
        if fails >= MAX_CODE_ATTEMPTS:
            _clear_pending(request.session)
            messages.error(request, "Too many wrong codes. Please sign in again.")
            return redirect("login")
        error = f"Wrong code. {MAX_CODE_ATTEMPTS - fails} attempt(s) left."

    from .mobile_host import wants_mobile_chrome

    tpl = "core/mobile/verify.html" if wants_mobile_chrome(request) else "core/two_factor_verify.html"
    return render(request, tpl, {
        "username": user.username,
        "error": error,
        "trust_days": security.TRUSTED_DEVICE_DAYS,
    })


# ---------------------------------------------------------------- setup

@login_required
def two_factor_setup(request):
    """Show the QR code, then confirm it with a code from the phone."""
    from .views import _qr_data_uri

    if not two_factor_policy.is_enabled():
        messages.info(request, "Google Authenticator is off in this environment.")
        return redirect("security-home")

    from .mobile_host import post_login_path, wants_mobile_chrome

    mobile = wants_mobile_chrome(request)
    setup_url = reverse("two-factor-setup") + ("?next=/app/" if mobile else "")
    continue_url = post_login_path(request)

    device = TwoFactorDevice.objects.filter(user=request.user).first()
    if device and device.is_active:
        return redirect(continue_url)
    if not device:
        device = TwoFactorDevice.objects.create(user=request.user, secret=totp.random_secret())

    error = ""
    if request.method == "POST":
        if request.POST.get("regenerate"):
            device.secret = totp.random_secret()
            device.save(update_fields=["secret"])
            return redirect(setup_url)

        counter = totp.verify(device.secret, request.POST.get("code", ""))
        if counter is None:
            error = "That code did not match. Check the phone clock and try the next code."
        else:
            device.confirmed_at = timezone.now()
            device.last_counter = counter
            device.last_used_at = timezone.now()
            device.save(update_fields=["confirmed_at", "last_counter", "last_used_at"])
            codes = security.generate_recovery_codes(request.user)
            messages.success(request, "Google Authenticator is now protecting this account.")
            recovery_tpl = (
                "core/mobile/recovery.html" if mobile else "core/recovery_codes.html"
            )
            return render(request, recovery_tpl, {
                "codes": codes,
                "fresh": True,
                "continue_url": continue_url,
            })

    uri = totp.provisioning_uri(device.secret, request.user.username, _issuer())
    setup_tpl = "core/mobile/setup.html" if mobile else "core/two_factor_setup.html"
    return render(request, setup_tpl, {
        "secret": device.secret,
        "qr": _qr_data_uri(uri),
        "error": error,
        "mandatory": two_factor_policy.owner_mandatory(request.user),
        "continue_next": "/app/" if mobile else reverse("experience-choose"),
    })


@login_required
@require_POST
def two_factor_disable(request):
    device = security.active_device(request.user)
    if not device:
        return redirect("security-home")
    if two_factor_policy.owner_mandatory(request.user):
        messages.error(request, "This account must keep Google Authenticator switched on.")
        return redirect("security-home")
    if totp.verify(device.secret, request.POST.get("code", ""), after_counter=device.last_counter) is None:
        messages.error(request, "Enter a valid Authenticator code to switch 2FA off.")
        return redirect("security-home")

    TwoFactorDevice.objects.filter(user=request.user).delete()
    request.user.recovery_codes.all().delete()
    TrustedDevice.objects.filter(user=request.user, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    messages.success(request, "Two-factor authentication switched off.")
    return redirect("security-home")


@login_required
@require_POST
def recovery_codes_regenerate(request):
    device = security.active_device(request.user)
    if not device:
        return redirect("security-home")
    if totp.verify(device.secret, request.POST.get("code", ""), after_counter=device.last_counter) is None:
        messages.error(request, "Enter a valid Authenticator code to get new recovery codes.")
        return redirect("security-home")
    codes = security.generate_recovery_codes(request.user)
    return render(request, "core/recovery_codes.html", {"codes": codes, "fresh": False})


# ---------------------------------------------------------------- devices

@login_required
def security_home(request):
    """My security: 2FA state, my remembered computers, my active logins."""
    device = TwoFactorDevice.objects.filter(user=request.user).first()
    trusted = TrustedDevice.objects.filter(user=request.user, revoked_at__isnull=True).filter(
        expires_at__gt=timezone.now()
    )
    sessions = UserSession.objects.filter(user=request.user).select_related("trusted_device")
    return render(request, "core/security_home.html", {
        "device": device,
        "trusted_devices": trusted,
        "sessions": sessions,
        "current_session_key": request.session.session_key,
        "recovery_left": security.unused_recovery_count(request.user),
        "mandatory": two_factor_policy.owner_mandatory(request.user),
        "trust_days": security.TRUSTED_DEVICE_DAYS,
        "two_factor_enabled": two_factor_policy.is_enabled(),
    })


@owner_required
def device_list(request):
    """Every device the company account is signed in on, across all users."""
    sessions = (
        UserSession.objects.select_related("user", "trusted_device")
        .order_by("-last_seen_at")
    )
    trusted = (
        TrustedDevice.objects.select_related("user")
        .filter(revoked_at__isnull=True, expires_at__gt=timezone.now())
        .order_by("-last_used_at")
    )
    two_fa = {d.user_id: d for d in TwoFactorDevice.objects.filter(confirmed_at__isnull=False)}
    users = User.objects.filter(is_active=True).order_by("username")
    rows = [{
        "user": u,
        "two_factor": two_fa.get(u.pk),
        "sessions": sum(1 for s in sessions if s.user_id == u.pk),
    } for u in users]
    return render(request, "core/device_list.html", {
        "sessions": sessions,
        "trusted_devices": trusted,
        "rows": rows,
        "current_session_key": request.session.session_key,
    })


@login_required
@require_POST
def session_revoke(request, pk):
    record = get_object_or_404(UserSession, pk=pk)
    if record.user_id != request.user.pk and not security.is_owner(request.user):
        messages.error(request, "You can only sign out your own devices.")
        return redirect("security-home")
    was_self = record.session_key == request.session.session_key
    security.end_session(record)
    if was_self:
        return redirect("login")
    messages.success(request, "That device has been signed out.")
    return redirect(request.POST.get("back") or "security-home")


@login_required
@require_POST
def session_revoke_others(request):
    count = security.end_all_sessions(request.user, keep_session_key=request.session.session_key)
    messages.success(request, f"Signed out {count} other device(s).")
    return redirect("security-home")


@login_required
@require_POST
def trusted_device_revoke(request, pk):
    device = get_object_or_404(TrustedDevice, pk=pk)
    if device.user_id != request.user.pk and not security.is_owner(request.user):
        messages.error(request, "You can only forget your own computers.")
        return redirect("security-home")
    security.revoke_trusted_device(device)
    messages.success(request, "Computer forgotten — it will ask for a code next time.")
    return redirect(request.POST.get("back") or "security-home")


@owner_required
@require_POST
def user_two_factor_reset(request, pk):
    """Owner rescue when a user loses their phone: wipe 2FA so they set it up again."""
    target = get_object_or_404(User, pk=pk)
    TwoFactorDevice.objects.filter(user=target).delete()
    target.recovery_codes.all().delete()
    TrustedDevice.objects.filter(user=target, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    security.end_all_sessions(target)
    messages.success(
        request,
        f"2FA reset for {target.username}. They must scan a new QR code at next login.",
    )
    return redirect("user-list")
