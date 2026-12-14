from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from core.models import Party, Product


@override_settings(ERP_CONTROL=True, ERP_URL="/", TWO_FACTOR_ENABLED=False)
class ErpControlTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("director", password="pw-123456")
        self.client.force_login(self.owner)
        self.dealer = Party.objects.create(name="Sharma", party_type="customer", erp_id=7)
        self.supplier = Party.objects.create(name="Hindalco", party_type="supplier", erp_id=8)
        self.local = Party.objects.create(name="Walk-in", party_type="customer")
        self.wire = Product.objects.create(name="1.5 FR", stage="finished", erp_id=11)

    def test_sign_in_only_through_erp(self):
        self.client.logout()
        self.assertRedirects(self.client.get("/login/"), "/open-accounts/", fetch_redirect_response=False)
        self.assertRedirects(
            self.client.post("/login/", {"username": "director", "password": "pw-123456"}),
            "/open-accounts/", fetch_redirect_response=False,
        )
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_logout_returns_to_erp(self):
        self.assertRedirects(self.client.post("/logout/"), "/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_people_are_view_only(self):
        self.assertEqual(self.client.get("/settings/users/").status_code, 200)
        self.assertRedirects(self.client.get("/settings/users/new/"), "/settings/users/",
                             fetch_redirect_response=False)
        r = self.client.post(f"/settings/users/{self.owner.pk}/delete/")
        self.assertRedirects(r, "/settings/users/", fetch_redirect_response=False)
        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())

    def test_masters_are_edited_in_erp(self):
        self.assertRedirects(self.client.get("/parties/new/?type=supplier"), "/masters/suppliers/new/",
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/parties/new/"), "/masters/dealers/new/",
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get("/products/new/"), "/masters/products/new/",
                             fetch_redirect_response=False)
        self.assertEqual(self.client.get(f"/parties/{self.dealer.pk}/edit/").status_code, 200)
        self.assertRedirects(self.client.get(f"/parties/{self.dealer.pk}/edit/?mode=edit"),
                             "/masters/dealers/7/", fetch_redirect_response=False)
        self.assertRedirects(self.client.post(f"/parties/{self.supplier.pk}/delete/"),
                             "/masters/suppliers/8/", fetch_redirect_response=False)
        self.assertTrue(Party.objects.filter(pk=self.supplier.pk).exists())
        self.assertRedirects(self.client.get(f"/products/{self.wire.pk}/edit/?mode=edit"),
                             "/masters/products/11/", fetch_redirect_response=False)

    def test_local_rows_stay_editable(self):
        self.assertEqual(self.client.get(f"/parties/{self.local.pk}/edit/?mode=edit").status_code, 200)

    @override_settings(ERP_CONTROL=False)
    def test_off_by_default(self):
        self.assertEqual(self.client.get("/settings/users/new/").status_code, 200)
