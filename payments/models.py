from __future__ import annotations

from datetime import timedelta
import logging
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from accounts.models import UserRole
from orders.models import Order, format_currency

logger = logging.getLogger(__name__)


def validate_invoice_logo(upload):
    """Keep invoice branding uploads to small, browser-safe image files."""

    extension = Path(getattr(upload, "name", "")).suffix.lower()
    if extension not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValidationError("Upload a JPG, PNG, or WebP logo.")
    if getattr(upload, "size", 0) > 5 * 1024 * 1024:
        raise ValidationError("The logo must be 5 MB or smaller.")


def validate_invoice_signature(upload):
    """Accept clear signature scans in common image formats up to 5 MB."""

    extension = Path(getattr(upload, "name", "")).suffix.lower()
    if extension not in {".jpg", ".jpeg", ".png"}:
        raise ValidationError("Upload a JPG or PNG signature image.")
    if getattr(upload, "size", 0) > 5 * 1024 * 1024:
        raise ValidationError("The signature image must be 5 MB or smaller.")


def totals_by_currency(queryset, *, currency_field="currency", amount_field="amount", include_zero=False):
    """Return currency-separated totals without inventing an FX conversion."""

    amounts = {currency: Decimal("0.00") for currency in Payment.Currency.values}
    # Clear any caller ordering before grouping. Otherwise Django includes the
    # ordering columns in GROUP BY and produces multiple rows per currency.
    for row in queryset.order_by().values(currency_field).annotate(total=models.Sum(amount_field)):
        currency = str(row.get(currency_field) or "").upper()
        if currency in amounts:
            amounts[currency] = row["total"] or Decimal("0.00")
    return [
        {
            "currency": currency,
            "amount": amount,
            "display": format_currency(amount, currency),
        }
        for currency, amount in amounts.items()
        if include_zero or amount
    ]


class PaymentQuerySet(models.QuerySet):
    def successful(self):
        return self.filter(status=Payment.Status.SUCCEEDED)

    def total_amount(self):
        return self.aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")

    def totals_by_currency(self, include_zero=False):
        return totals_by_currency(self, include_zero=include_zero)


class Payment(models.Model):
    class Provider(models.TextChoices):
        STRIPE = "stripe", "Stripe"
        PAYSTACK = "paystack", "Paystack"
        MANUAL = "manual", "Manual"

    class Currency(models.TextChoices):
        GBP = "GBP", "GBP"
        EUR = "EUR", "EUR"
        USD = "USD", "USD"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"
        PARTIALLY_REFUNDED = "partially_refunded", "Partially refunded"
        # The learner left or replaced a hosted checkout before paying. A late
        # verified settlement for the same provider reference is still recorded.
        CANCELLED = "cancelled", "Checkout cancelled"

    OPEN_STATUSES = ("pending", "processing")
    SETTLED_STATUSES = ("succeeded", "partially_refunded", "refunded")

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="payments")
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payments")
    provider = models.CharField(max_length=16, choices=Provider.choices)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GBP)
    provider_reference = models.CharField(max_length=255, unique=True, null=True, blank=True)
    checkout_reference = models.CharField(max_length=255, unique=True, null=True, blank=True)
    checkout_url = models.URLField(max_length=500, blank=True)
    receipt_number = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    invoice_number = models.CharField(max_length=20, unique=True, null=True, blank=True, editable=False)
    provider_payload = models.JSONField(default=dict, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    confirmation_sent_at = models.DateTimeField(null=True, blank=True)
    # Set when verified money arrives that could not be applied to the order
    # automatically (for example the order was already paid or cancelled).
    # An administrator must review it and refund or reconcile it.
    attention_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PaymentQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["order", "status"]), models.Index(fields=["provider", "provider_reference"])]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(provider="paystack") | models.Q(currency="USD"),
                name="paystack_payment_currency_usd",
            ),
        ]

    def __str__(self):
        return self.receipt_number or f"Payment {self.pk or 'new'}"

    @property
    def provider_label(self):
        """Return a safe display label without re-enabling retired providers.

        Older deployments can contain Payoneer records. Those records remain
        part of the financial audit trail, but the removed provider must not
        appear as an active checkout choice or be mistaken for Stripe.
        """
        if self.provider == self.Provider.STRIPE:
            return self.Provider.STRIPE.label
        if self.provider == self.Provider.PAYSTACK:
            return self.Provider.PAYSTACK.label
        if self.provider == self.Provider.MANUAL:
            method = (self.provider_payload or {}).get("payment_method")
            return f"{method} (paid outside website)" if method else "Manual reconciliation"
        return "Legacy provider"

    @property
    def display_amount(self):
        return format_currency(self.amount, self.currency)

    @property
    def display_refunded_amount(self):
        return format_currency(self.refunded_amount, self.currency)

    @property
    def display_refundable_amount(self):
        return format_currency(self.refundable_amount, self.currency)

    @property
    def display_net_amount(self):
        return format_currency(self.net_amount, self.currency)

    @property
    def refunded_amount(self):
        """Return the cumulative, recorded refund amount for this payment."""
        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if "refunds" in prefetched:
            return sum((refund.amount for refund in prefetched["refunds"]), Decimal("0.00"))
        return self.refunds.aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")

    @property
    def refundable_amount(self):
        return max(self.amount - self.refunded_amount, Decimal("0.00"))

    @property
    def net_amount(self):
        return self.amount - self.refunded_amount

    @property
    def can_record_refund(self):
        return self.status in {self.Status.SUCCEEDED, self.Status.PARTIALLY_REFUNDED} and self.refundable_amount > 0

    def clean(self):
        errors = {}
        if self.client_id and self.order_id and self.client_id != self.order.client_id:
            errors["client"] = "Payment client must match the order client."
        if self.currency not in self.Currency.values:
            errors["currency"] = "Choose GBP, EUR, or USD."
        elif self.provider == self.Provider.PAYSTACK and self.currency != self.Currency.USD:
            errors["currency"] = "Paystack payments must use USD."
        if self.order_id:
            order_currency = str(getattr(self.order, "currency", self.Currency.GBP)).upper()
            if self.currency != order_currency:
                errors["currency"] = "Payment currency must match the order currency."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        super().save(*args, **kwargs)
        if is_new and not self.invoice_number:
            self.invoice_number = f"INV-{self.pk:06d}"
            type(self).objects.filter(pk=self.pk, invoice_number__isnull=True).update(invoice_number=self.invoice_number)

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def is_settled(self):
        return self.status in self.SETTLED_STATUSES

    @transaction.atomic
    def mark_succeeded(self, provider_reference, provider_payload=None):
        """Record a provider-verified settlement exactly once.

        Settlement is accepted from any non-settled state, including a
        cancelled checkout, because the provider has proved the money arrived.
        The order is released to writers only when the amount, currency and
        order state still match. Anything else is flagged for an
        administrator instead of being silently ignored.
        """

        payment = type(self).objects.select_for_update().get(pk=self.pk)
        if payment.status in {self.Status.SUCCEEDED, self.Status.PARTIALLY_REFUNDED, self.Status.REFUNDED}:
            self.refresh_from_db()
            return self
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        payment.status = self.Status.SUCCEEDED
        payment.provider_reference = provider_reference
        payment.provider_payload = provider_payload or {}
        payment.paid_at = timezone.now()
        attention = ""
        if payment.currency != order.currency or payment.amount != order.total_price:
            attention = "Paid amount does not match the current order total. Review and reconcile or refund."
        elif order.payment_status != Order.PaymentStatus.PENDING:
            attention = "This order was already paid by another payment. Refund the duplicate payment."
        elif order.status == Order.Status.CANCELLED:
            attention = "Payment arrived after the order was cancelled. Refund it or reopen the order."
        payment.attention_reason = attention
        payment.save(
            update_fields=["status", "provider_reference", "provider_payload", "paid_at", "attention_reason", "updated_at"]
        )
        if not payment.receipt_number:
            payment.receipt_number = f"RCT-{payment.pk:06d}"
            type(payment).objects.filter(pk=payment.pk, receipt_number__isnull=True).update(receipt_number=payment.receipt_number)
        if not attention:
            order.payment_status = Order.PaymentStatus.PAID
            became_available = order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
            if became_available:
                order.status = Order.Status.AVAILABLE
            order.save(update_fields=["payment_status", "status", "updated_at"])
            if became_available and not order.assigned_writer_id:
                order_id = order.pk
                # Approved writers hear about new paid work once it is committed.
                transaction.on_commit(lambda: _notify_order_available(order_id))
            # Any other checkout still open for this order can no longer be
            # used. Close it locally so the learner is never asked to pay twice.
            type(self).objects.filter(order=order, status__in=self.OPEN_STATUSES).exclude(pk=payment.pk).update(
                status=self.Status.CANCELLED, updated_at=timezone.now()
            )
        else:
            payment_id = payment.pk
            transaction.on_commit(lambda: _notify_payment_needs_review(payment_id))
        self.refresh_from_db()
        return self

    @transaction.atomic
    def mark_cancelled(self, reason=""):
        """Close an unpaid checkout. Returns True when this call closed it."""

        payment = type(self).objects.select_for_update().get(pk=self.pk)
        if payment.status not in self.OPEN_STATUSES:
            self.refresh_from_db()
            return False
        payload = dict(payment.provider_payload or {})
        payload["cancellation"] = {"reason": (reason or "Checkout cancelled.")[:255], "at": timezone.now().isoformat()}
        payment.status = self.Status.CANCELLED
        payment.provider_payload = payload
        payment.save(update_fields=["status", "provider_payload", "updated_at"])
        self.refresh_from_db()
        return True

    @transaction.atomic
    def mark_failed(self, reason=""):
        """Record a provider-reported payment failure for an open checkout."""

        payment = type(self).objects.select_for_update().get(pk=self.pk)
        if payment.status not in self.OPEN_STATUSES:
            self.refresh_from_db()
            return False
        payload = dict(payment.provider_payload or {})
        payload["failure"] = {"reason": (reason or "Payment failed.")[:255], "at": timezone.now().isoformat()}
        payment.status = self.Status.FAILED
        payment.provider_payload = payload
        payment.save(update_fields=["status", "provider_payload", "updated_at"])
        self.refresh_from_db()
        return True

    @classmethod
    @transaction.atomic
    def confirm_external_payment(
        cls,
        *,
        order_id,
        actor,
        provider_reference,
        confirmation_note,
        currency=None,
        claim_id=None,
        details=None,
    ):
        """Reconcile a verified off-platform payment for one unpaid order.

        The order row is locked before checking payment history.  Provider
        checkout creation takes the same lock, which prevents an external
        confirmation from racing a hosted checkout into a double-settlement.
        Abandoned, cancelled or failed online checkouts do not block the
        confirmation; an open checkout must be released by the caller first.
        When the learner sent a payment notice, pass its id so the notice is
        closed in the same transaction as the payment it produced.
        """

        if not actor or not getattr(actor, "is_administrator", False):
            raise ValueError("Only an administrator can confirm an external payment.")

        reference = (provider_reference or "").strip()
        note = (confirmation_note or "").strip()
        if not reference:
            raise ValueError("Enter the external payment reference.")
        if not note:
            raise ValueError("Enter a confirmation note.")

        order = Order.objects.select_for_update().select_related("client").get(pk=order_id)
        if (
            order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
            or order.payment_status != Order.PaymentStatus.PENDING
        ):
            raise ValueError("Only an unpaid order can be confirmed as externally paid.")
        if order.assigned_writer_id:
            raise ValueError("An assigned order cannot be confirmed through the external-payment flow.")
        if cls.objects.filter(order=order, status__in=cls.SETTLED_STATUSES).exists():
            raise ValueError("This order already has a settled payment and must not be paid twice.")
        if cls.objects.filter(order=order, status__in=cls.OPEN_STATUSES).exists():
            raise ValueError("Close the learner's open online checkout before confirming an external payment.")
        if cls.objects.filter(provider_reference=reference).exists():
            raise ValueError("This external payment reference has already been recorded.")

        claim = None
        open_claims = ExternalPaymentClaim.objects.select_for_update().filter(
            order=order, status=ExternalPaymentClaim.Status.SUBMITTED
        )
        if claim_id is not None:
            claim = open_claims.filter(pk=claim_id).first()
            if claim is None:
                raise ValueError("This payment notice has already been reviewed.")
        elif open_claims.exists():
            raise ValueError("The learner sent a payment notice for this order. Confirm it from the payment notice.")

        payment_currency = str(currency or getattr(order, "currency", cls.Currency.GBP)).upper()
        if payment_currency not in cls.Currency.values:
            raise ValueError("Choose GBP, EUR, or USD for the external payment.")
        if payment_currency != order.currency:
            order.reprice_for_currency(payment_currency)

        payload = {
            "source": "payment_notice" if claim else "external_payment_confirmation",
            "confirmation_note": note,
            "confirmed_by_id": actor.pk,
        }
        if claim:
            payload["payment_notice_id"] = claim.pk
        payload.update({key: value for key, value in (details or {}).items() if value not in (None, "")})

        try:
            # Save the unique external reference at creation time so the
            # database remains the final authority during concurrent requests.
            with transaction.atomic():
                payment = cls.objects.create(
                    order=order,
                    client=order.client,
                    provider=cls.Provider.MANUAL,
                    amount=order.total_price,
                    currency=payment_currency,
                    provider_reference=reference,
                    provider_payload=payload,
                )
                payment.mark_succeeded(reference, payment.provider_payload)
        except IntegrityError as exc:
            raise ValueError("This external payment reference has already been recorded.") from exc

        if claim:
            claim.status = ExternalPaymentClaim.Status.CONFIRMED
            claim.payment = payment
            claim.reviewed_by = actor
            claim.reviewed_at = timezone.now()
            claim.review_note = note
            claim.save(update_fields=["status", "payment", "reviewed_by", "reviewed_at", "review_note", "updated_at"])

        return cls.objects.select_related("order", "client").get(pk=payment.pk)

    @transaction.atomic
    def record_refund(self, *, amount, provider_reference, reason, recorded_by=None):
        """Record a verified provider refund and synchronize the order payment state.

        The hosted providers are not asked to refund from this method. An
        administrator records the provider's confirmed refund reference here,
        which keeps the local ledger accurate without treating a browser action
        as proof of an external financial transaction.
        """
        payment = type(self).objects.select_for_update().select_related("order").get(pk=self.pk)
        try:
            refund_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        except Exception as exc:
            raise ValueError("Refund amount is invalid.") from exc
        if payment.status not in {self.Status.SUCCEEDED, self.Status.PARTIALLY_REFUNDED}:
            raise ValueError("Only settled payments can be refunded.")
        if refund_amount <= 0:
            raise ValueError("Refund amount is invalid.")
        previous_refunds = PaymentRefund.objects.filter(payment=payment).aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")
        if refund_amount > payment.amount - previous_refunds:
            raise ValueError("Refund amount exceeds the remaining refundable amount.")

        normalized_reference = (provider_reference or "").strip() or None
        if normalized_reference and PaymentRefund.objects.filter(provider_reference=normalized_reference).exists():
            raise ValueError("This provider refund reference has already been recorded.")

        try:
            # Isolate the unique-reference check so an already-recorded
            # provider reference does not leave the outer ledger transaction
            # unusable when we return a validation error to the form.
            with transaction.atomic():
                refund = PaymentRefund.objects.create(
                    payment=payment,
                    amount=refund_amount,
                    provider_reference=normalized_reference,
                    reason=(reason or "").strip(),
                    recorded_by=recorded_by,
                )
        except IntegrityError as exc:
            raise ValueError("This provider refund reference has already been recorded.") from exc
        total_refunded = previous_refunds + refund_amount
        payment.status = self.Status.REFUNDED if total_refunded == payment.amount else self.Status.PARTIALLY_REFUNDED
        payment.save(update_fields=["status", "updated_at"])
        payment.order.payment_status = (
            Order.PaymentStatus.REFUNDED
            if payment.status == self.Status.REFUNDED
            else Order.PaymentStatus.PARTIALLY_REFUNDED
        )
        payment.order.save(update_fields=["payment_status", "updated_at"])
        WriterPayout.hold_for_refund(payment.order, refund)
        self.refresh_from_db()
        return refund


class PaymentRefund(models.Model):
    """A non-destructive ledger entry for a confirmed payment refund."""

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    provider_reference = models.CharField(max_length=255, unique=True, null=True, blank=True)
    reason = models.TextField(max_length=1000, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_payment_refunds",
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [models.Index(fields=["payment", "recorded_at"])]

    def __str__(self):
        return f"Refund {self.pk or 'new'} for {self.payment}"


PAYMENT_PROOF_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic"}
PAYMENT_PROOF_MAX_BYTES = 10 * 1024 * 1024


def validate_payment_proof(upload):
    """Receipts and screenshots only: a PDF or a common image format up to 10 MB."""

    extension = Path(getattr(upload, "name", "")).suffix.lower()
    if extension not in PAYMENT_PROOF_EXTENSIONS:
        raise ValidationError("Upload the receipt as a PDF, JPG, PNG, WebP or HEIC file.")
    if getattr(upload, "size", 0) > PAYMENT_PROOF_MAX_BYTES:
        raise ValidationError("The receipt must be 10 MB or smaller.")


def payment_proof_path(instance, filename):
    # A random name keeps receipts unguessable; the original name is kept separately.
    suffix = Path(filename).suffix.lower()[:8]
    return f"payment-proofs/{timezone.now():%Y/%m}/{uuid4().hex}{suffix}"


class ExternalPaymentClaim(models.Model):
    """A learner's notice that they paid an order outside the website.

    A notice never marks an order paid by itself. An administrator must find
    the money in the business account or payment-provider dashboard, then
    confirm it, which creates a manual Payment through
    ``Payment.confirm_external_payment``. A receipt or screenshot is
    supporting evidence only: it can be edited or faked, so it is never proof.
    """

    class Method(models.TextChoices):
        BANK_TRANSFER = "bank_transfer", "Bank transfer"
        MOBILE_MONEY = "mobile_money", "Mobile money"
        PAYPAL = "paypal", "PayPal"
        MONEY_TRANSFER = "money_transfer", "Money transfer service"
        CARD_LINK = "card_link", "Card payment link from support"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Awaiting verification"
        CONFIRMED = "confirmed", "Confirmed"
        REJECTED = "rejected", "Not confirmed"
        WITHDRAWN = "withdrawn", "Withdrawn"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="payment_claims")
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payment_claims")
    method = models.CharField(max_length=24, choices=Method.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=3, choices=Payment.Currency.choices)
    paid_on = models.DateField()
    payer_name = models.CharField(max_length=150)
    transaction_reference = models.CharField(max_length=120)
    paid_to = models.CharField(max_length=150, blank=True)
    proof = models.FileField(upload_to=payment_proof_path, blank=True, validators=[validate_payment_proof])
    proof_filename = models.CharField(max_length=255, blank=True, editable=False)
    note = models.TextField(max_length=1000, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SUBMITTED)
    review_note = models.TextField(max_length=1000, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_payment_claims",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    payment = models.OneToOneField(
        Payment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_notice",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["order"],
                condition=models.Q(status="submitted"),
                name="one_open_payment_notice_per_order",
            ),
        ]

    def __str__(self):
        return f"Payment notice {self.pk or 'new'} for {self.order}"

    def save(self, *args, **kwargs):
        if self.proof and not self.proof_filename:
            self.proof_filename = Path(self.proof.name).name[:255]
        self.transaction_reference = (self.transaction_reference or "").strip()
        super().save(*args, **kwargs)

    @property
    def is_open(self):
        return self.status == self.Status.SUBMITTED

    @property
    def display_amount(self):
        return format_currency(self.amount, self.currency)

    @property
    def amount_due(self):
        """The order price in the currency the learner says they paid."""

        return amount_due_in_currency(self.order, self.currency)

    @property
    def display_amount_due(self):
        return format_currency(self.amount_due, self.currency)

    @property
    def amount_matches(self):
        return self.amount == self.amount_due

    @property
    def proof_is_image(self):
        return Path(self.proof.name).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"} if self.proof else False

    def duplicate_references(self):
        """Other records that used the same transaction reference."""

        reference = self.transaction_reference
        return {
            "payments": Payment.objects.filter(provider_reference__iexact=reference).select_related("order"),
            "notices": ExternalPaymentClaim.objects.filter(transaction_reference__iexact=reference)
            .exclude(pk=self.pk)
            .select_related("order"),
        }

    @transaction.atomic
    def withdraw(self, *, actor):
        claim = type(self).objects.select_for_update().get(pk=self.pk)
        if claim.client_id != actor.pk:
            raise ValueError("Only the learner who sent this payment notice can withdraw it.")
        if not claim.is_open:
            raise ValueError("This payment notice has already been reviewed.")
        claim.status = self.Status.WITHDRAWN
        claim.reviewed_at = timezone.now()
        claim.save(update_fields=["status", "reviewed_at", "updated_at"])
        return claim

    @transaction.atomic
    def reject(self, *, actor, reason):
        if not getattr(actor, "is_administrator", False):
            raise ValueError("Only an administrator can review a payment notice.")
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("Tell the learner why the payment could not be confirmed.")
        claim = type(self).objects.select_for_update().get(pk=self.pk)
        if not claim.is_open:
            raise ValueError("This payment notice has already been reviewed.")
        claim.status = self.Status.REJECTED
        claim.review_note = reason
        claim.reviewed_by = actor
        claim.reviewed_at = timezone.now()
        claim.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at", "updated_at"])
        transaction.on_commit(lambda: _notify_payment_notice_rejected(claim.pk))
        return claim


def amount_due_in_currency(order, currency):
    """What an unpaid order costs in ``currency`` at today's rates, without saving."""

    currency = str(currency or order.currency).upper()
    if currency == order.currency:
        return order.total_price
    from orders.models import PricingConfiguration

    configuration = PricingConfiguration.current()
    _pages, total = Order.calculate_pricing(
        order.word_count, configuration.words_per_page, configuration.price_for(currency)
    )
    return total


class WriterPayoutQuerySet(models.QuerySet):
    def for_writer(self, writer):
        return self.filter(writer=writer)

    def total_amount(self):
        return self.aggregate(total=models.Sum("amount"))["total"] or Decimal("0.00")


class WriterPayout(models.Model):
    """A local, manually reconciled ledger record for one completed writer order.

    This model deliberately does not initiate a transfer with Stripe or any
    other provider. A payout becomes paid only when an administrator
    records a completed external transfer and its reconciliation reference.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ON_HOLD = "on_hold", "On hold"
        PAID = "paid", "Paid"

    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="writer_payout")
    writer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="writer_payouts",
        limit_choices_to={"role": UserRole.WRITER},
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    currency = models.CharField(max_length=3, default="GBP", editable=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    hold_reason = models.TextField(max_length=1000, blank=True)
    payout_reference = models.CharField(max_length=255, unique=True, null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_writer_payouts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = WriterPayoutQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["writer", "status"], name="payments_wr_writer__8a81a1_idx"),
            models.Index(fields=["status", "paid_at"], name="payments_wr_status__a06713_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=Decimal("0.00")), name="writer_payout_amount_positive"),
            models.CheckConstraint(condition=models.Q(currency="GBP"), name="writer_payout_currency_gbp"),
        ]

    def __str__(self):
        return f"Writer payout for {self.order.order_number or self.order_id}"

    @classmethod
    @transaction.atomic
    def ensure_for_order(cls, order):
        """Return the order's payout, creating it only when it is eligible.

        A row lock on the order serializes normal completion flows and the
        one-to-one relation is the final guard against duplicate records.
        Invalid or incomplete orders return ``None`` rather than producing a
        financial ledger record prematurely.
        """

        if not getattr(order, "pk", None):
            return None
        # ``assigned_writer`` is nullable. On PostgreSQL, joining it here
        # makes ``SELECT ... FOR UPDATE`` try to lock the nullable side of an
        # outer join, which PostgreSQL rejects. Lock the mutable order row
        # first, then resolve the assigned writer only after it is eligible.
        locked_order = Order.objects.select_for_update().get(pk=order.pk)
        existing = cls.objects.select_for_update().filter(order=locked_order).first()
        if existing:
            return existing
        if (
            locked_order.status != Order.Status.COMPLETED
            or not locked_order.assigned_writer_id
            or locked_order.writer_total is None
            or locked_order.writer_total <= Decimal("0.00")
        ):
            return None
        writer = locked_order.assigned_writer
        try:
            # The nested transaction keeps an unlikely unique-race from
            # invalidating the outer completion transaction on databases that
            # do not enforce row locks in the same way as PostgreSQL.
            with transaction.atomic():
                return cls.objects.create(
                    order=locked_order,
                    writer=writer,
                    amount=locked_order.writer_total,
                )
        except IntegrityError:
            return cls.objects.get(order=locked_order)

    @classmethod
    def hold_for_refund(cls, order, refund):
        """Stop an unpaid writer payout when the learner has been refunded.

        Marketplaces hold the seller's funds while a refund or dispute is
        open. A payout that was already paid cannot be held, so the
        administrators are alerted to review it instead.
        """

        payout = cls.objects.select_for_update().filter(order=order).first()
        if payout is None:
            return None
        if payout.status == cls.Status.PAID:
            payout_id = payout.pk
            transaction.on_commit(lambda: _notify_refund_after_payout(payout_id))
            return payout
        reason = (
            f"Learner refund of {format_currency(refund.amount, refund.payment.currency)} recorded on "
            f"{timezone.localdate():%d %b %Y}. Review before paying the writer."
        )
        payout.status = cls.Status.ON_HOLD
        payout.hold_reason = reason
        payout.payout_reference = None
        payout.paid_at = None
        payout.recorded_by = None
        payout.save()
        return payout

    def clean(self):
        errors = {}
        order = self.order if self.order_id else None
        writer = self.writer if self.writer_id else None
        recorded_by = self.recorded_by if self.recorded_by_id else None

        if self.currency != "GBP":
            errors["currency"] = "Writer payouts must be recorded in GBP."
        if self.amount is None or self.amount <= Decimal("0.00"):
            errors["amount"] = "Payout amount must be greater than zero."
        if writer and writer.role != UserRole.WRITER:
            errors["writer"] = "Payouts can be linked only to writer accounts."
        if order:
            if order.status != Order.Status.COMPLETED:
                errors["order"] = "A payout can be created only for a completed order."
            if not order.assigned_writer_id:
                errors["order"] = "A payout requires an order assigned to a writer."
            elif self.writer_id and order.assigned_writer_id != self.writer_id:
                errors["writer"] = "Payout writer must match the order's assigned writer."
            if order.writer_total is None or order.writer_total <= Decimal("0.00"):
                errors["order"] = "The order must have a positive writer total before payout creation."
            elif self.amount is not None and self.amount != order.writer_total:
                errors["amount"] = "Payout amount must equal the order's writer total."

        if self.status == self.Status.PENDING:
            if self.hold_reason:
                errors["hold_reason"] = "A pending payout cannot have a hold reason."
            if self.payout_reference or self.paid_at or self.recorded_by_id:
                errors["status"] = "Reconciliation details are allowed only for a paid payout."
        elif self.status == self.Status.ON_HOLD:
            if not self.hold_reason:
                errors["hold_reason"] = "Provide a reason when placing a payout on hold."
            if self.payout_reference or self.paid_at or self.recorded_by_id:
                errors["status"] = "A held payout cannot include paid reconciliation details."
        elif self.status == self.Status.PAID:
            if self.hold_reason:
                errors["hold_reason"] = "A paid payout cannot retain a hold reason."
            if not self.payout_reference:
                errors["payout_reference"] = "A completed external transfer reference is required."
            if not self.paid_at:
                errors["paid_at"] = "Record when the payout was reconciled."
            if not self.recorded_by_id:
                errors["recorded_by"] = "Record the administrator who reconciled the payout."
            elif recorded_by and not recorded_by.is_administrator:
                errors["recorded_by"] = "Only an administrator can reconcile a payout."

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.hold_reason = (self.hold_reason or "").strip()
        self.payout_reference = (self.payout_reference or "").strip() or None
        self.full_clean()
        return super().save(*args, **kwargs)

    @transaction.atomic
    def transition_to(self, *, status, actor, hold_reason="", payout_reference=""):
        """Reconcile a payout state without claiming to send provider funds."""

        payout = type(self).objects.select_for_update().select_related("order", "writer").get(pk=self.pk)
        if not actor or not getattr(actor, "is_administrator", False):
            raise ValueError("Only an administrator can manage a writer payout.")
        if payout.status == self.Status.PAID:
            raise ValueError("A paid payout is immutable in the local ledger.")
        if status not in self.Status.values:
            raise ValueError("Choose a valid payout status.")

        payout.status = status
        payout.hold_reason = ""
        payout.payout_reference = None
        payout.paid_at = None
        payout.recorded_by = None
        if status == self.Status.ON_HOLD:
            payout.hold_reason = (hold_reason or "").strip()
        elif status == self.Status.PAID:
            reference = (payout_reference or "").strip()
            if not reference:
                raise ValueError("A completed external transfer reference is required before marking paid.")
            if type(payout).objects.exclude(pk=payout.pk).filter(payout_reference=reference).exists():
                raise ValueError("This payout reference has already been recorded.")
            payout.payout_reference = reference
            payout.paid_at = timezone.now()
            payout.recorded_by = actor
        payout.save(
            update_fields=[
                "status",
                "hold_reason",
                "payout_reference",
                "paid_at",
                "recorded_by",
                "updated_at",
            ]
        )
        self.refresh_from_db()
        return self


def _notify_payment_needs_review(payment_id):
    from communications.services import notify_payment_needs_review

    notify_payment_needs_review(Payment.objects.select_related("order", "client").get(pk=payment_id))


def _notify_order_available(order_id):
    """Alert approved writers; a failed alert must never undo a confirmed payment."""

    try:
        from communications.services import notify_order_available

        notify_order_available(Order.objects.get(pk=order_id))
    except Exception:
        logger.exception("Unable to send new-order alerts to writers", extra={"order_id": order_id})


def _notify_payment_notice_rejected(claim_id):
    from communications.services import notify_payment_notice_rejected

    notify_payment_notice_rejected(ExternalPaymentClaim.objects.select_related("order", "client").get(pk=claim_id))


def _notify_refund_after_payout(payout_id):
    from communications.services import notify_refund_after_payout

    notify_refund_after_payout(WriterPayout.objects.select_related("order", "writer").get(pk=payout_id))


def default_invoice_due_date():
    return timezone.localdate() + timedelta(days=14)


def _invoice_address(instance, owner, legacy_field):
    parts = (
        getattr(instance, f"{owner}_address_line_1", ""),
        getattr(instance, f"{owner}_city", ""),
        getattr(instance, f"{owner}_postal_code", ""),
        getattr(instance, f"{owner}_country", ""),
    )
    structured = "\n".join(part.strip() for part in parts if part and part.strip())
    return structured or getattr(instance, legacy_field, "").strip()


class InvoiceBusinessProfile(models.Model):
    """Editable seller defaults used when administrators prepare invoices."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    business_name = models.CharField(max_length=200, default="The Skills and Business Hub")
    business_address = models.TextField(blank=True, default="")
    business_address_line_1 = models.CharField(max_length=255, blank=True)
    business_city = models.CharField(max_length=120, blank=True)
    business_postal_code = models.CharField(max_length=40, blank=True)
    business_country = models.CharField(max_length=100, blank=True)
    business_email = models.EmailField(blank=True)
    business_phone = models.CharField(max_length=40, blank=True)
    tax_registration_number = models.CharField(max_length=80, blank=True)
    payment_instructions = models.TextField(blank=True)
    payment_terms = models.CharField(max_length=120, default="Due within 14 days")
    logo = models.ImageField(upload_to="invoices/business-logos/", blank=True, validators=[validate_invoice_logo])
    signature = models.ImageField(
        upload_to="invoices/business-signatures/",
        blank=True,
        validators=[validate_invoice_signature],
    )
    signatory_name = models.CharField(max_length=120, blank=True)
    signatory_title = models.CharField(max_length=120, default="Business Founder", blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Invoice business profile"
        verbose_name_plural = "Invoice business profile"

    def __str__(self):
        return self.business_name

    @property
    def business_address_display(self):
        return _invoice_address(self, "business", "business_address")

    def save(self, *args, **kwargs):
        self.pk = 1
        old_logo_name = type(self).objects.filter(pk=1).values_list("logo", flat=True).first()
        old_signature_name = type(self).objects.filter(pk=1).values_list("signature", flat=True).first()
        super().save(*args, **kwargs)
        if old_logo_name and old_logo_name != self.logo.name:
            storage = self.logo.storage
            transaction.on_commit(lambda: storage.delete(old_logo_name))
        if old_signature_name and old_signature_name != self.signature.name:
            storage = self.signature.storage
            transaction.on_commit(lambda: storage.delete(old_signature_name))


class Invoice(models.Model):
    class Currency(models.TextChoices):
        GBP = "GBP", "British pound (GBP £)"
        EUR = "EUR", "Euro (EUR €)"
        USD = "USD", "US dollar (USD $)"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Sent"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    class Style(models.TextChoices):
        OCEAN = "ocean", "Ocean Blue"
        BERRY = "berry", "Berry Violet"
        SUNSET = "sunset", "Warm Sunset"

    invoice_number = models.CharField(max_length=32, unique=True, null=True, blank=True, editable=False)
    business_name = models.CharField(max_length=200, default="The Skills and Business Hub")
    business_address = models.TextField(blank=True, default="")
    business_address_line_1 = models.CharField(max_length=255, blank=True)
    business_city = models.CharField(max_length=120, blank=True)
    business_postal_code = models.CharField(max_length=40, blank=True)
    business_country = models.CharField(max_length=100, blank=True)
    business_email = models.EmailField()
    business_phone = models.CharField(max_length=40, blank=True)
    tax_registration_number = models.CharField(max_length=80, blank=True)
    payment_instructions = models.TextField(blank=True)
    payment_terms = models.CharField(max_length=120, default="Due within 14 days")
    business_logo = models.ImageField(upload_to="invoices/logos/", blank=True, validators=[validate_invoice_logo])
    business_signature = models.ImageField(
        upload_to="invoices/signatures/",
        blank=True,
        validators=[validate_invoice_signature],
    )
    business_signatory_name = models.CharField(max_length=120, blank=True)
    business_signatory_title = models.CharField(max_length=120, default="Business Founder", blank=True)
    customer_name = models.CharField(max_length=200)
    customer_email = models.EmailField()
    customer_address = models.TextField(blank=True, default="")
    customer_address_line_1 = models.CharField(max_length=255, blank=True)
    customer_city = models.CharField(max_length=120, blank=True)
    customer_postal_code = models.CharField(max_length=40, blank=True)
    customer_country = models.CharField(max_length=100, blank=True)
    issue_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(default=default_invoice_due_date)
    service_date = models.DateField(null=True, blank=True)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GBP)
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0.00"))])
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("100.00"))],
    )
    style = models.CharField(max_length=12, choices=Style.choices, default=Style.SUNSET)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_invoices")
    sent_at = models.DateTimeField(null=True, blank=True)
    send_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["status", "due_date"]), models.Index(fields=["customer_email"])]

    def __str__(self):
        return self.invoice_number or f"Invoice {self.pk or 'new'}"

    @property
    def business_address_display(self):
        return _invoice_address(self, "business", "business_address")

    @property
    def customer_address_display(self):
        return _invoice_address(self, "customer", "customer_address")

    def save(self, *args, **kwargs):
        is_new = self._state.adding
        old_logo_name = None
        old_signature_name = None
        if not is_new:
            old_assets = type(self).objects.filter(pk=self.pk).values("business_logo", "business_signature").first()
            if old_assets:
                old_logo_name = old_assets["business_logo"]
                old_signature_name = old_assets["business_signature"]
        super().save(*args, **kwargs)
        if is_new and not self.invoice_number:
            self.invoice_number = f"TSBH-{self.issue_date.year}-{self.pk:06d}"
            type(self).objects.filter(pk=self.pk, invoice_number__isnull=True).update(invoice_number=self.invoice_number)
        if old_logo_name and old_logo_name != self.business_logo.name:
            storage = self.business_logo.storage
            transaction.on_commit(lambda: storage.delete(old_logo_name))
        if old_signature_name and old_signature_name != self.business_signature.name:
            storage = self.business_signature.storage
            transaction.on_commit(lambda: storage.delete(old_signature_name))

    @property
    def subtotal(self):
        return sum((item.line_total for item in self.items.all()), Decimal("0.00")).quantize(Decimal("0.01"))

    @property
    def taxable_amount(self):
        return max(self.subtotal - self.discount_amount, Decimal("0.00")).quantize(Decimal("0.01"))

    @property
    def tax_amount(self):
        return (self.taxable_amount * self.tax_rate / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def total_amount(self):
        return (self.taxable_amount + self.tax_amount).quantize(Decimal("0.01"))

    @property
    def display_total(self):
        return format_currency(self.total_amount, self.currency)


class InvoiceLineItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    description = models.CharField(max_length=500)
    quantity = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("1.00"), validators=[MinValueValidator(Decimal("0.01"))])
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "pk"]

    def __str__(self):
        return self.description

    @property
    def line_total(self):
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def clean(self):
        if self.quantity is not None and self.quantity <= 0:
            raise ValidationError({"quantity": "Quantity must be greater than zero."})
        if self.unit_price is not None and self.unit_price <= 0:
            raise ValidationError({"unit_price": "Unit price must be greater than zero."})
