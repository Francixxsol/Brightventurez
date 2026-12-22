from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from .models import Wallet, WalletTransaction, PriceTable, SellRequest, DataVoucher, VoucherBatch, UserProfile
from django.urls import path
from django.utils.html import format_html
from django.template.response import TemplateResponse
# ---------------------------------------------------
# Inline Wallet under User (so you can see balance in user profile)
# ---------------------------------------------------
class WalletInline(admin.StackedInline):
    model = Wallet
    can_delete = False
    extra = 0
    fields = ('balance',)
    verbose_name_plural = 'Wallet'


# ---------------------------------------------------
# Extend the default User admin to include Wallet
# ---------------------------------------------------
class UserAdmin(BaseUserAdmin):
    inlines = [WalletInline]
    list_display = ('username', 'email', 'first_name', 'last_name', 'is_staff')
    search_fields = ('username', 'email')
    list_filter = ('is_staff', 'is_superuser', 'is_active')


# Re-register UserAdmin with Wallet inline
admin.site.unregister(User)
admin.site.register(User, UserAdmin)


# ---------------------------------------------------
# Wallet Admin
# ---------------------------------------------------
@admin.register(Wallet)
class WalletAdmin(admin.ModelAdmin):
    list_display = ('user', 'balance')
    search_fields = ('user__username',)
    readonly_fields = ('user',)
    list_per_page = 20


# ---------------------------------------------------
# Price Table Admin (for managing VTU plans and pricing)
# ---------------------------------------------------
@admin.register(PriceTable)
class PriceTableAdmin(admin.ModelAdmin):
    list_display = ('network', 'plan_name', 'vtu_cost', 'my_price')
    list_editable = ('vtu_cost', 'my_price')
    list_filter = ('network',)
    search_fields = ('plan_name',)
    list_per_page = 30


# ---------------------------------------------------
# Transaction Admin (for monitoring user activities)
# ---------------------------------------------------
@admin.register(WalletTransaction)
class WalletTransactionAdmin(admin.ModelAdmin):
    list_display = ('user', 'amount', 'transaction_type', 'status', 'created_at')
    list_filter = ('transaction_type', 'status')
    search_fields = ('user__username', 'transaction_type', 'status')
    list_per_page = 25

# ---------------------------------------------------
# Sell Request Admin (for manual sales or top-up requests)
# ---------------------------------------------------
@admin.register(SellRequest)
class SellRequestAdmin(admin.ModelAdmin):
    list_display = ('user', 'network', 'amount', 'status', 'created_at')
    list_filter = ('status', 'network')
    search_fields = ('user__username',)
    list_per_page = 25

admin.site.site_header = "BrightVenturez Admin"
admin.site.site_title = "BrightVenturez Dashboard"
admin.site.index_title = "Welcome to BrightVenturez VTU Panel"

class CustomAdminSite(admin.AdminSite):
    site_header = "Brightventurez Admin"

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('vtu-report/', self.admin_view(self.vtu_report_view), name="vtu-report"),
        ]
        return custom_urls + urls

    def vtu_report_view(self, request):
        context = dict(
            self.each_context(request),
            report=report
        )
        return TemplateResponse(request, "admin/vtu_report.html", context)

admin_site = CustomAdminSite(name='custom_admin')




@admin.register(VoucherBatch)
class VoucherBatchAdmin(admin.ModelAdmin):
    list_display = ("reference", "owner", "network", "plan_name", "quantity", "total_amount", "created_at")
    search_fields = ("reference", "owner__username")
    readonly_fields = ("reference", "request_key", "owner", "network", "plan_name", "quantity", "unit_price", "total_amount", "created_at")

@admin.register(DataVoucher)
class DataVoucherAdmin(admin.ModelAdmin):
    list_display = ("code", "owner", "network", "plan_name", "status", "recipient_phone", "purchased_at", "redeemed_at")
    list_filter = ("network", "status", "purchased_at")
    search_fields = ("code", "owner__username", "recipient_phone", "batch__reference")
    readonly_fields = ("batch", "owner", "code", "pin_hash", "pin_changed", "network", "network_id", "plan_name", "plan_type", "plan_code", "duration", "amount_paid", "recipient_phone", "redeemed_by", "provider_reference", "provider_response", "purchased_at", "redeemed_at")
    actions = ["confirm_delivered", "return_to_available"]

    @admin.action(description="Delivery CONFIRMED with provider -> mark as Redeemed")
    def confirm_delivered(self, request, queryset):
        """For vouchers stuck in Under review / Processing after you verified the data really arrived."""
        from django.utils import timezone
        from .models import VTUTransaction
        n = 0
        for v in queryset.filter(status__in=[DataVoucher.REVIEW, DataVoucher.PROCESSING]):
            v.status = DataVoucher.REDEEMED
            v.redeemed_at = v.redeemed_at or timezone.now()
            v.save(update_fields=["status", "redeemed_at"])
            VTUTransaction.objects.filter(reference=v.provider_reference).update(status="SUCCESS")
            n += 1
        self.message_user(request, f"{n} voucher(s) marked as redeemed.")

    @admin.action(description="Delivery NOT delivered -> return to Available (safe to redeem again)")
    def return_to_available(self, request, queryset):
        """Only use after checking the provider dashboard shows NO delivery for that reference."""
        from .models import VTUTransaction
        n = 0
        for v in queryset.filter(status__in=[DataVoucher.REVIEW, DataVoucher.PROCESSING]):
            v.status = DataVoucher.AVAILABLE
            v.recipient_phone = ""
            v.redeemed_by = None
            v.save(update_fields=["status", "recipient_phone", "redeemed_by"])
            VTUTransaction.objects.filter(reference=v.provider_reference).update(status="FAILED")
            n += 1
        self.message_user(request, f"{n} voucher(s) returned to Available.")


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "phone", "created_at")
    search_fields = ("user__username", "phone")

from .models import VTUTransaction
from .services import WalletService


@admin.register(VTUTransaction)
class VTUTransactionAdmin(admin.ModelAdmin):
    list_display = ("reference", "user", "service", "network", "phone", "amount", "status", "created_at")
    list_filter = ("status", "service", "network", "created_at")
    search_fields = ("reference", "phone", "user__username")
    readonly_fields = ("user", "reference", "service", "network", "phone", "amount", "response", "created_at")
    actions = ["mark_delivered", "refund_not_delivered"]

    @admin.action(description="Delivered (confirmed on provider dashboard) -> mark SUCCESS, keep payment")
    def mark_delivered(self, request, queryset):
        n = 0
        for tx in queryset.filter(status__iexact="pending"):
            tx.status = "success"
            tx.save(update_fields=["status"])
            WalletTransaction.objects.filter(reference=tx.reference).update(status="success")
            n += 1
        self.message_user(request, f"{n} transaction(s) marked successful.")

    @admin.action(description="NOT delivered (checked provider dashboard) -> refund the user's wallet")
    def refund_not_delivered(self, request, queryset):
        from django.db import transaction as dbtx
        n = 0
        for tx in queryset.filter(status__iexact="pending"):
            with dbtx.atomic():
                WalletService.credit_user(user=tx.user, amount=tx.amount, note=f"Refund - {tx.service} {tx.reference}",
                                          reference=f"RF{tx.reference}")
                WalletTransaction.objects.filter(reference=tx.reference).update(status="failed")
                tx.status = "failed"
                tx.save(update_fields=["status"])
            n += 1
        self.message_user(request, f"{n} transaction(s) refunded.")