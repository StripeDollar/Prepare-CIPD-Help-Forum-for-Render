from django.contrib import admin

from .models import (
    AppNotification,
    Complaint,
    ContactRequest,
    Conversation,
    Message,
    MessageReadReceipt,
    OrderPlacementEmailDelivery,
    QuoteRequest,
    TypingIndicator,
)


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    readonly_fields = ("sender", "created_at", "edited_at")


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "subject", "created_by", "order", "is_closed", "last_message_at")
    list_filter = ("is_closed",)
    search_fields = ("subject", "created_by__email", "order__order_number")
    filter_horizontal = ("participants",)
    inlines = [MessageInline]


@admin.register(QuoteRequest)
class QuoteRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "email", "country", "word_count", "requested_pages", "status")
    list_filter = ("status", "country")
    search_fields = ("email", "first_name", "last_name", "message")


@admin.register(ContactRequest)
class ContactRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "name", "email", "phone_number", "country", "subject", "order_number", "status")
    list_filter = ("status", "country")
    search_fields = ("name", "email", "phone_number", "subject", "order_number", "message")


@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):
    list_display = ("complaint_number", "created_at", "client", "order", "subject", "status", "responded_by")
    list_filter = ("status",)
    search_fields = ("complaint_number", "client__email", "order__order_number", "subject")
    readonly_fields = ("complaint_number", "created_at", "updated_at", "responded_at")


admin.site.register(MessageReadReceipt)
admin.site.register(TypingIndicator)


@admin.register(AppNotification)
class AppNotificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "recipient", "kind", "order", "title", "read_at")
    list_filter = ("kind", "read_at")
    search_fields = ("recipient__email", "order__order_number", "title", "body")
    readonly_fields = ("created_at",)


@admin.register(OrderPlacementEmailDelivery)
class OrderPlacementEmailDeliveryAdmin(admin.ModelAdmin):
    list_display = ("order", "recipient", "recipient_type", "attempts", "last_attempt_at", "sent_at")
    list_filter = ("recipient_type", "sent_at")
    search_fields = ("order__order_number", "recipient")
    readonly_fields = ("created_at", "last_attempt_at", "sent_at", "attempts")
