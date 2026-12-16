"""
Regression tests for payment security, input validation and configuration.
All external calls (Paystack, VTU provider) are mocked - nothing here touches the network.
Run with:  python manage.py test core
"""
import hashlib
import hmac
import json
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse

from core import services
from core.models import Wallet, WalletTransaction, PriceTable

User = get_user_model()


def sign(body: bytes) -> str:
    return hmac.new(services.PAYSTACK_SECRET.encode(), body, hashlib.sha512).hexdigest()


def charge_event(reference, amount_naira, user, email=None):
    return json.dumps({
        "event": "charge.success",
        "data": {
            "reference": reference,
            "amount": int(amount_naira * 100),
            "customer": {"email": email if email is not None else user.email},
            "metadata": {"intent": "wallet_funding", "user_id": user.id},
        },
    }).encode()


class PaystackWebhookTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        self.url = reverse("core:paystack_webhook")

    def post(self, body, signature=None):
        headers = {"HTTP_X_PAYSTACK_SIGNATURE": signature} if signature is not None else {}
        return self.client.post(self.url, data=body, content_type="application/json", **headers)

    def test_secret_is_configured(self):
        self.assertTrue(services.PAYSTACK_SECRET, "PAYSTACK_SECRET_KEY must come from .env")

    def test_unsigned_request_is_rejected(self):
        body = charge_event("REF-UNSIGNED", 1000, self.user)
        self.assertEqual(self.post(body).status_code, 401)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_wrong_signature_is_rejected(self):
        body = charge_event("REF-BAD", 1000, self.user)
        self.assertEqual(self.post(body, "deadbeef").status_code, 401)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_valid_signature_credits_net_of_fee_once(self):
        body = charge_event("REF-OK", 1000, self.user)
        r1 = self.post(body, sign(body))
        r2 = self.post(body, sign(body))  # Paystack retries - must not double credit
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.json()["status"], "already_processed")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("960.00"))
        self.assertEqual(WalletTransaction.objects.filter(reference="REF-OK").count(), 1)

    def test_user_found_by_metadata_even_with_duplicate_emails(self):
        User.objects.create_user("twin", "bright@example.com", "S7rong!pass-99")
        body = charge_event("REF-DUP", 500, self.user)
        self.assertEqual(self.post(body, sign(body)).status_code, 200)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("460.00"))

    def test_garbage_payload_does_not_500(self):
        self.assertEqual(self.post(b"not json", sign(b"not json")).status_code, 400)
        body = json.dumps({"event": "charge.success", "data": {"reference": "X", "amount": "abc"}}).encode()
        self.assertEqual(self.post(body, sign(body)).status_code, 400)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 400)


class VerifyPaymentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        self.other = User.objects.create_user("other", "other@example.com", "S7rong!pass-99")
        self.url = reverse("core:verify_payment")

    def paystack_ok(self, user, amount=1000):
        return {"status": True, "data": {"status": "success", "amount": amount * 100,
                                         "metadata": {"intent": "wallet_funding", "user_id": user.id}}}

    def test_credit_once_even_if_page_reloaded(self):
        self.client.force_login(self.user)
        with mock.patch.object(services.PaystackService, "verify_transaction", return_value=self.paystack_ok(self.user)):
            self.client.get(self.url, {"reference": "VREF1"})
            self.client.get(self.url, {"reference": "VREF1"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("960.00"))

    def test_cannot_claim_someone_elses_payment(self):
        self.client.force_login(self.other)  # logged in as the wrong account
        with mock.patch.object(services.PaystackService, "verify_transaction", return_value=self.paystack_ok(self.user)):
            self.client.get(self.url, {"reference": "VREF2"})
        self.assertEqual(Wallet.objects.get(user=self.other).balance, 0)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_webhook_then_redirect_credits_only_once(self):
        body = charge_event("VREF3", 1000, self.user)
        Client().post(reverse("core:paystack_webhook"), data=body, content_type="application/json",
                      HTTP_X_PAYSTACK_SIGNATURE=sign(body))
        self.client.force_login(self.user)
        with mock.patch.object(services.PaystackService, "verify_transaction", return_value=self.paystack_ok(self.user)):
            self.client.get(self.url, {"reference": "VREF3"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("960.00"))

    def test_failed_payment_credits_nothing(self):
        self.client.force_login(self.user)
        bad = {"status": True, "data": {"status": "failed", "amount": 100000, "metadata": {"user_id": self.user.id}}}
        with mock.patch.object(services.PaystackService, "verify_transaction", return_value=bad):
            self.client.get(self.url, {"reference": "VREF4"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, 0)

    def test_paystack_outage_shows_friendly_error_not_500(self):
        self.client.force_login(self.user)
        with mock.patch.object(services.PaystackService, "verify_transaction", side_effect=RuntimeError("boom")):
            r = self.client.get(self.url, {"reference": "VREF5"})
        self.assertEqual(r.status_code, 302)


class FundWalletTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        self.url = reverse("core:fund_wallet")

    def test_anonymous_is_redirected_to_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.url, {"amount": "500"}).status_code, 302)

    def test_csrf_is_enforced_on_funding(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.user)
        self.assertEqual(c.post(self.url, {"amount": "500"}).status_code, 403)

    def test_bad_amounts_never_reach_paystack(self):
        self.client.force_login(self.user)
        with mock.patch.object(services.PaystackService, "initialize_transaction") as init:
            for bad in ["NaN", "Infinity", "-5", "0", "abc", "", "50", "99999999999"]:
                r = self.client.post(self.url, {"amount": bad})
                self.assertEqual(r.status_code, 302, bad)
            init.assert_not_called()

    def test_valid_amount_redirects_to_paystack(self):
        self.client.force_login(self.user)
        ok = {"status": True, "data": {"authorization_url": "https://checkout.paystack.com/abc"}}
        with mock.patch.object(services.PaystackService, "initialize_transaction", return_value=ok) as init:
            r = self.client.post(self.url, {"amount": "1500"})
        self.assertEqual(r["Location"], "https://checkout.paystack.com/abc")
        self.assertEqual(init.call_args.args[1], Decimal("1500.00"))


class AirtimeAndDataTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        w = Wallet.objects.get(user=self.user)
        w.balance = Decimal("1000")
        w.save()
        self.client.force_login(self.user)

    def ok_response(self):
        m = mock.Mock(status_code=200)
        m.json.return_value = {"code": 101, "description": "ok"}
        return m

    def test_airtime_success_debits_wallet(self):
        with mock.patch.object(services.requests, "post", return_value=self.ok_response()):
            self.client.post(reverse("core:buy_airtime"), {"network": "mtn", "phone": "08031234567", "amount": "200"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("800.00"))

    def test_airtime_payload_matches_epins_docs(self):
        for net, expected in [("MTN", "mtn"), ("AIRTEL", "airtel"), ("GLO", "glo"), ("9MOBILE", "etisalat")]:
            with mock.patch.object(services.requests, "post", return_value=self.ok_response()) as post:
                self.client.post(reverse("core:buy_airtime"), {"network": net, "phone": "08031234567", "amount": "100"})
            sent = post.call_args.kwargs["json"]
            self.assertEqual(set(sent), {"network", "phone", "amount", "ref"})
            self.assertEqual((sent["network"], sent["phone"], sent["amount"]), (expected, "08031234567", 100))
            self.assertTrue(post.call_args.args[0].endswith("/airtime/"))

    def test_airtime_provider_failure_refunds(self):
        bad = mock.Mock(status_code=200)
        bad.json.return_value = {"code": 100}
        with mock.patch.object(services.requests, "post", return_value=bad):
            self.client.post(reverse("core:buy_airtime"), {"network": "MTN", "phone": "08031234567", "amount": "200"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"))

    def test_provider_returning_html_refunds_instead_of_500(self):
        html = mock.Mock(status_code=502)
        html.json.side_effect = ValueError("not json")
        with mock.patch.object(services.requests, "post", return_value=html):
            r = self.client.post(reverse("core:buy_airtime"), {"network": "MTN", "phone": "08031234567", "amount": "200"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"))

    def test_invalid_airtime_input_is_rejected_without_calling_provider(self):
        with mock.patch.object(services.requests, "post") as post:
            for data in [
                {"network": "MTN", "phone": "08031234567", "amount": "NaN"},
                {"network": "MTN", "phone": "08031234567", "amount": "Infinity"},
                {"network": "MTN", "phone": "08031234567", "amount": "-100"},
                {"network": "MTN", "phone": "08031234567", "amount": "10.5"},
                {"network": "EVIL", "phone": "08031234567", "amount": "100"},
                {"network": "MTN", "phone": "123", "amount": "100"},
            ]:
                self.assertEqual(self.client.post(reverse("core:buy_airtime"), data).status_code, 302, data)
            post.assert_not_called()
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"))

    def test_inactive_plan_cannot_be_bought(self):
        plan = PriceTable.objects.create(plan_type="SME", network="MTN", network_id=1, plan_name="1GB",
                                         my_price=Decimal("300"), plan_code=11, active=False)
        with mock.patch.object(services.requests, "post") as post:
            self.client.post(reverse("core:buy_data"), {"network": "MTN", "plan_id": plan.id, "phone": "08031234567"})
            post.assert_not_called()
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"))

    def test_data_purchase_success(self):
        plan = PriceTable.objects.create(plan_type="SME", network="MTN", network_id=1, plan_name="1GB",
                                         my_price=Decimal("300"), plan_code=11, active=True)
        with mock.patch.object(services.requests, "post", return_value=self.ok_response()):
            self.client.post(reverse("core:buy_data"), {"network": "MTN", "plan_id": plan.id, "phone": "+2348031234567"})
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("700.00"))


class RegistrationAndAuthTests(TestCase):
    def register(self, **kw):
        data = {"username": "newuser", "email": "new@example.com", "phone": "08031234567",
                "password": "Tr1cky!passw0rd", "password2": "Tr1cky!passw0rd"}
        data.update(kw)
        return self.client.post(reverse("core:register"), data)

    def test_register_ok_and_wallet_created(self):
        self.assertEqual(self.register().status_code, 302)
        self.assertTrue(Wallet.objects.filter(user__username="newuser").exists())

    def test_weak_passwords_rejected(self):
        for pw in ["12345678", "password", "abc"]:
            r = self.register(password=pw, password2=pw)
            self.assertEqual(r.status_code, 200, pw)
        self.assertFalse(User.objects.filter(username="newuser").exists())

    def test_duplicate_email_rejected(self):
        self.register()
        r = self.register(username="second", phone="08031234568", email="NEW@example.com")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="second").exists())

    def test_password_reset_page_renders_and_sends_email(self):
        User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        self.assertEqual(self.client.get(reverse("core:password_reset")).status_code, 200)
        r = self.client.post(reverse("core:password_reset"), {"email": "bright@example.com"})
        self.assertRedirects(r, reverse("core:password_reset_done"), fetch_redirect_response=False)
        from django.core import mail
        self.assertEqual(len(mail.outbox), 1)


class PagesSmokeTests(TestCase):
    """Every public page and every logged-in page must render without a server error."""

    def test_public_pages(self):
        for name in ["home", "about", "services", "contact", "plans", "login", "register",
                     "redeem_voucher", "pwa_manifest", "pwa_sw", "pwa_offline", "password_reset"]:
            r = self.client.get(reverse(f"core:{name}"))
            self.assertEqual(r.status_code, 200, name)

    def test_logged_in_pages(self):
        user = User.objects.create_user("bright", "bright@example.com", "S7rong!pass-99")
        self.client.force_login(user)
        for name in ["dashboard", "buy_data", "buy_airtime", "fund_wallet", "sell_data", "user_transactions",
                     "change_password", "data_vault", "voucher_buy", "voucher_history", "wallet_balance_api"]:
            r = self.client.get(reverse(f"core:{name}"))
            self.assertEqual(r.status_code, 200, name)
        self.assertEqual(self.client.get(reverse("core:user_transactions"), {"export": "csv"}).status_code, 200)

    def test_private_pages_require_login(self):
        for name in ["dashboard", "buy_data", "buy_airtime", "fund_wallet", "user_transactions", "data_vault"]:
            r = self.client.get(reverse(f"core:{name}"))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn("/login/", r["Location"])


class ConfigurationTests(TestCase):
    def test_site_url_and_callback_use_new_domain(self):
        self.assertEqual(settings.SITE_URL, "https://brightventurez.com.ng")
        self.assertEqual(settings.PAYSTACK_CALLBACK_URL, "https://brightventurez.com.ng/payment/verify/")
        self.assertEqual(settings.PAYSTACK_WEBHOOK_URL, "https://brightventurez.com.ng/paystack/webhook/")
        self.assertIn("brightventurez.com.ng", settings.ALLOWED_HOSTS)
        self.assertNotIn("brightventurez.online", " ".join(settings.ALLOWED_HOSTS))

    def test_secrets_loaded_from_env(self):
        self.assertTrue(settings.SECRET_KEY and len(settings.SECRET_KEY) >= 40)
        self.assertTrue(settings.PAYSTACK_SECRET_KEY.startswith("sk_"))
        self.assertTrue(settings.VTU_API_KEY)
        self.assertEqual(settings.VTU_BASE_URL, "https://api.epins.com.ng/v3/autho")

    def test_database_is_local_sqlite(self):
        self.assertEqual(settings.DATABASES["default"]["ENGINE"], "django.db.backends.sqlite3")
