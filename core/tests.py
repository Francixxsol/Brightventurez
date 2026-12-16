from decimal import Decimal
from unittest import mock
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import DataVoucher, PriceTable, VoucherBatch, Wallet, WalletTransaction, VTUTransaction
from . import services

User = get_user_model()


def fake_response(code="101", status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = {"code": code}
    r.text = "{}"
    return r


class DataVaultTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("sarah", password="pw12345")
        self.wallet, _ = Wallet.objects.get_or_create(user=self.user)
        self.wallet.balance = Decimal("10000.00")
        self.wallet.save()
        self.plan = PriceTable.objects.create(
            network="MTN", network_id=1, plan_type="SME", plan_name="1GB", duration="7 days",
            vtu_cost=Decimal("400"), my_price=Decimal("450"), plan_code=1001, active=True,
        )

    def buy(self, qty, key=None):
        return services.purchase_voucher_batch(self.user, self.plan, qty, key or uuid.uuid4().hex)

    def balance(self):
        return Wallet.objects.get(user=self.user).balance

    # ---- purchase ----
    @mock.patch("core.services.requests.post")
    def test_bulk_purchase_single_debit_no_api_call(self, post):
        ok, _, batch = self.buy(20)
        self.assertTrue(ok)
        self.assertEqual(self.balance(), Decimal("10000") - Decimal("9000"))
        self.assertEqual(batch.vouchers.count(), 20)
        self.assertEqual(len({v.code for v in batch.vouchers.all()}), 20)
        self.assertEqual(WalletTransaction.objects.filter(user=self.user, transaction_type="debit").count(), 1)
        post.assert_not_called()
        v = batch.vouchers.first()
        self.assertNotEqual(v.pin_hash, "2099")
        self.assertTrue(v.check_pin("2099"))

    def test_duplicate_submit_charges_once(self):
        key = uuid.uuid4().hex
        self.buy(5, key)
        ok, msg, _ = self.buy(5, key)
        self.assertTrue(ok)
        self.assertEqual(self.balance(), Decimal("10000") - Decimal("2250"))
        self.assertEqual(DataVoucher.objects.count(), 5)

    def test_other_user_cannot_reuse_request_key(self):
        key = uuid.uuid4().hex
        self.buy(1, key)
        other = User.objects.create_user("eve", password="pw12345")
        w, _ = Wallet.objects.get_or_create(user=other)
        w.balance = Decimal("5000"); w.save()
        ok, _, batch = services.purchase_voucher_batch(other, self.plan, 1, key)
        self.assertFalse(ok)
        self.assertIsNone(batch)
        self.assertEqual(Wallet.objects.get(user=other).balance, Decimal("5000"))

    def test_insufficient_funds_and_limits(self):
        self.wallet.balance = Decimal("100"); self.wallet.save()
        self.assertFalse(self.buy(1)[0])
        self.assertEqual(DataVoucher.objects.count(), 0)
        self.assertFalse(self.buy(0)[0])
        self.assertFalse(self.buy(101)[0])
        self.assertFalse(services.purchase_voucher_batch(self.user, self.plan, 1, "not-a-valid-key")[0])

    # ---- redemption ----
    def make_voucher(self):
        return self.buy(1)[2].vouchers.get()

    @mock.patch("core.services.requests.post", return_value=fake_response("101"))
    def test_guest_redeem_with_default_pin_once_only(self, post):
        v = self.make_voucher()
        bal = self.balance()
        ok, _, _ = services.redeem_data_voucher(v.code, "2099", "08031234567")
        self.assertTrue(ok)
        v.refresh_from_db()
        self.assertEqual(v.status, DataVoucher.REDEEMED)
        self.assertEqual(v.recipient_phone, "08031234567")
        self.assertIsNone(v.redeemed_by)
        self.assertEqual(self.balance(), bal)  # no second deduction
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["networkId"], "01")
        self.assertEqual(payload["DataPlan"], 1001)
        ok2, _, _ = services.redeem_data_voucher(v.code, "2099", "08031234567")
        self.assertFalse(ok2)
        self.assertEqual(post.call_count, 1)

    @mock.patch("core.services.requests.post", return_value=fake_response("101"))
    def test_wrong_pin_rejected_then_locked(self, post):
        v = self.make_voucher()
        for _ in range(5):
            ok, msg, _ = services.redeem_data_voucher(v.code, "0000", "08031234567")
            self.assertFalse(ok)
        ok, msg, _ = services.redeem_data_voucher(v.code, "2099", "08031234567")
        self.assertFalse(ok)
        self.assertIn("Too many", msg)
        post.assert_not_called()

    @mock.patch("core.services.requests.post", return_value=fake_response("101"))
    def test_registered_user_needs_no_pin_and_custom_pin_works(self, post):
        v = self.make_voucher()
        self.assertTrue(services.set_voucher_pin(v, self.user, "7391"))
        v.refresh_from_db()
        self.assertFalse(services.set_voucher_pin(v, User.objects.create_user("x", password="p"), "1111"))
        self.assertFalse(services.set_voucher_pin(v, self.user, "12ab"))
        self.assertFalse(services.redeem_data_voucher(v.code, "2099", "08031234567")[0])
        ok, _, _ = services.redeem_data_voucher(v.code, "", "+2348031234567", user=self.user)
        self.assertTrue(ok)
        v.refresh_from_db()
        self.assertEqual(v.redeemed_by, self.user)
        self.assertEqual(v.recipient_phone, "08031234567")

    @mock.patch("core.services.requests.post", return_value=fake_response("999", status=502))
    def test_unclear_provider_response_goes_to_review_not_retry(self, post):
        # HTTP 502 = we cannot tell whether data was delivered, so never retry blindly.
        # (A clear provider rejection returns the voucher instead - see tests_voucher_flow.)
        v = self.make_voucher()
        ok, _, _ = services.redeem_data_voucher(v.code, "2099", "08031234567")
        self.assertFalse(ok)
        v.refresh_from_db()
        self.assertEqual(v.status, DataVoucher.REVIEW)
        self.assertFalse(services.redeem_data_voucher(v.code, "2099", "08031234567")[0])
        self.assertEqual(post.call_count, 1)

    @mock.patch("core.services.requests.post", side_effect=services.requests.Timeout("slow"))
    def test_timeout_goes_to_review(self, post):
        v = self.make_voucher()
        self.assertFalse(services.redeem_data_voucher(v.code, "2099", "08031234567")[0])
        v.refresh_from_db()
        self.assertEqual(v.status, DataVoucher.REVIEW)

    def test_invalid_phone_and_unknown_code(self):
        v = self.make_voucher()
        self.assertFalse(services.redeem_data_voucher(v.code, "2099", "12345")[0])
        self.assertFalse(services.redeem_data_voucher("NOPE", "2099", "08031234567")[0])
        v.refresh_from_db()
        self.assertEqual(v.status, DataVoucher.AVAILABLE)

    # ---- views ----
    def test_pages_render_and_are_protected(self):
        for name in ["core:data_vault", "core:voucher_buy", "core:voucher_history"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)
        self.assertEqual(self.client.get(reverse("core:redeem_voucher")).status_code, 200)
        self.client.login(username="sarah", password="pw12345")
        batch = self.buy(2)[2]
        for name in ["core:data_vault", "core:voucher_buy", "core:voucher_history", "core:redeem_voucher"]:
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        v = batch.vouchers.first()
        self.assertEqual(self.client.get(reverse("core:voucher_detail", args=[v.id])).status_code, 200)
        csv_resp = self.client.get(reverse("core:voucher_batch_csv", args=[batch.reference]))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(v.code, csv_resp.content.decode())

    def test_other_users_cannot_see_voucher_or_csv(self):
        batch = self.buy(1)[2]
        v = batch.vouchers.get()
        User.objects.create_user("eve", password="pw12345")
        self.client.login(username="eve", password="pw12345")
        self.assertEqual(self.client.get(reverse("core:voucher_detail", args=[v.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("core:voucher_batch_csv", args=[batch.reference])).status_code, 404)

    @mock.patch("core.services.requests.post", return_value=fake_response("101"))
    def test_public_redeem_view_needs_matching_phone_confirmation(self, post):
        v = self.make_voucher()
        url = reverse("core:redeem_voucher")
        r = self.client.post(url, {"code": v.code, "pin": "2099", "phone": "08031234567", "phone_confirm": "08031234568"})
        self.assertContains(r, "do not match")
        post.assert_not_called()
        r = self.client.post(url, {"code": v.code, "pin": "2099", "phone": "08031234567", "phone_confirm": "08031234567"})
        self.assertContains(r, "Data delivered")
        v.refresh_from_db()
        self.assertEqual(v.status, DataVoucher.REDEEMED)

    def test_preview_reveals_no_owner_info(self):
        v = self.make_voucher()
        r = self.client.get(reverse("core:voucher_preview"), {"code": v.code})
        body = r.content.decode()
        self.assertIn("MTN", body)
        self.assertNotIn("sarah", body)


# ===================== Registration / PWA / UI additions =====================
from .models import UserProfile


class RegistrationFlowTests(TestCase):
    url = "/register/"

    def data(self, **kw):
        d = {"username": "newbie", "email": "n@example.com", "phone": "0803 123 4567",
             "password": "Str0ngPass!", "password2": "Str0ngPass!"}
        d.update(kw)
        return d

    def test_register_requires_phone(self):
        r = self.client.post(self.url, self.data(phone=""))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="newbie").exists())

    def test_invalid_and_duplicate_phone_rejected(self):
        self.assertEqual(self.client.post(self.url, self.data(phone="12345")).status_code, 200)
        self.assertFalse(User.objects.filter(username="newbie").exists())
        self.client.post(self.url, self.data())
        r = self.client.post(self.url, self.data(username="other", email="o@example.com", phone="+2348031234567"))
        self.assertContains(r, "already registered")
        self.assertFalse(User.objects.filter(username="other").exists())

    def test_success_goes_to_login_without_logging_in(self):
        r = self.client.post(self.url, self.data())
        self.assertRedirects(r, reverse("core:login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)          # not logged in
        user = User.objects.get(username="newbie")
        self.assertTrue(user.check_password("Str0ngPass!"))
        self.assertEqual(user.profile.phone, "08031234567")             # normalised
        self.assertTrue(Wallet.objects.filter(user=user).exists())
        page = self.client.get(reverse("core:login"))
        self.assertContains(page, "Please log in")
        # the dashboard is still protected until they actually log in
        self.assertEqual(self.client.get(reverse("core:dashboard")).status_code, 302)
        self.assertTrue(self.client.login(username="newbie", password="Str0ngPass!"))

    def test_register_page_shows_phone_field(self):
        self.assertContains(self.client.get(self.url), 'name="phone"')


class PwaAndUiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("sarah", password="pw12345")
        w, _ = Wallet.objects.get_or_create(user=self.user)
        w.balance = Decimal("10000"); w.save()
        self.plan = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="1GB",
                                              duration="7 days", vtu_cost=Decimal("400"), my_price=Decimal("450"), plan_code=1001)

    def test_manifest_valid(self):
        r = self.client.get("/manifest.webmanifest")
        self.assertEqual(r.status_code, 200)
        self.assertIn("manifest+json", r["Content-Type"])
        m = r.json()
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(any(i["sizes"] == "512x512" for i in m["icons"]))
        self.assertTrue(any(i["sizes"] == "192x192" for i in m["icons"]))

    def test_service_worker_at_root_scope(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r["Content-Type"])
        self.assertEqual(r["Service-Worker-Allowed"], "/")
        body = r.content.decode()
        self.assertIn('req.method !== "GET"', body)       # never intercepts POSTs
        self.assertIn("/offline/", body)

    def test_offline_page_and_base_links(self):
        self.assertContains(self.client.get("/offline/"), "You're offline")
        home = self.client.get("/")
        self.assertContains(home, 'rel="manifest"')
        self.assertContains(home, "serviceWorker")

    def test_dashboard_has_data_voucher_button(self):
        self.client.login(username="sarah", password="pw12345")
        r = self.client.get(reverse("core:dashboard"))
        self.assertContains(r, reverse("core:data_vault"))
        self.assertContains(r, "Data Voucher")

    @mock.patch("core.services.requests.post", return_value=fake_response("101"))
    def test_confetti_on_redeem_success_only(self, post):
        self.client.login(username="sarah", password="pw12345")
        v = services.purchase_voucher_batch(self.user, self.plan, 1, uuid.uuid4().hex)[2].vouchers.get()
        self.client.logout()
        url = reverse("core:redeem_voucher")
        self.assertNotContains(self.client.get(url), "launchConfetti());")
        bad = self.client.post(url, {"code": v.code, "pin": "0000", "phone": "08031234567", "phone_confirm": "08031234567"})
        self.assertNotContains(bad, "launchConfetti());")
        ok = self.client.post(url, {"code": v.code, "pin": "2099", "phone": "08031234567", "phone_confirm": "08031234567"})
        self.assertContains(ok, "launchConfetti());")

    def test_confetti_after_voucher_purchase(self):
        self.client.login(username="sarah", password="pw12345")
        page = self.client.get(reverse("core:voucher_buy"))
        key = page.context["request_key"]
        r = self.client.post(reverse("core:voucher_buy"), {"network": "MTN", "data_type": "SME", "plan_id": self.plan.id, "quantity": 2, "request_key": key}, follow=True)
        self.assertContains(r, 'class="vault-success"')
        self.assertContains(r, "launchConfetti")
        # a plain visit to the vault later has no confetti trigger element
        again = self.client.get(reverse("core:data_vault"))
        self.assertNotContains(again, 'class="vault-success"')
