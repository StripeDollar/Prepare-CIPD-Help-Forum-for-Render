from django.contrib import admin

from .models import ExternalPaymentClaim, Payment, PaymentRefund, WriterPayout


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("receipt_number", "invoice_number", "order", "client", "provider_label", "currency", "amount", "status", "paid_at")
    list_filter = ("status", "currency")
    search_fields = ("receipt_number", "invoice_number", "provider_reference", "order__order_number", "client__email")
    readonly_fields = ("receipt_number", "invoice_number", "provider_reference", "provider_payload", "paid_at", "created_at", "updated_at")

    @admin.display(description="Provider")
    def provider_label(self, obj):
        return obj.provider_label


@admin.register(PaymentRefund)
class PaymentRefundAdmin(admin.ModelAdmin):
    list_display = ("payment", "amount", "provider_reference", "recorded_by", "recorded_at")
    search_fields = ("payment__receipt_number", "payment__invoice_number", "provider_reference", "reason")
    readonly_fields = ("payment", "amount", "provider_reference", "reason", "recorded_by", "recorded_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WriterPayout)
class WriterPayoutAdmin(admin.ModelAdmin):
    list_display = ("order", "writer", "amount", "currency", "status", "paid_at", "recorded_by")
    list_filter = ("status", "currency")
    search_fields = ("order__order_number", "writer__email", "payout_reference")
    readonly_fields = (
        "order",
        "writer",
        "amount",
        "currency",
        "status",
        "hold_reason",
        "payout_reference",
        "paid_at",
        "recorded_by",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExternalPaymentClaim)
class ExternalPaymentClaimAdmin(admin.ModelAdmin):
    """Read-only: notices are confirmed or declined from the payments area so the ledger stays consistent."""

    list_display = ("order", "client", "method", "currency", "amount", "transaction_reference", "status", "created_at")
    list_filter = ("status", "method", "currency")
    search_fields = ("order__order_number", "client__email", "transaction_reference", "payer_name")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
