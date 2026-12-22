from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone

from accounts.models import Country, UserRole
from orders.models import Order
from orders.validators import validate_uploaded_file


class Conversation(models.Model):
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name="conversations")
    subject = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_conversations")
    participants = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="conversations")
    is_closed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_message_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-last_message_at", "-created_at"]

    def __str__(self):
        return self.subject or f"Conversation {self.pk}"

    def includes(self, user):
        return user.is_administrator or self.participants.filter(pk=user.pk).exists()


class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sent_messages")
    body = models.TextField(max_length=5000, blank=True)
    attachment = models.FileField(upload_to="messages/%Y/%m/", blank=True, validators=[validate_uploaded_file])
    original_filename = models.CharField(max_length=255, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]

    def clean(self):
        if not self.body and not self.attachment:
            raise ValidationError("A message must have text or an attachment.")
        if self.sender_id and self.conversation_id and not self.conversation.includes(self.sender):
            raise ValidationError("Only a conversation participant can send a message.")

    def save(self, *args, **kwargs):
        if self.attachment:
            self.original_filename = self.attachment.name.rsplit("/", 1)[-1]
        super().save(*args, **kwargs)
        Conversation.objects.filter(pk=self.conversation_id).update(last_message_at=self.created_at)


class MessageReadReceipt(models.Model):
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="read_receipts")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="message_read_receipts")
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["message", "user"], name="unique_message_read_receipt")]


class AppNotification(models.Model):
    """A durable, recipient-specific dashboard notification.

    These records are intentionally separate from chat messages. They support
    operational events such as an order being placed and retain their unread
    state until the recipient explicitly clears it.
    """

    class Kind(models.TextChoices):
        ORDER_PLACED = "order_placed", "Order placed"
        ORDER_ASSIGNED = "order_assigned", "Order assigned"
        ORDER_REASSIGNED = "order_reassigned", "Order reassigned"
        ORDER_CANCELLED = "order_cancelled", "Order cancelled"
        ORDER_CLIENT_CANCELLED = "order_client_cancelled", "Order cancelled by client"
        ORDER_DELIVERED = "order_delivered", "Completed work delivered"
        CLIENT_FILES_ADDED = "client_files_added", "Client files added"
        ORDER_DEADLINE_APPROACHING = "order_deadline_approaching", "Order deadline approaching"
        WRITER_BID = "writer_bid", "Writer bid submitted"
        CLIENT_REVIEW = "client_review", "Client review received"
        WRITER_FEEDBACK = "writer_feedback", "Writer feedback received"
        PAYMENT_CONFIRMED = "payment_confirmed", "Payment confirmed"
        PAYMENT_NEEDS_REVIEW = "payment_needs_review", "Payment needs review"
        PAYOUT_UPDATED = "payout_updated", "Writer payout updated"
        PAYMENT_NOTICE = "payment_notice", "Payment made outside the website"
        WORK_SUBMITTED = "work_submitted", "Work submitted for review"
        REVISION_REQUESTED = "revision_requested", "Revision requested"
        COMPLAINT_SUBMITTED = "complaint_submitted", "Complaint submitted"
        COMPLAINT_UPDATED = "complaint_updated", "Complaint updated"
        WRITER_APPLICATION = "writer_application", "New writer application"
        BID_APPROVED = "bid_approved", "Bid approved"
        BID_DECLINED = "bid_declined", "Bid not approved"
        ORDER_OVERDUE = "order_overdue", "Order overdue"
        CLIENT_DEADLINE_NEAR = "client_deadline_near", "Client deadline near"
        EXTENSION_REQUESTED = "extension_requested", "More time requested"
        EXTENSION_DECIDED = "extension_decided", "More time decision"
        DEADLINE_CHANGED = "deadline_changed", "Deadline changed"
        WRITER_APPROVED = "writer_approved", "Writer account approved"
        ORDER_AVAILABLE = "order_available", "New order available"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="app_notifications",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="app_notifications",
    )
    kind = models.CharField(max_length=40, choices=Kind.choices)
    # A lifecycle event can occur more than once for one order, for example
    # when it is reassigned to a different writer.  Keep a stable per-event
    # key so retries remain idempotent without collapsing later events.
    event_key = models.CharField(max_length=96, blank=True, default="")
    title = models.CharField(max_length=255)
    body = models.TextField(max_length=3000)
    link = models.CharField(max_length=500, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "order", "kind", "event_key"],
                name="unique_app_notification_event",
            )
        ]
        indexes = [models.Index(fields=["recipient", "read_at", "created_at"])]

    def __str__(self):
        return self.title


class OrderPlacementEmailDelivery(models.Model):
    """Retry-safe email delivery record for a placed order notification."""

    class RecipientType(models.TextChoices):
        CLIENT = "client", "Client"
        ADMIN = "admin", "Administrator"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="placement_email_deliveries")
    recipient = models.EmailField()
    recipient_type = models.CharField(max_length=12, choices=RecipientType.choices)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "recipient", "recipient_type"],
                name="unique_order_placement_email_recipient",
            )
        ]
        indexes = [models.Index(fields=["sent_at", "created_at"])]

    def __str__(self):
        return f"{self.order.order_number} placement email to {self.recipient}"


class OrderLifecycleEmailDelivery(models.Model):
    """Retry-safe delivery record for an operational order lifecycle email.

    Lifecycle notices are distinct from placement confirmations because a
    single order may be assigned, reassigned, cancelled, and delivered over
    time.  The event key keeps each specific event independently idempotent.
    """

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lifecycle_email_deliveries")
    recipient = models.EmailField()
    kind = models.CharField(max_length=40, choices=AppNotification.Kind.choices)
    event_key = models.CharField(max_length=96)
    subject = models.CharField(max_length=255)
    body = models.TextField()
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    # A short-lived claim prevents two web workers from sending the same
    # operational notice at once.  A stale claim is eligible for retry.
    send_claimed_at = models.DateTimeField(null=True, blank=True)
    send_claim_token = models.CharField(max_length=64, blank=True, default="")
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "recipient", "kind", "event_key"],
                name="unique_order_lifecycle_email_event",
            )
        ]
        indexes = [models.Index(fields=["sent_at", "created_at"])]

    def __str__(self):
        return f"{self.order.order_number} {self.kind} email to {self.recipient}"


class TypingIndicator(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="typing_indicators")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="typing_indicators")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="unique_typing_indicator")]


class QuoteRequest(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        CLOSED = "closed", "Closed"

    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone_number = models.CharField(max_length=20)
    country = models.CharField(max_length=2, choices=Country.choices)
    word_count = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    requested_pages = models.DecimalField(max_digits=8, decimal_places=1, null=True, blank=True, validators=[MinValueValidator(0.1)])
    course_interest = models.CharField(max_length=50, blank=True)
    message = models.TextField(max_length=5000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    admin_response = models.TextField(blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"]), models.Index(fields=["email"])]

    def __str__(self):
        return f"Quote request from {self.email}"


class ContactRequest(models.Model):
    """A durable public support enquiry, separate from a priced quote request."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        IN_PROGRESS = "in_progress", "In progress"
        CLOSED = "closed", "Closed"

    name = models.CharField(max_length=160)
    email = models.EmailField()
    # Blank defaults retain historic enquiries created before contact details were required.
    phone_number = models.CharField(
        max_length=20,
        blank=True,
        default="",
        validators=[RegexValidator(r"^\+[1-9]\d{7,14}$", "Use international E.164 format with no spaces, for example +447700900000.")],
    )
    country = models.CharField(max_length=2, choices=Country.choices, blank=True, default="")
    subject = models.CharField(max_length=160, default="General enquiry")
    order_number = models.CharField(max_length=16, blank=True)
    message = models.TextField(max_length=5000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    admin_response = models.TextField(blank=True, max_length=5000)
    read_at = models.DateTimeField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["status", "-created_at"]
        indexes = [models.Index(fields=["status", "created_at"]), models.Index(fields=["email"])]

    def __str__(self):
        return f"Contact request from {self.email}"


class Complaint(models.Model):
    """An authenticated client complaint with a retained service history."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_REVIEW = "in_review", "In review"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    complaint_number = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="complaints")
    order = models.ForeignKey(Order, on_delete=models.PROTECT, null=True, blank=True, related_name="complaints")
    subject = models.CharField(max_length=160)
    details = models.TextField(max_length=5000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    admin_response = models.TextField(blank=True, max_length=5000)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="responded_complaints",
    )
    responded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["client", "status", "created_at"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self):
        return self.complaint_number or f"Complaint {self.pk or 'new'}"

    def clean(self):
        errors = {}
        if self.client_id and self.client.role != UserRole.CLIENT:
            errors["client"] = "Only a client account can submit a complaint."
        if self.order_id and self.client_id and self.order.client_id != self.client_id:
            errors["order"] = "A complaint can only refer to an order owned by this client."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        super().save(*args, **kwargs)
        if is_new and not self.complaint_number:
            complaint_number = f"CMP-{self.pk:06d}"
            type(self).objects.filter(pk=self.pk, complaint_number__isnull=True).update(complaint_number=complaint_number)
            self.complaint_number = complaint_number
