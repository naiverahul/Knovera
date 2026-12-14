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

    def test_staff_gets_no_owner_rights(self):
        self.client.get("/sso/", {"t": token(u="clerk", su=False)})
        self.assertFalse(User.objects.get(username="clerk").is_superuser)

    def test_bad_token_goes_to_login(self):
        r = self.client.get("/sso/", {"t": "forged"})
        self.assertRedirects(r, "/login/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_refused(self):
        User.objects.create(username="gone", is_active=False)
        self.client.get("/sso/", {"t": token(u="gone", su=True)})
        self.assertNotIn("_auth_user_id", self.client.session)

    @override_settings(SSO_KEY="")
    def test_off_without_key(self):
        self.assertEqual(self.client.get("/sso/", {"t": token(u="x")}).status_code, 404)
