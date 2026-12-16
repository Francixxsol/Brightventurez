# core/tasks.py
import json
from decimal import Decimal
from django.contrib.auth import get_user_model
from .models import Wallet, PriceTable
from .services import VTUService, WalletService
from django.utils import timezone

User = get_user_model()

def post_signup_tasks(user_id):
    """
    Runs in background after signup.
    Keep idempotent and minimal.
    """
    try:
        user = User.objects.get(id=user_id)
        Wallet.objects.get_or_create(user=user)
        # Add any welcome credit or send email here (use external mailer or another task)
    except User.DoesNotExist:
        return False
    return True


def process_auto_purchase_from_metadata(metadata, paystack_reference):
    """
    Called from the webhook via async_task. `metadata` is the Paystack metadata dict.
    The webhook has already credited the wallet, so we only have to spend it:
    VTUService debits the wallet itself and refunds it if the provider fails.
    """
    try:
        user = User.objects.get(id=metadata.get("user_id"))
    except (User.DoesNotExist, ValueError, TypeError):
        return {"error": "user_not_found"}

    purchase_type = metadata.get("purchase_type")
    phone = metadata.get("phone")

    if purchase_type == "data":
        plan = PriceTable.objects.filter(id=metadata.get("plan_id"), active=True).first()
        if not plan:
            return {"error": "plan_not_found"}
        result = VTUService.buy_data(
            user=user,
            plan_network=plan.network,
            plan_code=plan.plan_code,
            phone=phone,
            amount=plan.my_price,
        )
        return {"status": "provider_called", "response": result}

    if purchase_type == "airtime":
        try:
            amount = Decimal(str(metadata.get("amount", "0")))
        except Exception:
            return {"error": "invalid_amount"}
        if amount <= 0:
            return {"error": "invalid_amount"}
        result = VTUService.buy_airtime(
            user=user,
            network=metadata.get("network", ""),
            phone=phone,
            amount=amount,
        )
        return {"status": "provider_called", "response": result}

    return {"error": "unknown_purchase_type"}
