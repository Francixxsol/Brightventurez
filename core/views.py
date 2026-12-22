# core/views.py
import json
import logging
import re
import uuid
from decimal import Decimal, InvalidOperation
import random
import time
import string 

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash, get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.http import JsonResponse, HttpResponseBadRequest, HttpResponse
from django.shortcuts import redirect, render, get_object_or_404
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

import csv
from uuid import uuid4
from core.utils import generate_reference
from django.utils.dateparse import parse_date
from .forms import RegisterForm
from django.core.paginator import Paginator
from django.db.models import Q
from .models import Wallet, WalletTransaction, PriceTable, SellRequest, UserProfile
from .models import WalletTransaction as Transaction
from .services import PaystackService, WalletService, VTUService, PROCESSING_FEE
from django.db import transaction, IntegrityError
from .utils.helpers import parse_decimal
User = get_user_model()
logger = logging.getLogger(__name__)

VALID_NETWORKS = {"MTN", "GLO", "AIRTEL", "9MOBILE"}


def _normalize_phone(raw):
    """Return an 11-digit Nigerian mobile number (0XXXXXXXXXX) or None if invalid."""
    phone = re.sub(r"[\s\-()]", "", raw or "")
    if phone.startswith("+234"):
        phone = "0" + phone[4:]
    elif phone.startswith("234"):
        phone = "0" + phone[3:]
    return phone if re.fullmatch(r"0[789][01][0-9]{8}", phone) else None


# -----------------------------
# Home
# -----------------------------
def home(request):
    return render(request, "core/home.html")

    # Get all networks dynamically
    networks_list = []

    # Get distinct networks
    distinct_networks = PriceTable.objects.values("network").distinct()

    for n in distinct_networks:
        network_name = n["network"]
        # Get all plans for this network
        plans = PriceTable.objects.filter(network=network_name).order_by("plan_type", "my_price")
        networks_list.append({
            "name": network_name,
            "plans": plans
        })

    # Get reviews if you have them
    reviews = Review.objects.all()[:5]  # adjust as needed

    return render(request, "core/home.html", {
        "networks": networks_list,
        "reviews": reviews
    })

# -----------------------------
# Register - creates wallet immediately and enqueues background job
# -----------------------------
def register_view(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")

    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    # Save form but don’t commit yet
                    user = form.save(commit=False)

                    # Hash the password
                    user.set_password(form.cleaned_data.get("password"))
                    user.save()

                    # Store the phone number
                    UserProfile.objects.create(user=user, phone=form.cleaned_data["phone"])

                    # Ensure wallet exists immediately
                    Wallet.objects.get_or_create(user=user)
            except IntegrityError:
                form.add_error("phone", "This phone number is already registered.")
            else:
                # Registration, then login: do NOT log the user in automatically.
                messages.success(request, "Account created successfully! Please log in to continue.")
                return redirect("core:login")

    else:
        form = RegisterForm()

    return render(request, "core/register.html", {"form": form})

# -----------------------------
# Logout
# -----------------------------
@login_required
def logout_view(request):
    logout(request)
    messages.info(request, "You have been logged out successfully.")
    return redirect("core:login")


# -----------------------------
# Dashboard
# -----------------------------
@login_required
def dashboard(request):
    # Get or create wallet
    wallet, _ = Wallet.objects.get_or_create(user=request.user)

    # Fetch latest 3 transactions
    latest_txns = Transaction.objects.filter(user=request.user).order_by('-created_at')[:3]

    # Render dashboard template
    return render(request, "core/dashboard.html", {
        "wallet_balance": wallet.balance,
        "latest_txns": latest_txns,
    })

# -----------------------------
# Change password
# -----------------------------
@login_required
def change_password(request):
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, "Password updated successfully!")
            return redirect("core:dashboard")
        else:
            messages.error(request, "Please correct the errors below.")
    else:
        form = PasswordChangeForm(request.user)
    return render(request, "core/change_password.html", {"form": form})


# -----------------------------
# Fund wallet view (class wrapper)
# -----------------------------
@method_decorator(login_required, name="dispatch")
class FundWalletView(View):
    def get(self, request):
        wallet, _ = Wallet.objects.get_or_create(user=request.user)
        return render(request, "core/fund_wallet.html", {"wallet": wallet})

    def post(self, request):
        naira_amount = parse_decimal(request.POST.get("amount"), default=None)
        min_amount = Decimal(str(getattr(settings, "MIN_FUNDING_AMOUNT", 100)))
        max_amount = Decimal(str(getattr(settings, "MAX_FUNDING_AMOUNT", 1000000)))

        # Reject junk such as NaN / Infinity / negatives before they ever reach Paystack
        if naira_amount is None or not naira_amount.is_finite() or naira_amount <= 0:
            messages.error(request, "Enter a valid amount greater than zero.")
            return redirect("core:fund_wallet")
        naira_amount = naira_amount.quantize(Decimal("0.01"))
        if naira_amount < min_amount:
            messages.error(request, f"The minimum wallet funding is \u20a6{min_amount:,.0f}.")
            return redirect("core:fund_wallet")
        if naira_amount > max_amount:
            messages.error(request, f"The maximum single funding is \u20a6{max_amount:,.0f}.")
            return redirect("core:fund_wallet")

        if not request.user.email:
            messages.error(request, "Add an email address to your account before funding your wallet.")
            return redirect("core:fund_wallet")

        metadata = {"intent": "wallet_funding", "user_id": request.user.id}
        try:
            res = PaystackService.initialize_transaction(request.user.email, naira_amount, metadata)
        except Exception:
            logger.exception("Paystack initialize failed for user %s", request.user.id)
            messages.error(request, "Could not initialize payment. Please try again.")
            return redirect("core:fund_wallet")

        if res.get("status") and res.get("data", {}).get("authorization_url"):
            return redirect(res["data"]["authorization_url"])

        messages.error(request, "Unable to initialize payment. Try again.")
        return redirect("core:fund_wallet")


# -----------------------------
# Verify payment (redirect after user completes on Paystack)
# -----------------------------
def verify_payment(request):
    reference = (request.GET.get("reference") or request.GET.get("trxref") or "").strip()
    if not reference:
        messages.error(request, "Invalid payment reference.")
        return redirect("core:fund_wallet")

    # 1. Verify on Paystack (server to server - never trust the browser)
    try:
        res = PaystackService.verify_transaction(reference)
    except Exception:
        logger.exception("Paystack verify failed for reference %s", reference)
        messages.error(request, "Error verifying payment. If you were charged, your wallet will be credited shortly.")
        return redirect("core:fund_wallet")

    data = res.get("data") or {}

    if not res.get("status") or data.get("status") != "success":
        messages.error(request, "Payment verification failed.")
        return redirect("core:fund_wallet")

    # 2. The account to credit comes from the metadata WE attached when the payment was started
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    try:
        user = User.objects.get(id=metadata.get("user_id"))
    except (User.DoesNotExist, ValueError, TypeError):
        messages.error(request, "User not found for this transaction.")
        return redirect("core:fund_wallet")

    # A logged-in user must not be able to claim somebody else's payment reference
    if request.user.is_authenticated and request.user.id != user.id:
        messages.error(request, "This payment belongs to a different account.")
        return redirect("core:dashboard")

    # 3. Compute amounts
    gross = Decimal(int(data["amount"])) / Decimal(100)
    credited = max(gross - PROCESSING_FEE, Decimal("0"))

    # 4. Credit exactly once (safe even if the webhook arrives at the same moment)
    note = f"Funded via Paystack (gross {gross}, fee {PROCESSING_FEE})"
    did_credit, _tx = WalletService.credit_once(user, credited, reference, note)
    if not did_credit:
        messages.info(request, "Payment already processed.")
        return redirect("core:dashboard")

    # 5. Final redirect
    messages.success(request, f"Wallet funded successfully with \u20a6{credited}")
    return redirect("core:dashboard")

# -------------------- Buy Data --------------------
@method_decorator(login_required, name="dispatch")
class BuyDataView(View):

    def get(self, request):
        wallet, _ = Wallet.objects.get_or_create(user=request.user)

        return render(request, "core/buy_data.html", {
            "wallet": wallet
        })

    def post(self, request):
        network = request.POST.get("network", "").strip()
        plan_id = request.POST.get("plan_id", "").strip()
        phone = request.POST.get("phone", "").strip()

        # 1. Basic validation
        if not all([network, plan_id, phone]):
            messages.error(request, "All fields are required.")
            return redirect("core:buy_data")

        phone = _normalize_phone(phone)
        if not phone:
            messages.error(request, "Enter a valid Nigerian phone number.")
            return redirect("core:buy_data")

        # 2. Get plan
        plan = PriceTable.objects.filter(
            id=plan_id,
            network=network,
            active=True,
        ).first()

        if not plan:
            messages.error(request, "Invalid plan selected.")
            return redirect("core:buy_data")

        amount = plan.my_price

        # 3. Call Service Layer (Service handles debit + VTU + refund logic)
        response = VTUService.buy_data(
            user=request.user,
            plan_network=plan.network,
            plan_code=plan.plan_code,
            phone=phone,
            amount=amount
        )

        # 4. Handle response
        if response.get("pending"):
            messages.warning(request, response.get("message"))
            return redirect("core:buy_data")

        if not response.get("success"):
            messages.error(
                request,
                response.get("message", "Transaction failed")
            )
            return redirect("core:buy_data")

        messages.success(
            request,
            f"{plan.plan_name} successfully sent to {phone}"
        )

        return redirect("core:buy_data")

#-----------------
#buy airtime
#-----------------
@method_decorator(login_required, name="dispatch")
class BuyAirtimeView(View):

    def get(self, request):
        wallet, _ = Wallet.objects.get_or_create(user=request.user)
        return render(request, "core/buy_airtime.html", {"wallet": wallet})

    @transaction.atomic
    def post(self, request):
        network = (request.POST.get("network") or "").strip().upper()
        phone = request.POST.get("phone")
        amount = request.POST.get("amount")

        if not all([network, phone, amount]):
            messages.error(request, "All fields are required.")
            return redirect("core:buy_airtime")

        if network not in VALID_NETWORKS:
            messages.error(request, "Invalid network selected.")
            return redirect("core:buy_airtime")

        phone = _normalize_phone(phone)
        if not phone:
            messages.error(request, "Enter a valid Nigerian phone number.")
            return redirect("core:buy_airtime")

        try:
            amount = Decimal(str(amount).strip())
            # whole naira only (the provider is sent an integer), finite and positive
            if not amount.is_finite() or amount <= 0 or amount != amount.to_integral_value():
                raise ValueError
        except (InvalidOperation, ValueError):
            messages.error(request, "Invalid airtime amount.")
            return redirect("core:buy_airtime")

        # ✅ Check Wallet Balance FIRST
        wallet, _ = Wallet.objects.get_or_create(user=request.user)

        if wallet.balance < amount:
            messages.error(request, "Insufficient wallet balance. Please fund your wallet.")
            return redirect("core:fund_wallet")

        # Call VTUService
        response = VTUService.buy_airtime(
            user=request.user,
            network=network,
            phone=phone,
            amount=amount
        )

        if response.get("pending"):
            messages.warning(request, response.get("message"))
        elif not response.get("success"):
            messages.error(request, response.get("message", "Airtime purchase failed"))
        else:
            messages.success(request, f"Airtime {amount} successfully sent to {phone}")

        return redirect("core:buy_airtime")


# -----------------------------
# Paystack webhook (robust)
# Exempt from CSRF because Paystack cannot send a token; it is authenticated by its HMAC signature.
# -----------------------------
@csrf_exempt
def paystack_webhook(request):
    if request.method != "POST":
        return HttpResponseBadRequest("Invalid method")

    signature = request.headers.get("X-Paystack-Signature") or request.META.get("HTTP_X_PAYSTACK_SIGNATURE")
    raw = request.body or b""
    if not PaystackService.verify_signature(raw, signature):
        return JsonResponse({"error": "invalid signature"}, status=401)

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "invalid json"}, status=400)

    event = payload.get("event")
    if event != "charge.success":
        return JsonResponse({"status": "ignored"}, status=200)

    data = payload.get("data") or {}
    reference = data.get("reference")
    try:
        amount_kobo = int(data.get("amount", 0))
    except (TypeError, ValueError):
        return JsonResponse({"error": "invalid amount"}, status=400)
    if not reference or amount_kobo <= 0:
        return JsonResponse({"error": "incomplete data"}, status=400)

    # idempotency (fast path - credit_once below is the real guarantee)
    if Transaction.objects.filter(reference=reference).exists():
        return JsonResponse({"status": "already_processed"}, status=200)

    # Find the account: metadata we attached at checkout first, e-mail only as a fallback
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}
    user = None
    if metadata.get("user_id"):
        try:
            user = User.objects.filter(id=int(metadata["user_id"])).first()
        except (TypeError, ValueError):
            user = None
    if user is None:
        email = (data.get("customer") or {}).get("email")
        if email:
            user = User.objects.filter(email__iexact=email).order_by("id").first()
    if user is None:
        return JsonResponse({"error": "user not found"}, status=404)

    amount_naira = Decimal(amount_kobo) / Decimal(100)

    # Same rule as verify_payment: the user is credited what they paid minus the processing fee,
    # so the wallet balance is identical no matter which of the two arrives first.
    credited_amount = max(amount_naira - PROCESSING_FEE, Decimal("0"))

    # extract subaccount split info robustly (kept for the audit log only)
    split_payload = data.get("split") or (data.get("authorization") or {}).get("split") or {}
    subaccounts = split_payload.get("subaccounts") or data.get("subaccounts") or []

    provider_total_received = Decimal("0.00")
    subaccounts_info = []

    if subaccounts and isinstance(subaccounts, list):
        for s in subaccounts:
            sub = {"subaccount": s.get("subaccount"), "share": s.get("share"), "amount": None}
            if s.get("amount") is not None:
                try:
                    amt_naira = Decimal(int(s.get("amount"))) / Decimal(100)
                    sub["amount"] = str(amt_naira)
                    provider_total_received += amt_naira
                except (TypeError, ValueError):
                    sub["amount"] = None
            subaccounts_info.append(sub)

    try:
        did_credit, _tx = WalletService.credit_once(
            user, credited_amount, reference,
            note=f"Webhook credit (gross \u20a6{amount_naira}, fee \u20a6{PROCESSING_FEE})",
        )
        if not did_credit:
            return JsonResponse({"status": "already_processed"}, status=200)

        # store a log transaction with provider receipts info (only when a split was reported)
        if subaccounts_info:
            Transaction.objects.get_or_create(
                reference=f"split-{reference}",
                defaults=dict(
                    user=user,
                    transaction_type="Webhook Split Log",
                    amount=provider_total_received,
                    status="Successful",
                    description=json.dumps({"subaccounts": subaccounts_info}),
                ),
            )
    except Exception:
        logger.exception("Webhook credit failed for reference %s", reference)
        return JsonResponse({"error": "credit failed"}, status=500)

    # auto_purchase intents need the optional django-q worker; skip cleanly when it is not installed
    if metadata.get("intent") == "auto_purchase":
        try:
            from django_q.tasks import async_task
            async_task("core.tasks.process_auto_purchase_from_metadata", metadata, reference)
        except ImportError:
            logger.warning("auto_purchase for %s skipped: django-q is not installed", reference)

    return JsonResponse({"status": "success", "credited": float(credited_amount), "provider_received": float(provider_total_received)})

@login_required
def user_transactions(request):
    """
    List user transactions with optional search, date filtering, pagination,
    and CSV export.
    """
    wallet, _ = Wallet.objects.get_or_create(user=request.user)
    transactions = Transaction.objects.filter(user=request.user).order_by("-created_at")

    # Search
    query = request.GET.get("q", "")
    if query:
        transactions = transactions.filter(
            Q(reference__icontains=query) |
            Q(transaction_type__icontains=query) |
            Q(status__icontains=query)
        )

    # Date filtering
    start_date = request.GET.get("start_date")
    end_date = request.GET.get("end_date")
    if start_date:
        sd = parse_date(start_date)
        if sd:
            transactions = transactions.filter(created_at__date__gte=sd)
    if end_date:
        ed = parse_date(end_date)
        if ed:
            transactions = transactions.filter(created_at__date__lte=ed)

    # CSV export
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response['Content-Disposition'] = 'attachment; filename="transactions.csv"'
        writer = csv.writer(response)
        writer.writerow(["Reference", "Type", "Amount", "Status", "Date"])
        for tx in transactions:
            writer.writerow([
                tx.reference,
                tx.transaction_type,
                float(tx.amount),
                tx.status,
                tx.created_at.strftime("%Y-%m-%d %H:%M")
            ])
        return response

    # Pagination
    paginator = Paginator(transactions, 20)  # 20 per page
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    return render(request, "core/user_transactions.html", {
        "wallet": wallet,
        "transactions": page_obj,
        "query": query,
        "start_date": start_date,
        "end_date": end_date,
    })

@login_required
def wallet_balance_api(request):
    wallet, _ = Wallet.objects.get_or_create(user=request.user)
    return JsonResponse({"balance": float(wallet.balance or 0)})

@login_required
def sell_data_view(request):
    wallet, _ = Wallet.objects.get_or_create(user=request.user)
    return render(request, "core/sell_data.html", {"wallet": wallet})

@login_required
def get_plans(request):
    network = request.GET.get("network", "").strip()
    data_type = request.GET.get("data_type", "").strip().lower()

    plans = []

    if network and data_type:
        qs = PriceTable.objects.filter(
            network=network,
            plan_type__iexact=data_type,
            active=True,
        ).order_by("my_price")

        plans = [
            {
                "id": plan.id,
                "plan_name": plan.plan_name,
                "duration": getattr(plan, "duration", ""),
                "my_price": str(plan.my_price),  # safer than float
                "api_code": getattr(plan, "plan_code", plan.plan_name)
            }
            for plan in qs
        ]

    return JsonResponse({"plans": plans})

def generate_reference(length=12):
    """
    Generates a random alphanumeric reference for transactions.
    """
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=length))


def about(request):
    return render(request, "core/about.html")

def services(request):
    return render(request, "core/services.html")

def contact(request):
    return render(request, "core/contact.html")

def plans(request):
    """Public price list - read live from PriceTable so it always matches Buy Data and Buy Voucher."""
    type_labels = {"SME": "SME", "CG": "CG", "SPECIAL": "Special"}
    type_order = {"SME": 0, "CG": 1, "SPECIAL": 2}
    colors = {"9MOBILE": "#28a745", "GLO": "#ffc107", "MTN": "#007bff", "AIRTEL": "#dc3545"}
    names = {"9MOBILE": "9Mobile", "GLO": "Glo", "MTN": "MTN", "AIRTEL": "Airtel"}
    rows = list(PriceTable.objects.filter(active=True, network__in=list(colors)))
    networks = []
    for key in ("9MOBILE", "GLO", "MTN", "AIRTEL"):
        mine = sorted((p for p in rows if p.network == key),
                      key=lambda p: (type_order.get(p.plan_type, 9), p.my_price, p.plan_name))
        if not mine:
            continue
        items = []
        for p in mine:
            label = p.plan_name
            if p.duration and p.duration != "Varies":
                label = f"{label} - {p.duration}"
            price = p.my_price
            items.append({"plan_type": type_labels.get(p.plan_type, p.plan_type), "plan_name": label,
                          "our_price": int(price) if price == int(price) else price})
        networks.append({"name": names[key], "color": colors[key], "plans": items})
    return render(request, "core/plans.html", {"networks": networks})

# ===============================
# BRIGHTVENTUREZ DATA VAULT VIEWS
# ===============================
from django.core.cache import cache
from django.views.decorators.http import require_http_methods
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import make_password
from .models import DataVoucher, VoucherBatch
from .services import purchase_voucher_batch, redeem_data_voucher, set_voucher_pin, normalize_voucher_code

@login_required
def data_vault(request):
    vouchers = DataVoucher.objects.filter(owner=request.user).select_related("batch").order_by("-purchased_at")
    batches = VoucherBatch.objects.filter(owner=request.user).order_by("-created_at")[:20]
    return render(request, "core/data_vault.html", {"vouchers": vouchers, "batches": batches})

@login_required
def buy_data_voucher(request):
    """
    Buy Data Voucher - mirrors Buy Data: network -> data type -> plan (same /get_plans/ lookup),
    plus a quantity. Charges the wallet once, creates the vouchers, never calls the provider.
    """
    wallet, _ = Wallet.objects.get_or_create(user=request.user)
    state = {"network": "", "data_type": "", "plan_id": "", "quantity": 1}
    request_key = uuid.uuid4().hex

    if request.method == "POST":
        network = request.POST.get("network", "").strip().upper()
        data_type = request.POST.get("data_type", "").strip().upper()
        plan_id = request.POST.get("plan_id", "").strip()
        posted_key = request.POST.get("request_key", "").strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", posted_key):
            request_key = posted_key.lower()    # keep the same key so a double-click can never charge twice
        state.update({"network": network, "data_type": data_type, "plan_id": plan_id})
        try:
            state["quantity"] = int(request.POST.get("quantity", "1"))
        except (TypeError, ValueError):
            state["quantity"] = 1

        error = None
        plan = None
        if not (network and data_type and plan_id):
            error = "Please choose a network, data type and plan."
        elif network not in VALID_NETWORKS:
            error = "Please choose a valid network."
        elif not plan_id.isdigit():
            error = "Please select a valid data plan."
        else:
            plan = PriceTable.objects.filter(
                id=int(plan_id), network=network, plan_type__iexact=data_type, active=True,
            ).first()
            if not plan:
                error = "Invalid plan selected."

        if not error:
            ok, message, batch = purchase_voucher_batch(request.user, plan, state["quantity"], request_key)
            if ok:
                messages.success(request, f"{message} Batch: {batch.reference}")
                return redirect("core:data_vault")
            error = message
        messages.error(request, error)
        wallet.refresh_from_db()

    return render(request, "core/voucher_buy.html", {
        "wallet": wallet,
        "request_key": request_key,
        "state": state,
    })

@login_required
def voucher_detail(request, voucher_id):
    voucher = get_object_or_404(DataVoucher, pk=voucher_id, owner=request.user)
    if request.method == "POST":
        new_pin = request.POST.get("new_pin", "")
        if set_voucher_pin(voucher, request.user, new_pin):
            messages.success(request, "Voucher PIN updated successfully.")
        else:
            messages.error(request, "PIN must contain exactly four digits.")
        return redirect("core:voucher_detail", voucher_id=voucher.pk)
    return render(request, "core/voucher_detail.html", {"voucher": voucher})

def _client_ip(request):
    return request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip() or request.META.get("REMOTE_ADDR", "unknown")


def _rate_limited(bucket, ip, limit, seconds=600):
    key = f"{bucket}:{ip}"
    attempts = cache.get(key, 0)
    if attempts >= limit:
        return True
    cache.set(key, attempts + 1, seconds)
    return False


@require_http_methods(["GET", "POST"])
def redeem_voucher_public(request):
    result = None
    prefill = normalize_voucher_code(request.GET.get("code"))[:40]
    if request.method == "POST":
        phone = _normalize_phone(request.POST.get("phone", ""))
        phone_confirm = _normalize_phone(request.POST.get("phone_confirm", ""))
        if _rate_limited("voucher-redeem", _client_ip(request), 12):
            result = (False, "Too many attempts. Please wait and try again.", None)
        elif not phone:
            result = (False, "Enter a valid Nigerian mobile number.", None)
        elif phone != phone_confirm:
            result = (False, "The phone numbers do not match. Please confirm the number that should receive the data.", None)
        else:
            result = redeem_data_voucher(request.POST.get("code", ""), request.POST.get("pin", ""), phone, user=request.user if request.user.is_authenticated else None)
        prefill = normalize_voucher_code(request.POST.get("code"))[:40]
    return render(request, "core/redeem_voucher.html", {"result": result, "prefill_code": prefill})


@require_http_methods(["GET"])
def voucher_preview(request):
    if _rate_limited("voucher-preview", _client_ip(request), 40):
        return JsonResponse({"found": False, "message": "Too many lookups. Please wait a moment."}, status=429)
    code = normalize_voucher_code(request.GET.get("code"))
    voucher = DataVoucher.objects.filter(code=code).only("network", "plan_name", "duration", "status").first()
    if not voucher:
        return JsonResponse({"found": False, "message": "Voucher not found."}, status=404)
    if voucher.status != DataVoucher.AVAILABLE:
        return JsonResponse({"found": True, "available": False, "status": voucher.get_status_display(), "message": "This voucher is not available."})
    return JsonResponse({"found": True, "available": True, "network": voucher.network, "plan": voucher.plan_name, "duration": voucher.duration})


@login_required
def voucher_history(request):
    """Redeemed (and in-review) vouchers bought by this user, with recipient numbers."""
    vouchers = DataVoucher.objects.filter(owner=request.user, status__in=[DataVoucher.REDEEMED, DataVoucher.PROCESSING, DataVoucher.REVIEW]).select_related("batch").order_by("-redeemed_at", "-purchased_at")
    return render(request, "core/voucher_history.html", {"vouchers": vouchers})


@login_required
def voucher_batch_csv(request, reference):
    """CSV export of one purchase batch. Contains codes only; PINs are never exported in plain text."""
    batch = get_object_or_404(VoucherBatch, reference=reference, owner=request.user)
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{batch.reference}.csv"'
    writer = csv.writer(response)
    writer.writerow(["code", "network", "plan", "validity", "status", "guest_pin", "recipient_phone", "redeemed_at"])
    for v in batch.vouchers.order_by("id"):
        writer.writerow([v.code, v.network, v.plan_name, v.duration, v.get_status_display(), "CUSTOM (set by purchaser)" if v.pin_changed else "2099", v.recipient_phone, v.redeemed_at.strftime("%Y-%m-%d %H:%M") if v.redeemed_at else ""])
    return response


# ===============================
# PWA (installable app + offline support)
# ===============================
def pwa_manifest(request):
    response = render(request, "core/pwa/manifest.webmanifest", content_type="application/manifest+json")
    response["Cache-Control"] = "public, max-age=3600"
    return response


def pwa_service_worker(request):
    response = render(request, "core/pwa/sw.js", content_type="application/javascript")
    response["Cache-Control"] = "no-cache"          # browsers must always re-check for SW updates
    response["Service-Worker-Allowed"] = "/"
    return response


def pwa_offline(request):
    return render(request, "core/pwa/offline.html")
