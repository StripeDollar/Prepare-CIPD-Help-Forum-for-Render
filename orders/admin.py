from django.contrib import admin

from .models import Order, OrderAttachment, OrderBid, OrderSubmission, PricingConfiguration, RevisionRequest


class OrderAttachmentInline(admin.TabularInline):
    model = OrderAttachment
    extra = 0
    readonly_fields = ("original_filename", "file_size", "created_at")


class RevisionRequestInline(admin.TabularInline):
    model = RevisionRequest
    extra = 0
    readonly_fields = ("requested_by", "created_at", "resolved_at", "resolved_by")


class OrderBidInline(admin.TabularInline):
    model = OrderBid
    extra = 0
    readonly_fields = ("writer", "submitted_at", "reviewed_at")


@admin.register(PricingConfiguration)
class PricingConfigurationAdmin(admin.ModelAdmin):
    list_display = ("words_per_page", "gbp_price_per_page", "eur_price_per_page", "usd_price_per_page", "updated_at", "updated_by")

    def has_add_permission(self, request):
        return not PricingConfiguration.objects.exists()

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "assignment_title", "client", "assigned_writer", "status", "payment_status", "currency", "total_price", "deadline")
    list_filter = ("status", "payment_status", "currency", "priority", "course_level__provider")
    search_fields = (
        "order_number",
        "assignment_title",
        "manual_unit_code",
        "manual_unit_name",
        "client__email",
        "assigned_writer__email",
    )
    readonly_fields = ("order_number", "currency", "page_count", "words_per_page_snapshot", "price_per_page_snapshot", "total_price", "writer_total", "created_at", "updated_at", "cancelled_at")
    inlines = [OrderAttachmentInline, RevisionRequestInline, OrderBidInline]

    def has_delete_permission(self, request, obj=None):
        # Use the application admin flow so order-specific payment ledger
        # records are removed safely and published customer ratings survive.
        return False


admin.site.register(OrderSubmission)
