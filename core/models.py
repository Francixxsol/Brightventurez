from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.db.models.signals import post_save
from decimal import Decimal
from django.dispatch import receiver

# -------------------------------
# Global Choices
# -------------------------------
NETWORK_CHOICES = (
        ("01", "MTN"),
        ("02", "GLO"),
        ("03", "9MOBILE"),
        ("04", "AIRTEL"),
        ("smile", "SMILE"),
    )


TRANSACTION_TYPE = [
    ("Airtime Purchase", "Airtime Purchase"),
    ("Data Purchase", "Data Purchase"),
    ("Wallet Funding", "Wallet Funding"),
    ("Withdrawal", "Withdrawal"),
]

TRANSACTION_STATUS = [
    ("Pending", "Pending"),
    ("Successful", "Successful"),
    ("Failed", "Failed"),
]

REQUEST_STATUS = [
    ("Pending", "Pending"),
    ("Approved", "Approved"),
    ("Rejected", "Rejected"),
]

# -------------------------------
# Wallet Model
# -------------------------------

class Wallet(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=0.00)

    def __str__(self):
        return f"{self.user.username} - ₦{self.balance}"

    class Meta:
        verbose_name = "Wallet"
        verbose_name_plural = "Wallets"


# -------------------------------
# Wallet Transaction History
# -------------------------------
class WalletTransaction(models.Model):

    TRANSACTION_TYPES = (
        ("credit", "Credit"),
        ("debit", "Debit"),
        ("airtime", "Airtime"),
        ("data", "Data"),
    )

    STATUS_CHOICES = (
        ("pending", "Pending"),
        ("success", "Success"),
        ("failed", "Failed"),
        ("refunded", "Refunded"),
    )

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    reference = models.CharField(max_length=100, unique=True)
    transaction_type = models.CharField(max_length=20, choices=TRANSACTION_TYPES)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    description = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    idempotency_key = models.CharField(max_length=100, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} | {self.transaction_type} | ₦{self.amount} | {self.status}"

# -------------------------------
# Price Table (Data Plans)
# -------------------------------
class PriceTable(models.Model):

    PLAN_TYPE_CHOICES = [
        ("SME", "SME"),
        ("GIFTING", "Gifting"),
        ("CG", "Corporate Gifting"),
        ("CG_LITE", "CG Lite"),
        ("AWOOF", "Awoof Gifting"),
        ("DIRECT", "Direct Data"),
        ("DATACARD", "Data Card"),
        ("SMILE_DIRECT", "Smile Direct"),
        ("SPECIAL", "Special Plan"),  # ✅ Added
    ]

    plan_type = models.CharField(
        max_length=20,
        choices=PLAN_TYPE_CHOICES,
    )

    NETWORK_CHOICES = [
        ("MTN", "MTN"),
        ("GLO", "GLO"),
        ("AIRTEL", "AIRTEL"),
        ("9MOBILE", "9MOBILE"),
        ("SMILE", "SMILE"),
    ]

    network = models.CharField(
        max_length=20,
        choices=NETWORK_CHOICES
    )

    # ✅ MUST be integer for ePins
    network_id = models.PositiveIntegerField(
        help_text="ePins numeric network ID (e.g. MTN=1, GLO=2, 9MOBILE=3, AIRTEL=4)"
    )

    plan_type = models.CharField(
        max_length=20,
        choices=PLAN_TYPE_CHOICES,
        default="SME"
    )

    plan_name = models.CharField(max_length=100)

    duration = models.CharField(
        max_length=20,
        blank=True,
        null=True
    )

    vtu_cost = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    my_price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    # ✅ MUST be integer for ePins (this is DataPlan)
    plan_code = models.PositiveIntegerField(
        help_text="ePins epincode / DataPlan ID"
    )

    # Smile requires direct endpoint
    smile_direct = models.BooleanField(default=False)

    active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.network} | {self.plan_type} | {self.plan_name} | ₦{self.my_price}"

    class Meta:
        verbose_name = "Price Table"
        verbose_name_plural = "Price Tables"

# Sell Request (for manual sales or top-ups)
# -------------------------------
class SellRequest(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    network = models.CharField(max_length=20, choices=NETWORK_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    phone_number = models.CharField(max_length=15)
    status = models.CharField(max_length=20, choices=REQUEST_STATUS, default="Pending")
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.user.username} - {self.network} - ₦{self.amount}"

    class Meta:
        verbose_name = "Sell Request"
        verbose_name_plural = "Sell Requests"

# -------------------------------
# Helper Function: Auto-create Wallet when new User registers
# -------------------------------
@receiver(post_save, sender=User)
def create_user_wallet(sender, instance, created, **kwargs):
    if created:
        Wallet.objects.get_or_create(user=instance)

@receiver(post_save, sender=User)
def save_user_wallet(sender, instance, **kwargs):
    # Only make sure a wallet exists. It must NEVER re-save a (possibly stale) cached wallet:
    # that would overwrite the live balance every time a User is saved (e.g. on every login).
    Wallet.objects.get_or_create(user=instance)

class VTUTransaction(models.Model):

    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
        ("REFUNDED", "Refunded"),
    ]

    user = models.ForeignKey("auth.User", on_delete=models.CASCADE)
    reference = models.CharField(max_length=50, unique=True)

    service = models.CharField(max_length=20)  # airtime / data
    network = models.CharField(max_length=20)

    phone = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=10, decimal_places=2)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING"
    )

    response = models.JSONField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.reference} - {self.status}"


# ===============================
# BRIGHTVENTUREZ DATA VAULT
# ===============================
import secrets
import string
from django.contrib.auth.hashers import make_password, check_password

class VoucherBatch(models.Model):
    owner = models.ForeignKey(User, on_delete=models.PROTECT, related_name="voucher_batches")
    reference = models.CharField(max_length=40, unique=True)
    request_key = models.CharField(max_length=64, unique=True)
    network = models.CharField(max_length=20)
    plan_name = models.CharField(max_length=100)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.reference} - {self.quantity} vouchers"

class DataVoucher(models.Model):
    AVAILABLE = "AVAILABLE"
    PROCESSING = "PROCESSING"
    REDEEMED = "REDEEMED"
    REVIEW = "REVIEW"
    STATUS_CHOICES = [(AVAILABLE,"Available"),(PROCESSING,"Processing"),(REDEEMED,"Redeemed"),(REVIEW,"Under review")]

    batch = models.ForeignKey(VoucherBatch, on_delete=models.PROTECT, related_name="vouchers")
    owner = models.ForeignKey(User, on_delete=models.PROTECT, related_name="data_vouchers")
    code = models.CharField(max_length=40, unique=True)
    pin_hash = models.CharField(max_length=128)
    pin_changed = models.BooleanField(default=False)
    network = models.CharField(max_length=20)
    network_id = models.PositiveIntegerField()
    plan_name = models.CharField(max_length=100)
    plan_type = models.CharField(max_length=20)
    plan_code = models.PositiveIntegerField()
    duration = models.CharField(max_length=30, blank=True, default="")
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=AVAILABLE, db_index=True)
    recipient_phone = models.CharField(max_length=20, blank=True, default="")
    redeemed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="redeemed_data_vouchers")
    provider_reference = models.CharField(max_length=60, blank=True, default="")
    provider_response = models.JSONField(null=True, blank=True)
    purchased_at = models.DateTimeField(auto_now_add=True)
    redeemed_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.pk and not self.pin_hash:
            self.pin_hash = make_password("2099")
        super().save(*args, **kwargs)

    def check_pin(self, raw_pin):
        return check_password(str(raw_pin), self.pin_hash)

    @staticmethod
    def generate_code(network):
        prefix = {"MTN":"MTN", "GLO":"GLO", "AIRTEL":"AIR", "9MOBILE":"9MO"}.get(network.upper(), "BV")
        alphabet = string.ascii_uppercase + string.digits
        return prefix + "".join(secrets.choice(alphabet) for _ in range(12))

    def __str__(self):
        return f"{self.code} - {self.network} - {self.status}"


# ===============================
# USER PROFILE (phone number captured at registration)
# ===============================
class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    phone = models.CharField(max_length=15, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} - {self.phone}"
