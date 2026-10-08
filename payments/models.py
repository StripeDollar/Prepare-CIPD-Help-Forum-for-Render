from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from accounts.models import UserRole
from orders.models import Order, format_currency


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
            return "Manual reconciliation"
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

    @transaction.atomic
    def mark_succeeded(self, provider_reference, provider_payload=None):
        payment = type(self).objects.select_for_update().select_related("order").get(pk=self.pk)
        if payment.status in {self.Status.SUCCEEDED, self.Status.PARTIALLY_REFUNDED, self.Status.REFUNDED}:
            return payment
        payment.status = self.Status.SUCCEEDED
        payment.provider_reference = provider_reference
        payment.provider_payload = provider_payload or {}
        payment.paid_at = timezone.now()
        payment.save(update_fields=["status", "provider_reference", "provider_payload", "paid_at", "updated_at"])
        if not payment.receipt_number:
            payment.receipt_number = f"RCT-{payment.pk:06d}"
            type(payment).objects.filter(pk=payment.pk, receipt_number__isnull=True).update(receipt_number=payment.receipt_number)
        order = payment.order
        if (
            payment.currency == order.currency
            and payment.amount == order.total_price
            and order.payment_status == Order.PaymentStatus.PENDING
        ):
            order.payment_status = Order.PaymentStatus.PAID
            if order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}:
                order.status = Order.Status.AVAILABLE
            order.save(update_fields=["payment_status", "status", "updated_at"])
        self.refresh_from_db()
        return self

    @classmethod
    @transaction.atomic
    def confirm_external_payment(cls, *, order_id, actor, provider_reference, confirmation_note, currency=None):
        """Reconcile a verified off-platform payment for one untouched draft.

        The order row is locked before checking payment history.  Provider
        checkout creation takes the same lock, which prevents an external
        confirmation from racing a hosted checkout into a double-settlement.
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
        if order.status != Order.Status.DRAFT or order.payment_status != Order.PaymentStatus.PENDING:
            raise ValueError("Only an unpaid draft order can be confirmed as externally paid.")
        if order.assigned_writer_id:
            raise ValueError("An assigned order cannot be confirmed through the external-payment flow.")
        if cls.objects.filter(order=order).exists():
            raise ValueError("A payment record already exists for this order and must not be overridden.")
        if cls.objects.filter(provider_reference=reference).exists():
            raise ValueError("This external payment reference has already been recorded.")

        payment_currency = str(currency or getattr(order, "currency", cls.Currency.GBP)).upper()
        if payment_currency not in cls.Currency.values:
            raise ValueError("Choose GBP, EUR, or USD for the external payment.")
        if payment_currency != order.currency:
            order.reprice_for_currency(payment_currency)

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
                    provider_payload={
                        "source": "external_payment_confirmation",
                        "confirmation_note": note,
                        "confirmed_by_id": actor.pk,
                    },
                )
                payment.mark_succeeded(reference, payment.provider_payload)
        except IntegrityError as exc:
            raise ValueError("This external payment reference has already been recorded.") from exc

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
        self.refresh_from_db()
        return refund

    def mark_refunded(self, amount=None):
        """Backward-compatible programmatic refund helper.

        Provider-facing code should call ``record_refund`` with a verified
        provider reference and the administrator who reconciled the refund.
        """
        self.record_refund(
            amount=amount if amount is not None else self.refundable_amount,
            provider_reference="",
            reason="",
        )
        self.refresh_from_db()
        return self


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
