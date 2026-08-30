from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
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
    subject = models.CharField(max_length=160, default="General enquiry")
    order_number = models.CharField(max_length=16, blank=True)
    message = models.TextField(max_length=5000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NEW)
    admin_response = models.TextField(blank=True, max_length=5000)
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
