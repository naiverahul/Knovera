from django.contrib.auth.models import User
from django.core import signing
from django.test import TestCase, override_settings

KEY = "test-sso-key"


def token(**data):
    return signing.dumps(data, key=KEY, salt="orflax-accounts-sso")


@override_settings(SSO_KEY=KEY, TWO_FACTOR_ENABLED=False)
class SsoLoginTests(TestCase):
    def test_owner_from_erp_lands_signed_in(self):
        r = self.client.get("/sso/", {"t": token(u="director", su=True, fn="Ravi")})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        user = User.objects.get(username="director")
        self.assertTrue(user.is_superuser)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_staff_gets_erp_ticks_and_no_owner_rights(self):
        from core.access import granted_keys

        User.objects.create(username="clerk", is_superuser=True)
        self.client.get("/sso/", {"t": token(u="clerk", su=False, k=["bills", "receipts", "no.such.key"])})
        clerk = User.objects.get(username="clerk")
        self.assertFalse(clerk.is_superuser)
        self.assertEqual(granted_keys(clerk), frozenset({"bills", "receipts"}))
        self.assertEqual(self.client.get("/bills/").status_code, 200)
        self.assertEqual(self.client.get("/purchases/").status_code, 302)

    def test_bad_token_goes_to_login(self):
        r = self.client.get("/sso/", {"t": "forged"})
        self.assertRedirects(r, "/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_erp_token_reactivates_a_user_the_sync_blocked(self):
        User.objects.create(username="back", is_active=False)
        self.client.get("/sso/", {"t": token(u="back", su=True)})
        self.assertTrue(User.objects.get(username="back").is_active)
        self.assertIn("_auth_user_id", self.client.session)

    def test_erp_gate_button_lands_on_gate_scan(self):
        from django.urls import reverse

        r = self.client.get("/sso/", {"t": token(u="guard", su=False, k=["gate"], to="gate")})
        self.assertRedirects(r, reverse("gate-scan-page"), fetch_redirect_response=False)
        r = self.client.get("/sso/", {"t": token(u="guard", su=False, k=["gate"], to="/evil/")})
        self.assertRedirects(r, "/", fetch_redirect_response=False)

    @override_settings(SSO_KEY="")
    def test_off_without_key(self):
        self.assertEqual(self.client.get("/sso/", {"t": token(u="x")}).status_code, 404)
