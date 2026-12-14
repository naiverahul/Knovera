"""When this app is the Accounts tab of Orflax ERP, the ERP is in charge of
people and masters (STOCKFLOW_ERP_CONTROL=1):

- Sign-in happens only in the ERP; its Accounts button signs people in here.
- Who may use which screen is ticked on the ERP's Team & Access page and sent
  over on every open, so the user manager here is view-only.
- Dealers, suppliers and products are created and edited in the ERP. Rows
  copied from the ERP open read-only here; New and Edit go to the ERP screen.
"""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

LOGIN_URLS = frozenset({"login", "two-factor-verify", "two-factor-setup"})
PEOPLE_WRITE_URLS = frozenset({
    "user-new", "user-edit", "user-delete", "user-2fa-reset", "two-factor-disable", "recovery-codes",
})


def enabled() -> bool:
    return getattr(settings, "ERP_CONTROL", False)


def erp_url(path: str = "") -> str:
    return getattr(settings, "ERP_URL", "/").rstrip("/") + "/" + path.lstrip("/")


def _party_url(party=None, kind="") -> str:
    if party is not None:
        kind = "supplier" if party.party_type == "supplier" else "customer"
    section = "suppliers" if kind == "supplier" else "dealers"
    return erp_url(f"masters/{section}/{party.erp_id}/" if party is not None else f"masters/{section}/new/")


def _product_url(product=None) -> str:
    return erp_url(f"masters/products/{product.erp_id}/" if product is not None else "masters/products/new/")


def _writing(request) -> bool:
    return request.method == "POST" or request.GET.get("mode") in ("edit", "new")


class ErpControlMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not enabled():
            return None
        name = getattr(request.resolver_match, "url_name", None)
        if name in LOGIN_URLS:
            return redirect(erp_url("open-accounts/"))
        if name == "logout":
            logout(request)
            return redirect(erp_url())
        if name in PEOPLE_WRITE_URLS:
            messages.info(request, "People, passwords and access are managed in Orflax ERP: Admin, Team & Access.")
            return redirect("user-list")
        if name == "user-list" and request.method == "GET":
            messages.info(request, "View only. Add people and set what they see in Orflax ERP: Admin, Team & Access.")
            return None
        return self._masters(request, name, view_kwargs)

    def _masters(self, request, name, kwargs):
        from .models import Party, Product

        if name == "party-new":
            return redirect(_party_url(kind=request.GET.get("type", "")))
        if name == "product-new":
            return redirect(_product_url())
        if name in ("party-edit", "party-delete"):
            party = Party.objects.filter(pk=kwargs.get("pk"), erp_id__isnull=False).first()
            if party and (name == "party-delete" or _writing(request)):
                return redirect(_party_url(party))
        if name in ("product-edit", "product-delete"):
            product = Product.objects.filter(pk=kwargs.get("pk"), erp_id__isnull=False).first()
            if product and (name == "product-delete" or _writing(request)):
                return redirect(_product_url(product))
        return None
