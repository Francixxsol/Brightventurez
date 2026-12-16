"""
Data Vault <-> Buy Data alignment, redemption safety, seed command and About page.
Run with:  python manage.py test core.tests_voucher_flow
"""
import re
import uuid
from decimal import Decimal
from unittest import mock

import requests
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from urllib3.exceptions import MaxRetryError, NewConnectionError

from . import services
from .admin import DataVoucherAdmin
from .models import DataVoucher, PriceTable, VoucherBatch, VTUTransaction, Wallet

User = get_user_model()
FAST_HASH = override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])


def provider(code="101", status=200, body=None):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body if body is not None else {"code": code, "message": "x"}
    r.text = "{}"
    return r


def fund(user, amount):
    Wallet.objects.update_or_create(user=user, defaults={"balance": Decimal(amount)})


def balance(user):
    return Wallet.objects.get(user=user).balance


@FAST_HASH
class VoucherBuyMatchesBuyDataTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("sarah", password="pw12345Z")
        fund(self.user, 20000)
        self.sme = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="1GB (SME) - 30days",
                                             duration="30 days", vtu_cost=550, my_price=Decimal("610"), plan_code=57)
        self.gift = PriceTable.objects.create(network="MTN", network_id=1, plan_type="GIFTING", plan_name="500MB (GIFTING) - 7days",
                                              duration="7 days", vtu_cost=375, my_price=Decimal("480"), plan_code=65)
        self.off = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="OLD plan", duration="",
                                             vtu_cost=1, my_price=Decimal("100"), plan_code=1, active=False)
        self.client.login(username="sarah", password="pw12345Z")

    def options(self, html, select_name):
        block = re.search(r'<select name="%s".*?</select>' % select_name, html, re.S).group(0)
        return re.findall(r'<option value="([^"]*)"', block)

    def test_pickers_are_identical_on_both_pages(self):
        buy = self.client.get(reverse("core:buy_data")).content.decode()
        vch = self.client.get(reverse("core:voucher_buy")).content.decode()
        for sel in ("network", "data_type"):
            self.assertEqual(self.options(buy, sel), self.options(vch, sel), sel)
        self.assertIn('data-net-picker="network"', vch)          # same network buttons as Buy Data
        self.assertEqual(self.options(vch, "plan_id"), [""])      # plan list is filled from /get_plans/ just like Buy Data
        self.assertIn("get_plans", vch)
        self.assertIn(reverse("core:get_plans"), vch)

    def test_get_plans_only_lists_active_plans(self):
        r = self.client.get(reverse("core:get_plans"), {"network": "MTN", "data_type": "sme"}).json()
        self.assertEqual([p["id"] for p in r["plans"]], [self.sme.id])

    def test_purchase_with_network_type_plan(self):
        page = self.client.get(reverse("core:voucher_buy"))
        key = page.context["request_key"]
        r = self.client.post(reverse("core:voucher_buy"), {"network": "MTN", "data_type": "SME", "plan_id": self.sme.id,
                                                           "quantity": 20, "request_key": key}, follow=True)
        self.assertRedirects(r, reverse("core:data_vault"))
        self.assertEqual(balance(self.user), Decimal("20000") - Decimal("12200"))     # 20 x 610, charged once
        batch = VoucherBatch.objects.get()
        self.assertEqual((batch.quantity, batch.total_amount), (20, Decimal("12200.00")))
        v = batch.vouchers.first()
        self.assertEqual((v.network, v.plan_type, v.plan_code, v.network_id), ("MTN", "SME", 57, 1))
        self.assertContains(r, "vault-success")

    def test_wrong_combinations_are_rejected_and_nothing_is_charged(self):
        url = reverse("core:voucher_buy")
        key = uuid.uuid4().hex
        bad = [
            {"network": "GLO", "data_type": "SME", "plan_id": self.sme.id},        # plan belongs to MTN
            {"network": "MTN", "data_type": "CG", "plan_id": self.sme.id},         # wrong data type
            {"network": "MTN", "data_type": "SME", "plan_id": self.off.id},        # inactive plan
            {"network": "SMILE", "data_type": "SME", "plan_id": self.sme.id},      # unsupported network
            {"network": "MTN", "data_type": "SME", "plan_id": "abc"},              # not a number
            {"network": "MTN", "data_type": "SME", "plan_id": ""},                 # nothing picked
            {"network": "", "data_type": "", "plan_id": ""},
        ]
        for data in bad:
            r = self.client.post(url, {**data, "quantity": 2, "request_key": key})
            self.assertEqual(r.status_code, 200, data)                              # re-rendered with the error, no crash
            self.assertEqual(balance(self.user), Decimal("20000"), data)
        self.assertEqual(DataVoucher.objects.count(), 0)

    def test_error_keeps_selection_so_user_does_not_start_over(self):
        r = self.client.post(reverse("core:voucher_buy"), {"network": "MTN", "data_type": "SME", "plan_id": self.sme.id,
                                                           "quantity": 500, "request_key": uuid.uuid4().hex})
        self.assertContains(r, "between 1 and 100")
        st = r.context["state"]
        self.assertEqual((st["network"], st["data_type"], st["plan_id"], st["quantity"]), ("MTN", "SME", str(self.sme.id), 500))

    def test_double_click_with_same_key_charges_once(self):
        key = uuid.uuid4().hex
        data = {"network": "MTN", "data_type": "SME", "plan_id": self.sme.id, "quantity": 3, "request_key": key}
        self.client.post(reverse("core:voucher_buy"), data)
        self.client.post(reverse("core:voucher_buy"), data)
        self.assertEqual(balance(self.user), Decimal("20000") - Decimal("1830"))
        self.assertEqual(DataVoucher.objects.count(), 3)

    def test_insufficient_balance_charges_nothing(self):
        fund(self.user, 100)
        r = self.client.post(reverse("core:voucher_buy"), {"network": "MTN", "data_type": "SME", "plan_id": self.sme.id,
                                                           "quantity": 1, "request_key": uuid.uuid4().hex})
        self.assertContains(r, "Insufficient wallet balance")
        self.assertEqual(balance(self.user), Decimal("100"))


@FAST_HASH
class EverythingTalliesTests(TestCase):
    """Seed -> Buy Data lists it -> voucher buys it -> redemption sends exactly what Buy Data would send."""

    def setUp(self):
        cache.clear()
        call_command("seed_epins_plans", verbosity=0)
        self.user = User.objects.create_user("sarah", password="pw12345Z")
        fund(self.user, 10_000_000)
        self.client.login(username="sarah", password="pw12345Z")

    def test_every_seeded_plan_is_listed_bought_and_redeemed_correctly(self):
        active = list(PriceTable.objects.filter(active=True))
        self.assertEqual(len(active), 66)
        for plan in active:
            listed = self.client.get(reverse("core:get_plans"), {"network": plan.network, "data_type": plan.plan_type}).json()["plans"]
            self.assertIn(plan.id, [p["id"] for p in listed], plan)

            # what Buy Data would send to the provider
            with mock.patch("core.services.requests.post", return_value=provider()) as buy_post:
                r = self.client.post(reverse("core:buy_data"), {"network": plan.network, "plan_id": plan.id, "phone": "08031234567"})
            self.assertEqual(r.status_code, 302)
            expected = buy_post.call_args.kwargs["json"]

            # buy a voucher for the same plan and redeem it
            ok, _, batch = services.purchase_voucher_batch(self.user, plan, 1, uuid.uuid4().hex)
            self.assertTrue(ok, plan)
            v = batch.vouchers.get()
            with mock.patch("core.services.requests.post", return_value=provider()) as redeem_post:
                ok, msg, _ = services.redeem_data_voucher(v.code, "2099", "08031234567")
            self.assertTrue(ok, (plan, msg))
            sent = redeem_post.call_args.kwargs["json"]
            self.assertEqual((sent["networkId"], sent["DataPlan"], sent["MobileNumber"]),
                             (expected["networkId"], expected["DataPlan"], expected["MobileNumber"]), plan)

    def test_no_wallet_money_moves_on_redemption(self):
        plan = PriceTable.objects.get(network="MTN", plan_type="SME", plan_code=1670)
        v = services.purchase_voucher_batch(self.user, plan, 1, uuid.uuid4().hex)[2].vouchers.get()
        before = balance(self.user)
        with mock.patch("core.services.requests.post", return_value=provider()):
            services.redeem_data_voucher(v.code, "2099", "08031234567")
        self.assertEqual(balance(self.user), before)


class SeedCommandTests(TestCase):
    def test_adds_66_plans_with_correct_network_names_and_never_deletes_yours(self):
        keep = PriceTable.objects.create(network="AIRTEL", network_id=4, plan_type="SME", plan_name="Mine", vtu_cost=1,
                                         my_price=Decimal("2"), plan_code=5)
        call_command("seed_epins_plans", verbosity=0)
        self.assertTrue(PriceTable.objects.filter(pk=keep.pk, active=True).exists())
        self.assertEqual(PriceTable.objects.filter(active=True).count(), 67)
        mtn = PriceTable.objects.get(network="MTN", plan_type="SME", plan_code=1670)
        self.assertEqual((mtn.network_id, mtn.vtu_cost, mtn.my_price, mtn.duration, mtn.plan_name),
                         (1, 390, 425, "7 days", "1GB SME"))
        self.assertEqual(PriceTable.objects.get(network="GLO", plan_type="CG", plan_code=95).my_price, 470)
        self.assertEqual(PriceTable.objects.get(network="9MOBILE", plan_type="CG", plan_code=122).network_id, 3)
        self.assertEqual(PriceTable.objects.get(network="AIRTEL", plan_type="SPECIAL", plan_code=86).network_id, 4)

    def test_every_plan_is_profitable_and_unique(self):
        from core.management.commands.seed_epins_plans import PLANS, validate_plans
        validate_plans()
        self.assertEqual(len(PLANS), 66)
        self.assertTrue(all(p[6] > p[5] for p in PLANS))
        self.assertEqual(len({(p[0], p[1], p[4]) for p in PLANS}), 66)

    def test_both_mtn_5gb_corporate_plans_are_kept_apart(self):
        call_command("seed_epins_plans", verbosity=0)
        a = PriceTable.objects.get(network="MTN", plan_type="CG", plan_code=61)
        b = PriceTable.objects.get(network="MTN", plan_type="CG", plan_code=1536)
        self.assertEqual((a.my_price, b.my_price), (1765, 2100))

    def test_rerun_is_harmless_and_keeps_your_edits(self):
        call_command("seed_epins_plans", verbosity=0)
        total = PriceTable.objects.count()
        p = PriceTable.objects.get(network="MTN", plan_type="SME", plan_code=1670)
        p.my_price = Decimal("430"); p.save()
        call_command("seed_epins_plans", verbosity=0)
        self.assertEqual(PriceTable.objects.count(), total)
        p.refresh_from_db(); self.assertEqual(p.my_price, Decimal("430"))
        call_command("seed_epins_plans", "--update", verbosity=0)
        p.refresh_from_db(); self.assertEqual(p.my_price, Decimal("425"))

    def test_old_seeded_plans_are_switched_off_not_deleted(self):
        old = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="1GB (SME) - 30days",
                                        duration="30 days", vtu_cost=550, my_price=Decimal("610"), plan_code=57)
        glo_old = PriceTable.objects.create(network="GLO", network_id=2, plan_type="CG", plan_name="1GB (CG) - 30days",
                                            duration="30 days", vtu_cost=398, my_price=Decimal("480"), plan_code=95)
        holder = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SPECIAL", plan_name="500MB (Special) - 7days",
                                           vtu_cost=0, my_price=Decimal("450"), plan_code=0, active=False)
        call_command("seed_epins_plans", verbosity=0)
        old.refresh_from_db(); self.assertFalse(old.active)
        self.assertFalse(PriceTable.objects.filter(pk=holder.pk).exists())
        glo_old.refresh_from_db()
        self.assertEqual((glo_old.active, glo_old.my_price, glo_old.vtu_cost), (True, 470, 430))
        self.assertEqual(PriceTable.objects.filter(network="GLO", plan_type="CG", plan_code=95).count(), 1)

    def test_keep_old_leaves_them_active(self):
        old = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="1GB (SME) - 30days",
                                        duration="30 days", vtu_cost=550, my_price=Decimal("610"), plan_code=57)
        call_command("seed_epins_plans", "--keep-old", verbosity=0)
        old.refresh_from_db(); self.assertTrue(old.active)

    def test_dry_run_changes_nothing(self):
        call_command("seed_epins_plans", "--dry-run", verbosity=0)
        self.assertEqual(PriceTable.objects.count(), 0)

    def test_public_plans_page_matches_the_database(self):
        call_command("seed_epins_plans", verbosity=0)
        r = self.client.get(reverse("core:plans"))
        self.assertEqual(r.status_code, 200)
        shown = sum(len(n["plans"]) for n in r.context["networks"])
        self.assertEqual(shown, 66)
        glo = next(n for n in r.context["networks"] if n["name"] == "Glo")
        self.assertIn({"plan_type": "CG", "plan_name": "1GB Corporate - 30 days", "our_price": 470}, glo["plans"])
        self.assertContains(r, "1GB Corporate - 30 days")


@FAST_HASH
class RedemptionSafetyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user("sarah", password="pw12345Z")
        fund(self.owner, 50000)
        self.plan = PriceTable.objects.create(network="MTN", network_id=1, plan_type="SME", plan_name="1GB (SME) - 30days",
                                              duration="30 days", vtu_cost=550, my_price=Decimal("610"), plan_code=57)
        self.v = services.purchase_voucher_batch(self.owner, self.plan, 1, uuid.uuid4().hex)[2].vouchers.get()

    def redeem(self, code=None, pin="2099", phone="08031234567", user=None):
        return services.redeem_data_voucher(self.v.code if code is None else code, pin, phone, user=user)

    def reload(self):
        self.v.refresh_from_db(); return self.v

    # ---- messages ----
    @mock.patch("core.services.requests.post", return_value=provider())
    def test_pasted_codes_are_forgiven(self, post):
        messy = "  " + self.v.code[:3].lower() + "-" + self.v.code[3:9].lower() + " " + self.v.code[9:] + "​ "
        ok, msg, _ = self.redeem(code=messy)
        self.assertTrue(ok, msg)
        self.assertEqual(self.reload().status, DataVoucher.REDEEMED)

    @mock.patch("core.services.requests.post", return_value=provider())
    def test_phone_formats_are_normalised(self, post):
        ok, _, _ = self.redeem(phone="+234 803-123-4567")
        self.assertTrue(ok)
        self.assertEqual(self.reload().recipient_phone, "08031234567")
        self.assertEqual(post.call_args.kwargs["json"]["MobileNumber"], "08031234567")

    @mock.patch("core.services.requests.post", return_value=provider())
    def test_each_state_gets_its_own_clear_message(self, post):
        self.assertTrue(self.redeem()[0])
        self.assertEqual(self.redeem()[1], "This voucher has already been redeemed.")
        for status, word in ((DataVoucher.PROCESSING, "being processed"), (DataVoucher.REVIEW, "under review")):
            DataVoucher.objects.filter(pk=self.v.pk).update(status=status)
            self.assertIn(word, self.redeem()[1])
        self.assertEqual(post.call_count, 1)

    @mock.patch("core.services.requests.post")
    def test_bad_input_never_reaches_provider(self, post):
        self.assertFalse(self.redeem(phone="12345")[0])
        self.assertFalse(self.redeem(code="")[0])
        self.assertIn("not found", self.redeem(code="MTNNOPE")[1])
        self.assertIn("Incorrect", self.redeem(pin="1234")[1])
        post.assert_not_called()
        self.assertEqual(self.reload().status, DataVoucher.AVAILABLE)

    # ---- provider outcomes ----
    @mock.patch("core.services.requests.post")
    def test_clear_rejection_returns_voucher_so_it_can_be_retried(self, post):
        post.return_value = provider(code="102")
        ok, msg, _ = self.redeem()
        self.assertFalse(ok)
        self.assertIn("NOT been used", msg)
        v = self.reload()
        self.assertEqual((v.status, v.recipient_phone, v.redeemed_by), (DataVoucher.AVAILABLE, "", None))
        self.assertEqual(VTUTransaction.objects.get().status, "FAILED")
        post.return_value = provider(code="101")                       # provider recovered: same voucher works
        self.assertTrue(self.redeem()[0])
        self.assertEqual(self.reload().status, DataVoucher.REDEEMED)

    @mock.patch("core.services.requests.post")
    def test_server_never_reached_returns_voucher(self, post):
        post.side_effect = requests.exceptions.ConnectionError(
            MaxRetryError(None, "/data/", reason=NewConnectionError(None, "Failed to establish a new connection")))
        self.assertFalse(self.redeem()[0])
        self.assertEqual(self.reload().status, DataVoucher.AVAILABLE)

    @mock.patch("core.services.requests.post")
    def test_connect_timeout_returns_voucher(self, post):
        post.side_effect = requests.exceptions.ConnectTimeout("no route")
        self.assertFalse(self.redeem()[0])
        self.assertEqual(self.reload().status, DataVoucher.AVAILABLE)

    @mock.patch("core.services.requests.post")
    def test_unclear_outcomes_go_to_review_and_are_not_retried(self, post):
        cases = [
            requests.exceptions.ReadTimeout("slow"),                                  # request may have been processed
            provider(status=502, body={"code": "x"}),                                 # gateway error
            provider(body=["not", "a", "dict"]),                                      # unreadable reply
        ]
        for effect in cases:
            DataVoucher.objects.filter(pk=self.v.pk).update(status=DataVoucher.AVAILABLE)
            post.reset_mock()
            if isinstance(effect, Exception):
                post.side_effect = effect
            else:
                post.side_effect = None; post.return_value = effect
            ok, msg, _ = self.redeem()
            self.assertFalse(ok)
            self.assertEqual(self.reload().status, DataVoucher.REVIEW, effect)
            self.assertIn("under review", msg)
            self.assertIn("under review", self.redeem()[1])                           # a retry is refused
            self.assertEqual(post.call_count, 1)

    @mock.patch("core.services.requests.post", return_value=provider(body=None))
    def test_html_reply_goes_to_review(self, post):
        post.return_value.json.side_effect = ValueError("not json")
        self.assertFalse(self.redeem()[0])
        self.assertEqual(self.reload().status, DataVoucher.REVIEW)

    @mock.patch("core.services._finish_redemption", side_effect=RuntimeError("db exploded"))
    @mock.patch("core.services.requests.post", return_value=provider())
    def test_crash_after_reservation_never_leaves_voucher_stuck(self, post, fin):
        ok, msg, _ = self.redeem()
        self.assertFalse(ok)
        self.assertEqual(self.reload().status, DataVoucher.REVIEW)

    # ---- the public page ----
    @mock.patch("core.services.requests.post", return_value=provider())
    def test_public_page_flow_and_confetti(self, post):
        url = reverse("core:redeem_voucher")
        base = {"code": self.v.code.lower(), "pin": " 2099 ", "phone": "0803 123 4567", "phone_confirm": "+2348031234567"}
        bad = self.client.post(url, {**base, "phone_confirm": "08031234568"})
        self.assertContains(bad, "do not match"); self.assertNotContains(bad, "launchConfetti());")
        self.assertContains(self.client.post(url, {**base, "phone": "123", "phone_confirm": "123"}), "valid Nigerian")
        ok = self.client.post(url, base)
        self.assertContains(ok, "Data delivered successfully"); self.assertContains(ok, "launchConfetti());")
        self.assertContains(self.client.post(url, base), "already been redeemed")
        self.assertEqual(post.call_count, 1)

    def test_preview_accepts_messy_codes_and_hides_owner(self):
        spaced = self.v.code[:3] + " " + self.v.code[3:].lower()
        r = self.client.get(reverse("core:voucher_preview"), {"code": spaced})
        self.assertEqual(r.json()["network"], "MTN")
        self.assertNotIn("sarah", r.content.decode())

    # ---- admin recovery ----
    def _admin_call(self, name):
        req = RequestFactory().post("/admin/")
        req.user = User.objects.filter(username="root").first() or User.objects.create_superuser("root", "r@x.com", "pw12345Z")
        ma = DataVoucherAdmin(DataVoucher, AdminSite())
        ma.message_user = lambda *a, **k: None
        getattr(ma, name)(req, DataVoucher.objects.all())

    @mock.patch("core.services.requests.post", return_value=provider(code="999", status=502, body={"code": "x"}))
    def test_admin_can_confirm_or_return_a_review_voucher(self, post):
        self.redeem()
        self.assertEqual(self.reload().status, DataVoucher.REVIEW)
        self._admin_call("return_to_available")
        v = self.reload()
        self.assertEqual((v.status, v.recipient_phone), (DataVoucher.AVAILABLE, ""))
        self.assertEqual(VTUTransaction.objects.get().status, "FAILED")
        DataVoucher.objects.filter(pk=v.pk).update(status=DataVoucher.REVIEW)
        self._admin_call("confirm_delivered")
        v = self.reload()
        self.assertEqual(v.status, DataVoucher.REDEEMED); self.assertIsNotNone(v.redeemed_at)
        self.assertEqual(VTUTransaction.objects.get().status, "SUCCESS")


class AboutPageTests(TestCase):
    def test_about_focuses_on_cheap_affordable_data(self):
        html = self.client.get(reverse("core:about")).content.decode()
        self.assertIn("cheap, affordable data", html)
        self.assertIn("eases communication", html)
        self.assertNotIn("first VTU platform", html)
        self.assertNotIn("Empower campus resellers", html)
