# core/services.py
import hmac
import re
import hashlib
import json
import uuid
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Tuple, Dict, Any

import logging
import requests
from django.conf import settings
from django.utils.encoding import force_bytes
from django.db import transaction
from .models import Wallet, WalletTransaction, PriceTable
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from core.utils import generate_reference, extract_message
from .models import PriceTable, VTUTransaction

User = get_user_model()
logger = logging.getLogger(__name__)

# config pulled from Django settings (add these if missing)
PAYSTACK_SECRET = getattr(settings, "PAYSTACK_SECRET_KEY", "")
PAYSTACK_BASE = getattr(settings, "PAYSTACK_BASE_URL", "https://api.paystack.co")

# =========================
# VTU CONFIG
# =========================
VTU_API_KEY = getattr(settings, "VTU_API_KEY", "")

VTU_BASE_URL = getattr(
    settings,
    "VTU_BASE_URL",
    "https://api.epins.com.ng/sandbox"
).rstrip("/")  # removes trailing slash if present

VTU_DATA_URL = f"{VTU_BASE_URL}/data/"
VTU_AIRTIME_URL = f"{VTU_BASE_URL}/airtime/"

# ePins airtime wants lowercase network names (9Mobile is "etisalat"); data uses numeric networkId instead.
AIRTIME_NETWORK_NAMES = {"MTN": "mtn", "AIRTEL": "airtel", "GLO": "glo", "9MOBILE": "etisalat"}

HEADERS = {
    "Authorization": f"Bearer {VTU_API_KEY}",
    "Content-Type": "application/json",
}

# Deliveries from the provider can take 20-30s (sometimes longer). Wait long enough, and NEVER refund on an unclear result.
PROVIDER_TIMEOUT = (10, 120)   # (connect, read) seconds - keep gunicorn --timeout above this (we use 150)
PENDING_MESSAGE = ("Your order was sent and is being confirmed by the network. Please do NOT try again - "
                   "check My Transactions in a few minutes. If it was not delivered, your wallet will be refunded.")


def _call_provider(url, payload):
    """
    One provider call. Returns (outcome, data):
      "success" - HTTP 200 and code 101
      "failed"  - provider clearly rejected it, or never received it  -> safe to refund
      "pending" - unclear (read timeout, HTTP 5xx, unreadable reply)   -> do NOT refund, the data may have been delivered
    """
    try:
        response = requests.post(url, json=payload, headers=HEADERS, timeout=PROVIDER_TIMEOUT)
    except requests.exceptions.RequestException as exc:
        return ("failed" if _request_never_sent(exc) else "pending"), {"error": str(exc)}
    try:
        data = response.json()
    except ValueError:
        return "pending", {"http_status": response.status_code, "raw_response": (response.text or "")[:1000]}
    if not isinstance(data, dict):
        return "pending", {"http_status": response.status_code, "raw_response": str(data)[:1000]}
    data = {**data, "http_status": response.status_code}
    if response.status_code == 200 and str(data.get("code")) == "101":
        return "success", data
    if "code" in data and response.status_code < 500:
        return "failed", data
    return "pending", data


# =========================
# PLATFORM SETTINGS
# =========================

PROVIDER_SUBACCOUNT = getattr(settings, "PROVIDER_SUBACCOUNT", "")

PROCESSING_FEE = Decimal(
    str(getattr(settings, "PROCESSING_FEE", 15))
)

PLATFORM_MIN_PROFIT = Decimal(
    str(getattr(settings, "PLATFORM_MIN_PROFIT", 150))
)

MIN_PLATFORM_PCT = Decimal(
    str(getattr(settings, "MIN_PLATFORM_PCT", 2))
)

MAX_PLATFORM_PCT = Decimal(
    str(getattr(settings, "MAX_PLATFORM_PCT", 30))
)

HTTP_TIMEOUT = int(
    getattr(settings, "EXTERNAL_TIMEOUT", 20)
)

def compute_dynamic_split(amount_naira: Decimal) -> Tuple[int, int]:
    """
    Returns (platform_pct_int, provider_pct_int)
    Ensures provider gets majority and platform gets at least enough to cover PLATFORM_MIN_PROFIT.
    """
    if amount_naira <= 0:
        return (10, 90)

    pct_needed = (PLATFORM_MIN_PROFIT / amount_naira) * Decimal(100)
    pct_needed = pct_needed.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    platform_pct = max(pct_needed, MIN_PLATFORM_PCT)
    platform_pct = min(platform_pct, MAX_PLATFORM_PCT)

    provider_pct = (Decimal(100) - platform_pct).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    platform_int = int(platform_pct.to_integral_value(rounding=ROUND_HALF_UP))
    provider_int = int(provider_pct.to_integral_value(rounding=ROUND_HALF_UP))

    # final safety adjustments
    if platform_int + provider_int > 100:
        platform_int = 100 - provider_int
    if provider_int <= platform_int:
        provider_int = platform_int + 1
        if provider_int > 100:
            provider_int = 100
            platform_int = 0

    return platform_int, provider_int


class PaystackService:
    SECRET_KEY = PAYSTACK_SECRET
    BASE_URL = PAYSTACK_BASE

    @classmethod
    def initialize_transaction(cls, email: str, amount_naira: Decimal, metadata: Optional[Dict[str, Any]] = None):
        """
        Initialize Paystack transaction using dynamic split (subaccounts).
        """
        platform_pct, provider_pct = compute_dynamic_split(amount_naira)

        payload = {
            "email": email,
            "amount": int((amount_naira * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP)),
            "callback_url": getattr(settings, "PAYSTACK_CALLBACK_URL", ""),
            "metadata": metadata or {},
        }
        if PROVIDER_SUBACCOUNT:
            payload["subaccounts"] = [
                {"subaccount": PROVIDER_SUBACCOUNT, "share": provider_pct}
            ]
        headers = {"Authorization": f"Bearer {cls.SECRET_KEY}", "Content-Type": "application/json"}
        
        resp = requests.post(f"{cls.BASE_URL}/transaction/initialize", json=payload, headers=headers, timeout=15)

        if not resp.ok:
            print("PAYSTACK INITIALIZATION ERROR:", resp.status_code, resp.text)
            resp.raise_for_status()

        return resp.json()


    @classmethod
    def verify_transaction(cls, reference: str) -> Dict[str, Any]:
        headers = {"Authorization": f"Bearer {cls.SECRET_KEY}"}
        resp = requests.get(f"{cls.BASE_URL}/transaction/verify/{reference}", headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def verify_signature(raw_body: bytes, signature: Optional[str]) -> bool:
        """
        Paystack signs every webhook with HMAC-SHA512 of the raw body using the secret key.
        Fails CLOSED: a missing secret or missing/invalid signature is always rejected.
        """
        if not PAYSTACK_SECRET or not signature:
            return False
        computed = hmac.new(force_bytes(PAYSTACK_SECRET), msg=raw_body, digestmod=hashlib.sha512).hexdigest()
        return hmac.compare_digest(computed, signature)


#wallet servuces
class WalletService:

    @staticmethod
    @transaction.atomic
    def debit_user(user, amount, note="", reference=None):
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        amount = Decimal(amount)
        if wallet.balance < amount:
            return False, "Insufficient balance", None

        wallet.balance -= amount
        wallet.save(update_fields=["balance"])

        # Generate a separate unique reference for the wallet transaction
        wallet_ref = reference or uuid.uuid4().hex[:12].upper()
        for _ in range(5):
            if not WalletTransaction.objects.filter(reference=wallet_ref).exists():
                break
            wallet_ref = uuid.uuid4().hex[:12].upper()
        else:
            raise Exception("Could not generate unique wallet transaction reference after 5 attempts")

        tx = WalletTransaction.objects.create(
            user=user,
            transaction_type="debit",
            amount=amount,
            reference=wallet_ref,
            description=note,
            status="pending"
        )
        return True, None, tx

    @staticmethod
    @transaction.atomic
    def credit_user(user, amount, note="", reference=None):
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        wallet.balance += Decimal(amount)
        wallet.save(update_fields=["balance"])

        wallet_ref = reference or uuid.uuid4().hex[:12].upper()
        for _ in range(5):
            if not WalletTransaction.objects.filter(reference=wallet_ref).exists():
                break
            wallet_ref = uuid.uuid4().hex[:12].upper()
        else:
            raise Exception("Could not generate unique wallet transaction reference after 5 attempts")

        tx = WalletTransaction.objects.create(
            user=user,
            transaction_type="credit",
            amount=amount,
            reference=wallet_ref,
            description=note,
            status="success"
        )
        return True, None, tx

    @staticmethod
    @transaction.atomic
    def credit_once(user, amount, reference, note=""):
        """
        Credit the wallet at most ONCE for a given payment reference.
        The wallet row is locked first, so the webhook and the browser redirect can never both
        credit the same payment. Returns (credited: bool, wallet_tx).
        """
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        existing = WalletTransaction.objects.filter(reference=reference).first()
        if existing:
            return False, existing
        wallet.balance += Decimal(amount)
        wallet.save(update_fields=["balance"])
        tx = WalletTransaction.objects.create(
            user=user,
            transaction_type="credit",
            amount=amount,
            reference=reference,
            description=note,
            status="success",
        )
        return True, tx

    @staticmethod
    def mark_success(wallet_tx):
        wallet_tx.status = "success"
        wallet_tx.save(update_fields=["status"])

    @staticmethod
    def mark_failed(wallet_tx):
        wallet_tx.status = "failed"
        wallet_tx.save(update_fields=["status"])


#Vtu services
class VTUService:
    MAX_RETRIES = 3
    RETRY_DELAY = 2

    DATA_NETWORK_CODES = {
        "MTN": "01",
        "GLO": "02",
        "9MOBILE": "03",
        "AIRTEL": "04"
    }

    @staticmethod
    @transaction.atomic
    def buy_airtime(user, network, phone, amount):
        amount = int(amount)
        ref = generate_reference()

        payload = {
            "network": AIRTIME_NETWORK_NAMES.get(str(network).upper().strip(), str(network).lower().strip()),  # ePins docs: mtn / airtel / glo / etisalat
            "phone": str(phone).strip(),
            "amount": amount,
            "ref": ref
        }

        logger.info("Airtime request ref=%s network=%s", ref, payload["network"])

        ok, error, wallet_tx = WalletService.debit_user(
            user=user,
            amount=amount,
            note=f"Airtime {network} {phone}",
            reference=ref
        )

        if not ok:
            return {"success": False, "message": error}

        tx = VTUTransaction.objects.create(
            user=user,
            reference=ref,
            service="airtime",
            network=network,
            phone=phone,
            amount=amount,
            status="pending"
        )

        outcome, data = _call_provider(VTU_AIRTIME_URL, payload)
        tx.response = data
        logger.info("Airtime ref=%s outcome=%s http=%s code=%s", ref, outcome, data.get("http_status"), data.get("code"))

        if outcome == "success":
            tx.status = "success"
            tx.save(update_fields=["status", "response"])
            WalletService.mark_success(wallet_tx)
            return {"success": True, "message": extract_message(data)}

        if outcome == "pending":
            # Unclear result (e.g. slow reply). The order may well have been delivered, so do NOT refund.
            tx.save(update_fields=["response"])
            return {"success": False, "pending": True, "message": PENDING_MESSAGE}

        # Refund
        WalletService.mark_failed(wallet_tx)
        WalletService.credit_user(
            user=user,
            amount=amount,
            note=f"Refund - Airtime {network} Failed",
            reference=ref
        )

        tx.status = "failed"
        tx.save(update_fields=["status", "response"])

        return {"success": False, "message": "Airtime transaction failed. Wallet refunded." + _provider_reason(data)}    @staticmethod
    @transaction.atomic
    def buy_airtime(user, network, phone, amount):
        amount = int(amount)
        ref = generate_reference()

        payload = {
            "network": AIRTIME_NETWORK_NAMES.get(str(network).upper().strip(), str(network).lower().strip()),  # ePins docs: mtn / airtel / glo / etisalat
            "phone": str(phone).strip(),
            "amount": amount,
            "ref": ref
        }

        logger.info("Airtime request ref=%s network=%s", ref, payload["network"])

        ok, error, wallet_tx = WalletService.debit_user(
            user=user,
            amount=amount,
            note=f"Airtime {network} {phone}",
            reference=ref
        )

        if not ok:
            return {"success": False, "message": error}

        tx = VTUTransaction.objects.create(
            user=user,
            reference=ref,
            service="airtime",
            network=network,
            phone=phone,
            amount=amount,
            status="pending"
        )

        outcome, data = _call_provider(VTU_AIRTIME_URL, payload)
        tx.response = data
        logger.info("Airtime ref=%s outcome=%s http=%s code=%s", ref, outcome, data.get("http_status"), data.get("code"))

        if outcome == "success":
            tx.status = "success"
            tx.save(update_fields=["status", "response"])
            WalletService.mark_success(wallet_tx)
            return {"success": True, "message": extract_message(data)}

        if outcome == "pending":
            # Unclear result (e.g. slow reply). The order may well have been delivered, so do NOT refund.
            tx.save(update_fields=["response"])
            return {"success": False, "pending": True, "message": PENDING_MESSAGE}

        # Refund
        WalletService.mark_failed(wallet_tx)
        WalletService.credit_user(
            user=user,
            amount=amount,
            note=f"Refund - Airtime {network} Failed",
            reference=ref
        )

        tx.status = "failed"
        tx.save(update_fields=["status", "response"])

        return {"success": False, "message": "Airtime transaction failed. Wallet refunded." + _provider_reason(data)}


    @staticmethod
    @transaction.atomic
    def buy_data(user, plan_network, plan_code, phone, amount):
        amount = int(amount)
        ref = generate_reference()

        network_id = VTUService.DATA_NETWORK_CODES.get(plan_network.upper())
        if not network_id:
            return {"success": False, "message": f"Unsupported network: {plan_network}"}

        payload = {
            "networkId": network_id,
            "MobileNumber": str(phone).strip(),
            "DataPlan": int(plan_code),
            "ref": ref
        }

        logger.info("Data request ref=%s network=%s plan=%s", ref, plan_network, plan_code)

        ok, error, wallet_tx = WalletService.debit_user(
            user=user,
            amount=amount,
            note=f"Data Purchase {phone} Plan {plan_code}",
            reference=ref
        )

        if not ok:
            return {"success": False, "message": error}

        tx = VTUTransaction.objects.create(
            user=user,
            reference=ref,
            service="data",
            network=plan_network,
            phone=phone,
            amount=amount,
            status="pending"
        )

        outcome, data = _call_provider(VTU_DATA_URL, payload)
        tx.response = data
        logger.info("Data ref=%s outcome=%s http=%s code=%s", ref, outcome, data.get("http_status"), data.get("code"))

        if outcome == "success":
            tx.status = "success"
            tx.save(update_fields=["status", "response"])
            WalletService.mark_success(wallet_tx)
            return {"success": True, "message": extract_message(data)}

        if outcome == "pending":
            # Unclear result (e.g. slow reply). The order may well have been delivered, so do NOT refund.
            tx.save(update_fields=["response"])
            return {"success": False, "pending": True, "message": PENDING_MESSAGE}

        # Refund
        WalletService.mark_failed(wallet_tx)
        WalletService.credit_user(
            user=user,
            amount=amount,
            note=f"Refund - Data {plan_code} Failed",
            reference=ref
        )

        tx.status = "failed"
        tx.save(update_fields=["status", "response"])

        return {"success": False, "message": "Data transaction failed. Wallet refunded." + _provider_reason(data)}


#-+-+-+-+-+-+-+-
#get plans
#-+-+-+-+-+-+-+-+
    def get_plan_object(plan_id: int) -> Optional[PriceTable]:
        """
        Retrieve a PriceTable object by its ID.

        Args:
            plan_id (int): The ID of the price plan.

        Returns:
            PriceTable | None: The PriceTable instance if found, else None.
        """
        return PriceTable.objects.filter(id=plan_id).first()


# ===============================
# DATA VAULT SERVICES
# ===============================
import secrets
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.utils import timezone
from urllib3.exceptions import NewConnectionError
from .models import VoucherBatch, DataVoucher

DEFAULT_GUEST_PIN = "2099"
VOUCHER_MAX_BATCH = 100


def purchase_voucher_batch(user, plan, quantity, request_key):
    """Charge the wallet once and create stored vouchers; never calls the provider."""
    import re
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        return False, "Enter a valid quantity.", None
    if quantity < 1 or quantity > VOUCHER_MAX_BATCH:
        return False, f"You can purchase between 1 and {VOUCHER_MAX_BATCH} vouchers per batch.", None
    request_key = str(request_key or "")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", request_key):
        return False, "Invalid purchase request. Please reload the page and try again.", None
    request_key = request_key.lower()
    total = (plan.my_price * quantity).quantize(Decimal("0.01"))
    # Hash the default PIN once per batch (PBKDF2 is deliberately slow).
    default_pin_hash = make_password(DEFAULT_GUEST_PIN)
    with transaction.atomic():
        wallet, _ = Wallet.objects.select_for_update().get_or_create(user=user)
        # Idempotency is checked after the wallet lock so duplicate POSTs serialize.
        existing = VoucherBatch.objects.filter(request_key=request_key, owner=user).first()
        if existing:
            return True, "This purchase has already been processed.", existing
        if VoucherBatch.objects.filter(request_key=request_key).exists():
            return False, "Invalid purchase request. Please reload the page and try again.", None
        if wallet.balance < total:
            return False, "Insufficient wallet balance.", None
        wallet.balance -= total
        wallet.save(update_fields=["balance"])
        batch_ref = "BV" + uuid.uuid4().hex[:14].upper()
        batch = VoucherBatch.objects.create(owner=user, reference=batch_ref, request_key=request_key, network=plan.network, plan_name=plan.plan_name, quantity=quantity, unit_price=plan.my_price, total_amount=total)
        WalletTransaction.objects.create(user=user, reference="DV" + uuid.uuid4().hex[:16].upper(), transaction_type="debit", amount=total, description=f"Data Vault: {quantity} x {plan.network} {plan.plan_name} ({batch_ref})", status="success", idempotency_key="vault-" + request_key)
        codes = set()
        while len(codes) < quantity:
            codes.add(DataVoucher.generate_code(plan.network))
        clash = set(DataVoucher.objects.filter(code__in=codes).values_list("code", flat=True))
        while clash:  # astronomically unlikely, but never fail a paid purchase on it
            codes -= clash
            while len(codes) < quantity:
                codes.add(DataVoucher.generate_code(plan.network))
            clash = set(DataVoucher.objects.filter(code__in=codes).values_list("code", flat=True))
        DataVoucher.objects.bulk_create([
            DataVoucher(batch=batch, owner=user, code=c, pin_hash=default_pin_hash, network=plan.network, network_id=plan.network_id, plan_name=plan.plan_name, plan_type=plan.plan_type, plan_code=plan.plan_code, duration=plan.duration or "", amount_paid=plan.my_price)
            for c in sorted(codes)
        ])
        return True, "Voucher purchase successful.", batch

def set_voucher_pin(voucher, owner, new_pin):
    if voucher.owner_id != owner.id:
        return False
    if not str(new_pin).isdigit() or len(str(new_pin)) != 4:
        return False
    voucher.pin_hash = make_password(str(new_pin))
    voucher.pin_changed = True
    voucher.save(update_fields=["pin_hash", "pin_changed"])
    return True

PIN_MAX_FAILS = 5
PIN_LOCK_SECONDS = 15 * 60

MSG_NOT_DELIVERED = ("We couldn't deliver the data right now. Your voucher has NOT been used and is still valid - "
                     "please try again in a few minutes.")
MSG_UNDER_REVIEW = ("We could not confirm delivery. This voucher is under review - please do not retry it. "
                    "Contact support and we will resolve it quickly.")
UNAVAILABLE_MESSAGES = {
    DataVoucher.REDEEMED: "This voucher has already been redeemed.",
    DataVoucher.PROCESSING: "This voucher is being processed right now. Please wait a minute - do not retry.",
    DataVoucher.REVIEW: "This voucher is under review because delivery could not be confirmed. Please contact support - do not retry.",
}


def normalize_voucher_code(raw):
    """Forgive pasted codes: lowercase, spaces, dashes, zero-width characters all work."""
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


def normalize_ng_phone(raw):
    """Return an 11-digit Nigerian mobile number (0XXXXXXXXXX) or None if invalid."""
    phone = re.sub(r"[\s\-()]", "", raw or "")
    if phone.startswith("+234"):
        phone = "0" + phone[4:]
    elif phone.startswith("234"):
        phone = "0" + phone[3:]
    return phone if re.fullmatch(r"0[789][01][0-9]{8}", phone) else None


def _request_never_sent(exc):
    """True only when we are certain the provider never received the request (so nothing was delivered)."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError) and not isinstance(exc, requests.exceptions.ReadTimeout):
        inner = getattr(exc.args[0], "reason", None) if exc.args else None
        return isinstance(inner, NewConnectionError)   # DNS failure / connection refused / unreachable
    return False


def _send_to_provider(voucher, phone):
    """
    Call the provider once. Returns (outcome, result) where outcome is:
      "success" - provider confirmed delivery (HTTP 200 + code 101, same rule as Buy Data)
      "failed"  - provider clearly rejected it, or never received it: nothing was delivered
      "review"  - unclear (timeout mid-request, HTTP 5xx, unreadable reply): do NOT retry blindly
    """
    payload = {
        "networkId": VTUService.DATA_NETWORK_CODES.get(voucher.network.upper(), str(voucher.network_id).zfill(2)),
        "MobileNumber": phone,
        "DataPlan": int(voucher.plan_code),
        "ref": voucher.provider_reference,
    }
    logger.info("Voucher redeem request ref=%s url=%s network=%s plan=%s phone=%s", payload["ref"], VTU_DATA_URL,
                payload["networkId"], payload["DataPlan"], phone)
    try:
        response = requests.post(VTU_DATA_URL, json=payload, headers=HEADERS, timeout=PROVIDER_TIMEOUT)
    except requests.RequestException as exc:
        logger.warning("Voucher redeem ref=%s provider unreachable: %s", payload["ref"], exc)
        return ("failed" if _request_never_sent(exc) else "review"), {"error": str(exc)}
    logger.info("Voucher redeem ref=%s HTTP %s body=%s", payload["ref"], response.status_code, (response.text or "")[:500])
    try:
        result = response.json()
    except ValueError:
        return "review", {"http_status": response.status_code, "raw_response": response.text[:1000]}
    if not isinstance(result, dict):
        return "review", {"http_status": response.status_code, "raw_response": str(result)[:1000]}
    result = {**result, "http_status": response.status_code}
    if response.status_code == 200 and str(result.get("code")) == "101":
        return "success", result
    if "code" in result and response.status_code < 500:
        return "failed", result
    return "review", result


def _provider_reason(result):
    """Short, safe reason from the provider reply, appended to the 'not delivered' message so failures are diagnosable."""
    if not isinstance(result, dict):
        return ""
    if "error" in result:
        return " (Reason: could not reach the data provider.)"
    code = result.get("code")
    try:
        text = extract_message(result)
    except Exception:
        text = ""
    bits = [f"code {code}" if code not in (None, "") else "", str(text)[:120] if text and text != "Transaction processed" else ""]
    bits = [b for b in bits if b]
    return f" (Provider reply: {' - '.join(bits)})" if bits else ""

def redeem_data_voucher(code, pin, phone, user=None, ip_key=""):
    """
    Redeem once, deliver without any wallet debit.
    Returns (ok, message, voucher). A voucher is only ever consumed after confirmed delivery;
    unclear provider outcomes go to REVIEW instead of being retried (no double delivery).
    """
    phone = normalize_ng_phone(phone)
    if not phone:
        return False, "Enter a valid Nigerian mobile number.", None
    code = normalize_voucher_code(code)
    if not code:
        return False, "Enter your voucher code.", None
    pin = re.sub(r"\s+", "", str(pin or ""))

    with transaction.atomic():
        voucher = DataVoucher.objects.select_for_update().filter(code=code).first()
        if not voucher:
            return False, "Voucher not found. Check the code and try again.", None
        if voucher.status != DataVoucher.AVAILABLE:
            return False, UNAVAILABLE_MESSAGES.get(voucher.status, "This voucher is not available for redemption."), voucher
        is_member = bool(user and user.is_authenticated)
        if not is_member:
            lock_key = "voucher-pin-fails:" + voucher.code
            fails = cache.get(lock_key, 0)
            if fails >= PIN_MAX_FAILS:
                return False, "Too many incorrect PIN attempts on this voucher. Try again in 15 minutes.", None
            if not voucher.check_pin(pin):
                cache.set(lock_key, fails + 1, PIN_LOCK_SECONDS)
                return False, "Incorrect redemption PIN.", None
            cache.delete(lock_key)
        voucher.status = DataVoucher.PROCESSING
        voucher.recipient_phone = phone
        voucher.redeemed_by = user if is_member else None
        voucher.provider_reference = "VR" + uuid.uuid4().hex[:10].upper()
        voucher.save(update_fields=["status", "recipient_phone", "redeemed_by", "provider_reference"])

    # No database lock is held during the network call; PROCESSING blocks every other attempt.
    try:
        outcome, result = _send_to_provider(voucher, phone)
        return _finish_redemption(voucher.pk, phone, outcome, result)
    except Exception:
        # Anything unexpected after PROCESSING: never leave the voucher stuck, never retry blindly.
        logger.exception("Voucher redemption crashed after reservation (voucher %s)", voucher.pk)
        DataVoucher.objects.filter(pk=voucher.pk, status=DataVoucher.PROCESSING).update(status=DataVoucher.REVIEW)
        return False, MSG_UNDER_REVIEW, voucher


def _finish_redemption(voucher_id, phone, outcome, result):
    with transaction.atomic():
        locked = DataVoucher.objects.select_for_update().get(pk=voucher_id)
        locked.provider_response = result

        def log(status):
            VTUTransaction.objects.create(user=locked.owner, reference=locked.provider_reference, service="data_voucher",
                                          network=locked.network, phone=phone, amount=locked.amount_paid,
                                          status=status, response=result)

        if outcome == "success":
            locked.status = DataVoucher.REDEEMED
            locked.redeemed_at = timezone.now()
            locked.save(update_fields=["status", "redeemed_at", "provider_response"])
            log("SUCCESS")
            return True, f"Data delivered successfully! {locked.network} {locked.plan_name} has been sent to {phone}.", locked

        if outcome == "failed":
            # Nothing was delivered: hand the voucher back untouched so it can be redeemed again.
            locked.status = DataVoucher.AVAILABLE
            locked.recipient_phone = ""
            locked.redeemed_by = None
            locked.save(update_fields=["status", "recipient_phone", "redeemed_by", "provider_response"])
            log("FAILED")
            return False, MSG_NOT_DELIVERED + _provider_reason(result), locked

        locked.status = DataVoucher.REVIEW
        locked.save(update_fields=["status", "provider_response"])
        log("PENDING")
        return False, MSG_UNDER_REVIEW, locked
