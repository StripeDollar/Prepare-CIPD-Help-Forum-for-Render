from __future__ import annotations

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.core.files import File
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone

from accounts.models import UserRole
from catalog.models import CourseLevel, CourseUnit
from .validators import validate_uploaded_file


MONEY_ZERO = Decimal("0.00")
PAGE_PRECISION = Decimal("0.1")
MONEY_PRECISION = Decimal("0.01")
_UNSET = object()
CURRENCY_SYMBOLS = {
    "GBP": "\u00a3",
    "EUR": "\u20ac",
    "USD": "$",
}


def currency_symbol(currency):
    """Return the display symbol for a supported checkout currency."""

    return CURRENCY_SYMBOLS.get(str(currency or "").upper(), str(currency or ""))


def format_currency(amount, currency):
    """Format an amount with its recorded currency without performing FX conversion."""

    value = Decimal(amount or MONEY_ZERO).quantize(MONEY_PRECISION)
    return f"{currency_symbol(currency)}{value:.2f}"


PUBLIC_ORDER_UPLOAD_SESSION_KEY = "pending_public_order_upload_batch"


class PublicOrderUploadUnavailable(Exception):
    """Raised when a saved anonymous upload batch cannot be claimed safely."""


def public_order_upload_path(instance, filename):
    suffix = Path(filename).suffix.lower()[:16]
    return f"order-staging/{instance.batch.token}/{uuid4().hex}{suffix}"


class PricingConfiguration(models.Model):
    """The editable new-order rates. Existing orders retain their snapshots."""

    words_per_page = models.PositiveIntegerField(default=275, validators=[MinValueValidator(1)])
    gbp_price_per_page = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("12.00"), validators=[MinValueValidator(Decimal("0.01"))])
    eur_price_per_page = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("14.00"), validators=[MinValueValidator(Decimal("0.01"))])
    usd_price_per_page = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("16.00"), validators=[MinValueValidator(Decimal("0.01"))])
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pricing_configuration_updates",
    )

    class Meta:
        verbose_name = "pricing configuration"

    def __str__(self):
        return f"{self.words_per_page} words/page: \u00a3{self.gbp_price_per_page}, \u20ac{self.eur_price_per_page}, ${self.usd_price_per_page}"

    def price_for(self, currency):
        currency = str(currency or "").upper()
        rates = {
            "GBP": self.gbp_price_per_page,
            "EUR": self.eur_price_per_page,
            "USD": self.usd_price_per_page,
        }
        try:
            return rates[currency]
        except KeyError as exc:
            raise ValueError("Choose GBP, EUR, or USD.") from exc

    def currency_rates(self, page_count):
        """Return display-ready rates and totals for an immutable page count."""

        page_count = Decimal(page_count or "0")
        return {
            currency: {
                "currency": currency,
                "symbol": currency_symbol(currency),
                "rate": str(rate),
                "total": str((page_count * rate).quantize(MONEY_PRECISION, rounding=ROUND_HALF_UP)),
            }
            for currency, rate in (
                ("GBP", self.gbp_price_per_page),
                ("EUR", self.eur_price_per_page),
                ("USD", self.usd_price_per_page),
            )
        }

    @classmethod
    def current(cls):
        config, _ = cls.objects.get_or_create(pk=1)
        return config

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)


class OrderQuerySet(models.QuerySet):
    def for_client(self, user):
        return self.filter(client=user)

    def for_writer(self, user):
        return self.filter(assigned_writer=user)

    def available_to_writers(self):
        # A published writer rate is required only for immediate acceptance.
        # Paid briefs without a rate remain visible so approved writers can
        # submit an allocation bid for administrator review.
        return self.filter(
            status=Order.Status.AVAILABLE,
            assigned_writer__isnull=True,
            payment_status=Order.PaymentStatus.PAID,
        )


class Order(models.Model):
    class Currency(models.TextChoices):
        GBP = "GBP", "British pound (GBP)"
        EUR = "EUR", "Euro (EUR)"
        USD = "USD", "US dollar (USD $)"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PAYMENT_PENDING = "payment_pending", "Payment pending"
        AVAILABLE = "available", "Available orders"
        ASSIGNED = "assigned", "Assigned"
        IN_PROGRESS = "in_progress", "In progress"
        AWAITING_REVIEW = "awaiting_review", "Awaiting admin review"
        REVISION = "revision", "Revision requested"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    class PaymentStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        PARTIALLY_REFUNDED = "partially_refunded", "Partially refunded"
        REFUNDED = "refunded", "Refunded"

    class Priority(models.TextChoices):
        STANDARD = "standard", "Standard"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class ReferencingStyle(models.TextChoices):
        HARVARD = "Harvard", "Harvard"
        APA = "APA", "APA"
        MLA = "MLA", "MLA"
        OTHER = "Other", "Others"

    class DeliveryWorkflow(models.TextChoices):
        ADMIN_REVIEW = "admin_review", "Upload work to Admin"
        DIRECT_CLIENT = "direct_client", "Direct delivery to Client"

    order_number = models.CharField(max_length=16, unique=True, null=True, blank=True, editable=False)
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="client_orders")
    course_level = models.ForeignKey(CourseLevel, on_delete=models.PROTECT, related_name="orders")
    unit = models.ForeignKey(CourseUnit, on_delete=models.PROTECT, related_name="orders", null=True, blank=True)
    manual_unit_code = models.CharField(max_length=32, blank=True)
    manual_unit_name = models.CharField(max_length=255, blank=True)
    assignment_title = models.CharField(max_length=255)
    assignment_description = models.TextField(max_length=10000)
    word_count = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    page_count = models.DecimalField(max_digits=8, decimal_places=1, editable=False, default=Decimal("0.1"))
    words_per_page_snapshot = models.PositiveIntegerField(editable=False, default=275)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GBP, editable=False)
    price_per_page_snapshot = models.DecimalField(max_digits=8, decimal_places=2, editable=False, default=Decimal("12.00"))
    total_price = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=MONEY_ZERO)
    writer_rate_per_page = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(MONEY_ZERO)])
    writer_total = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, editable=False)
    referencing_style = models.CharField(
        max_length=100,
        choices=ReferencingStyle.choices,
        default=ReferencingStyle.HARVARD,
    )
    deadline = models.DateTimeField()
    # The writer works to an earlier time so the administrator can review the
    # work before the client deadline.  During a revision it holds the
    # revision deadline.  See orders/deadlines.py.
    writer_deadline = models.DateTimeField(null=True, blank=True)
    # Whether the writer's first finished work arrived by their deadline;
    # empty until then.  Feeds the writer's on-time rate.
    submitted_on_time = models.BooleanField(null=True, blank=True, editable=False)
    priority = models.CharField(max_length=12, choices=Priority.choices, default=Priority.STANDARD)
    delivery_workflow = models.CharField(max_length=20, choices=DeliveryWorkflow.choices, default=DeliveryWorkflow.ADMIN_REVIEW)
    assigned_writer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="assigned_orders",
        null=True,
        blank=True,
        limit_choices_to={"role": UserRole.WRITER},
    )
    # A client-created brief remains a draft until a verified payment is
    # recorded.  Payment processing is tracked separately on Payment, so an
    # unpaid brief never needs to look available to the work queue.
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.DRAFT)
    payment_status = models.CharField(max_length=24, choices=PaymentStatus.choices, default=PaymentStatus.PENDING)
    admin_notes = models.TextField(blank=True)
    cancellation_reason = models.TextField(blank=True, max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    assigned_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    objects = OrderQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["order_number"]),
            models.Index(fields=["client", "status"]),
            models.Index(fields=["assigned_writer", "status"]),
            models.Index(fields=["deadline"]),
            models.Index(fields=["writer_deadline"]),
        ]

    def __str__(self):
        return self.order_number or f"New order for {self.client.email}"

    @property
    def unit_code(self):
        """Return the catalogue code or the client-entered unit reference."""

        return self.unit.code if self.unit_id else self.manual_unit_code

    @property
    def unit_name(self):
        """Return the catalogue name or the client-entered unit title."""

        return self.unit.name if self.unit_id else self.manual_unit_name

    @property
    def unit_display(self):
        """A stable display value for both catalogue and manual units."""

        if self.unit_code and self.unit_name:
            return f"{self.unit_code} - {self.unit_name}"
        return self.unit_name or self.unit_code or "Not set"

    @property
    def display_total(self):
        return format_currency(self.total_price, self.currency)

    @property
    def display_rate(self):
        return f"{format_currency(self.price_per_page_snapshot, self.currency)} per page"

    @property
    def receipt_number(self):
        if not self.pk:
            return ""
        for payment in self.payments.all():
            if payment.status == "succeeded":
                return payment.receipt_number
        return ""

    @property
    def writer_delivery_workflow(self):
        """The actual delivery policy for this order, not a global preference."""

        return self.get_delivery_workflow_display()

    @staticmethod
    def calculate_pricing(word_count, words_per_page, price_per_page):
        if word_count <= 0:
            raise ValueError("word_count must be positive")
        if words_per_page <= 0 or price_per_page <= 0:
            raise ValueError("Pricing configuration must be positive")
        pages = (Decimal(word_count) / Decimal(words_per_page)).quantize(PAGE_PRECISION, rounding=ROUND_HALF_UP)
        pages = max(pages, PAGE_PRECISION)
        total = (pages * Decimal(price_per_page)).quantize(MONEY_PRECISION, rounding=ROUND_HALF_UP)
        return pages, total

    def apply_pricing(self, configuration=None, currency=None):
        configuration = configuration or PricingConfiguration.current()
        currency = str(currency or self.currency or self.Currency.GBP).upper()
        if currency not in self.Currency.values:
            raise ValueError("Choose GBP, EUR, or USD.")
        self.currency = currency
        self.words_per_page_snapshot = configuration.words_per_page
        self.price_per_page_snapshot = configuration.price_for(currency)
        self.page_count, self.total_price = self.calculate_pricing(
            self.word_count,
            configuration.words_per_page,
            self.price_per_page_snapshot,
        )
        if self.writer_rate_per_page is not None:
            self.writer_total = (self.page_count * self.writer_rate_per_page).quantize(MONEY_PRECISION, rounding=ROUND_HALF_UP)

    def reprice_for_currency(self, currency, configuration=None):
        """Set the checkout currency and retain its rate on an unpaid order."""

        if self.payment_status != self.PaymentStatus.PENDING or self.status not in {self.Status.DRAFT, self.Status.PAYMENT_PENDING}:
            raise ValueError("Only an unpaid order can be repriced for checkout.")
        self.apply_pricing(configuration=configuration, currency=currency)
        self.save(
            update_fields=[
                "currency",
                "words_per_page_snapshot",
                "price_per_page_snapshot",
                "page_count",
                "total_price",
                "writer_total",
                "updated_at",
            ]
        )

    def clean(self):
        errors = {}
        if self.client_id and self.client.role != UserRole.CLIENT:
            errors["client"] = "Only a client account can own an order."
        if self.unit_id and self.course_level_id and self.unit.course_level_id != self.course_level_id:
            errors["unit"] = "The selected unit does not belong to the selected course level."
        if not self.unit_id and not (self.manual_unit_name or "").strip():
            errors["unit"] = "Select a catalogue unit or enter the unit manually."
        if self.unit_id and ((self.manual_unit_code or "").strip() or (self.manual_unit_name or "").strip()):
            errors["unit"] = "Use either a catalogue unit or a manual unit, not both."
        if self.assigned_writer_id:
            writer = self.assigned_writer
            if writer.role != UserRole.WRITER or not writer.is_active or not writer.is_email_verified or not writer.is_writer_approved:
                errors["assigned_writer"] = "The selected writer is not eligible for assignments."
        if self.status == self.Status.COMPLETED and not self.completed_at:
            self.completed_at = timezone.now()
        if errors:
            from django.core.exceptions import ValidationError

            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        # Capture the quote at creation and recalculate only while a client can edit it.
        should_reprice = self._state.adding
        if self.pk and not should_reprice:
            previous = type(self).objects.filter(pk=self.pk).values("word_count", "status", "payment_status", "currency").first()
            should_reprice = bool(
                previous
                and (previous["word_count"] != self.word_count or previous["currency"] != self.currency)
                and previous["status"] in {self.Status.DRAFT, self.Status.PAYMENT_PENDING}
                and previous["payment_status"] == self.PaymentStatus.PENDING
            )
        if should_reprice:
            self.apply_pricing()
        elif self.writer_rate_per_page is not None:
            self.writer_total = (self.page_count * self.writer_rate_per_page).quantize(MONEY_PRECISION, rounding=ROUND_HALF_UP)
        is_new = self._state.adding
        super().save(*args, **kwargs)
        if is_new and not self.order_number:
            self.order_number = f"#{self.pk:06d}"
            type(self).objects.filter(pk=self.pk, order_number__isnull=True).update(order_number=self.order_number)

    @transaction.atomic
    def assign_to(self, writer, actor=None, *, writer_rate_per_page=_UNSET, admin_notes=_UNSET, writer_deadline=_UNSET):
        """Assign an eligible writer while preserving the locked prior state.

        The assignment form is rendered from an ordinary model instance, which
        can become stale before an administrator submits it.  All mutable
        assignment fields therefore move through this locked transition rather
        than being saved from the form instance after the assignment itself.
        """

        locked = type(self).objects.select_for_update().get(pk=self.pk)
        try:
            writer.refresh_from_db()
        except writer.__class__.DoesNotExist as exc:
            raise ValueError("Writer is no longer eligible for an assignment.") from exc
        if writer.role != UserRole.WRITER or not writer.is_writer_approved or not writer.is_email_verified or not writer.is_active:
            raise ValueError("Writer is not eligible for an assignment.")
        if locked.payment_status != self.PaymentStatus.PAID:
            raise ValueError("Only paid orders can be assigned to a writer.")
        if locked.status in {self.Status.CANCELLED, self.Status.COMPLETED}:
            raise ValueError("Completed or cancelled orders cannot be assigned.")

        previous_writer_id = locked.assigned_writer_id
        assignment_changed = previous_writer_id != writer.pk
        update_fields = []
        if assignment_changed:
            locked.assigned_writer = writer
            locked.assigned_at = timezone.now()
            # A new assignment must be explicitly accepted before work starts.
            locked.status = self.Status.ASSIGNED
            update_fields.extend(["assigned_writer", "assigned_at", "status"])
            if writer_deadline is _UNSET or writer_deadline is None:
                from .deadlines import suggest_writer_deadline

                locked.writer_deadline = suggest_writer_deadline(locked.deadline, locked.assigned_at)
                update_fields.append("writer_deadline")
            # A new writer starts with a clean timing record.
            locked.submitted_on_time = None
            update_fields.append("submitted_on_time")

        if writer_deadline is not _UNSET and writer_deadline is not None:
            if writer_deadline > locked.deadline and locked.status != self.Status.REVISION:
                raise ValueError("The writer deadline cannot be later than the client deadline.")
            locked.writer_deadline = writer_deadline
            update_fields.append("writer_deadline")

        if writer_rate_per_page is not _UNSET:
            if writer_rate_per_page is None or writer_rate_per_page <= MONEY_ZERO:
                raise ValueError("Set a positive writer rate before assigning an order.")
            locked.writer_rate_per_page = writer_rate_per_page
            update_fields.extend(["writer_rate_per_page", "writer_total"])
        if admin_notes is not _UNSET:
            locked.admin_notes = admin_notes or ""
            update_fields.append("admin_notes")

        if update_fields:
            if locked.writer_rate_per_page is not None and "writer_total" not in update_fields:
                update_fields.append("writer_total")
            locked.save(update_fields=[*dict.fromkeys(update_fields), "updated_at"])
        if assignment_changed:
            OrderBid.resolve_for_assignment(order=locked, writer=writer)
            DeadlineExtensionRequest.cancel_open(locked, "The order was assigned to another writer.")
        self.refresh_from_db()
        return previous_writer_id

    def record_work_submission(self, submission):
        """Snapshot the writer deadline on finished work and settle timing.

        Call inside the submission transaction with a locked order.
        """

        due = self.writer_deadline or self.deadline
        submission.writer_due_at = due
        submission.save(update_fields=["writer_due_at"])
        if self.submitted_on_time is None and submission.kind == OrderSubmission.SubmissionKind.COMPLETED:
            self.submitted_on_time = submission.submitted_at <= due
            type(self).objects.filter(pk=self.pk).update(submitted_on_time=self.submitted_on_time)
        DeadlineExtensionRequest.cancel_open(self, "The writer submitted the work.")

    @transaction.atomic
    def take_by(self, writer):
        locked = type(self).objects.select_for_update().get(pk=self.pk)
        if (
            locked.status != self.Status.AVAILABLE
            or locked.payment_status != self.PaymentStatus.PAID
            or locked.assigned_writer_id
        ):
            raise ValueError("This order is no longer available.")
        if locked.writer_rate_per_page is None or locked.writer_rate_per_page <= 0:
            raise ValueError("This order does not yet have a writer rate. Contact an administrator before accepting it.")
        locked.assign_to(writer)
        # The writer chooses the delivery route in Profile settings before
        # accepting work.  Snapshot it on the order so later preference edits
        # cannot alter an in-flight deliverable.
        if writer.profile.submission_workflow in self.DeliveryWorkflow.values:
            locked.delivery_workflow = writer.profile.submission_workflow
        # A writer has actively accepted a marketplace order, so it starts as
        # work in progress rather than waiting for a separate admin action.
        locked.status = self.Status.IN_PROGRESS
        locked.save(update_fields=["status", "delivery_workflow", "updated_at"])
        self.refresh_from_db()
        return self


class OrderBid(models.Model):
    """A writer's request for an administrator to allocate an open order."""

    class Status(models.TextChoices):
        PENDING = "pending", "Awaiting review"
        SELECTED = "selected", "Approved"
        NOT_SELECTED = "not_selected", "Not approved"
        WITHDRAWN = "withdrawn", "Withdrawn"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="bids")
    writer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="order_bids",
        limit_choices_to={"role": UserRole.WRITER},
    )
    message = models.TextField(blank=True, max_length=1000)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # Optional reason an administrator gives when declining; shown to the writer.
    review_note = models.CharField(max_length=500, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["order", "writer"], name="orders_one_bid_per_writer_order"),
        ]
        indexes = [
            models.Index(fields=["order", "status"]),
            models.Index(fields=["writer", "status"]),
        ]

    def __str__(self):
        return f"{self.writer} bid for {self.order}"

    @staticmethod
    def _writer_is_eligible(writer):
        return bool(writer and writer.can_work_on_orders)

    @classmethod
    @transaction.atomic
    def submit(cls, *, order_id, writer, message=""):
        """Create or renew a bid only while a paid order remains open."""

        if not cls._writer_is_eligible(writer):
            raise ValueError("Writer approval and email verification are required before submitting a bid.")

        order = Order.objects.select_for_update().get(pk=order_id)
        if (
            order.status != Order.Status.AVAILABLE
            or order.payment_status != Order.PaymentStatus.PAID
            or order.assigned_writer_id
        ):
            raise ValueError("This order is no longer available for bid requests.")

        bid = cls.objects.select_for_update().filter(order=order, writer=writer).first()
        if bid and bid.status == cls.Status.PENDING:
            return bid, False

        if bid:
            bid.message = (message or "").strip()
            bid.status = cls.Status.PENDING
            bid.submitted_at = timezone.now()
            bid.reviewed_at = None
            bid.review_note = ""
            bid.save(update_fields=["message", "status", "submitted_at", "reviewed_at", "review_note"])
            return bid, True

        return cls.objects.create(order=order, writer=writer, message=(message or "").strip()), True

    @classmethod
    @transaction.atomic
    def decline(cls, *, bid_id, reason=""):
        """An administrator turns down one pending bid; the order stays open to others."""

        bid = cls.objects.select_for_update().select_related("order").get(pk=bid_id)
        if bid.status != cls.Status.PENDING:
            raise ValueError("Only a bid awaiting review can be declined.")
        bid.status = cls.Status.NOT_SELECTED
        bid.reviewed_at = timezone.now()
        bid.review_note = (reason or "").strip()[:500]
        bid.save(update_fields=["status", "reviewed_at", "review_note"])
        cls._settle_queue_alert(bid)
        return bid

    @classmethod
    @transaction.atomic
    def withdraw(cls, *, bid_id, writer):
        """The writer takes back a bid that the administrator has not reviewed yet."""

        bid = cls.objects.select_for_update().select_related("order").get(pk=bid_id, writer=writer)
        if bid.status != cls.Status.PENDING:
            raise ValueError("Only a bid awaiting review can be withdrawn.")
        bid.status = cls.Status.WITHDRAWN
        bid.reviewed_at = timezone.now()
        bid.save(update_fields=["status", "reviewed_at"])
        cls._settle_queue_alert(bid)
        return bid

    INELIGIBLE_NOTE = "Closed automatically because this writer account can no longer take orders."

    @classmethod
    @transaction.atomic
    def close_for_ineligible_writer(cls, writer):
        """Close a writer's open bids once they may no longer take orders.

        Covers removed approval, an unverified replacement email and a
        suspended account. Without this, the bids stayed "awaiting review"
        and approving one failed with an eligibility error.
        """

        if writer.can_work_on_orders:
            return 0
        bids = list(cls.objects.select_for_update().select_related("order").filter(writer=writer, status=cls.Status.PENDING))
        now = timezone.now()
        for bid in bids:
            bid.status = cls.Status.NOT_SELECTED
            bid.reviewed_at = now
            bid.review_note = cls.INELIGIBLE_NOTE
            bid.save(update_fields=["status", "reviewed_at", "review_note"])
            cls._settle_queue_alert(bid)
        return len(bids)

    @staticmethod
    def _settle_queue_alert(bid):
        from communications.models import AppNotification

        AppNotification.objects.filter(
            order=bid.order,
            kind=AppNotification.Kind.WRITER_BID,
            event_key=f"bid-{bid.pk}",
            read_at__isnull=True,
        ).update(read_at=timezone.now())

    @classmethod
    def resolve_for_assignment(cls, *, order, writer):
        """Close pending bids when an order is allocated, with or without a bid."""

        now = timezone.now()
        bids = cls.objects.select_for_update().filter(order=order)
        # A reassignment must demote a previously selected writer as well as
        # pending competitors.  Preserve withdrawn history, and select the
        # newly assigned writer's bid only when one exists.
        bids.filter(status__in=[cls.Status.PENDING, cls.Status.SELECTED]).exclude(writer=writer).update(
            status=cls.Status.NOT_SELECTED,
            reviewed_at=now,
        )
        bids.filter(writer=writer).exclude(status=cls.Status.WITHDRAWN).update(
            status=cls.Status.SELECTED,
            reviewed_at=now,
        )
        # Assignment settles every queue alert for this order, including an
        # alert for a writer the administrator did not select.
        from communications.models import AppNotification

        AppNotification.objects.filter(
            order=order,
            kind=AppNotification.Kind.WRITER_BID,
            read_at__isnull=True,
        ).update(read_at=now)

    @classmethod
    def resolve_for_cancellation(cls, *, order):
        """Close pending bids and their unread assignment-queue alerts."""

        now = timezone.now()
        cls.objects.select_for_update().filter(order=order, status=cls.Status.PENDING).update(
            status=cls.Status.NOT_SELECTED,
            reviewed_at=now,
        )
        from communications.models import AppNotification

        AppNotification.objects.filter(
            order=order,
            kind=AppNotification.Kind.WRITER_BID,
            read_at__isnull=True,
        ).update(read_at=now)


class OrderAttachment(models.Model):
    class AttachmentKind(models.TextChoices):
        CLIENT_BRIEF = "client_brief", "Client brief"
        SUPPORTING_FILE = "supporting_file", "Supporting file"
        DRAFT = "draft", "Assignment draft"
        COMPLETED_WORK = "completed_work", "Completed work"
        REVISION = "revision", "Revision"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="attachments")
    # Client brief files are not submissions. Writer deliverables link to the
    # one submission event that sent their complete file batch.
    submission = models.ForeignKey(
        "OrderSubmission",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attachments",
    )
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="order_uploads")
    kind = models.CharField(max_length=20, choices=AttachmentKind.choices)
    file = models.FileField(upload_to="orders/%Y/%m/", validators=[validate_uploaded_file])
    original_filename = models.CharField(max_length=255, editable=False)
    file_size = models.PositiveBigIntegerField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.file:
            if not self.original_filename:
                self.original_filename = Path(self.file.name).name
            if not self.file_size:
                self.file_size = self.file.size
        super().save(*args, **kwargs)


class PublicOrderUploadBatch(models.Model):
    """Anonymous file batch held until the browser completes learner access."""

    token = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["created_at"]

    @classmethod
    def create_with_uploads(cls, uploads):
        batch = cls(
            expires_at=timezone.now() + timedelta(hours=settings.PUBLIC_ORDER_UPLOAD_TTL_HOURS),
        )
        try:
            batch.save()
            for upload in uploads:
                PublicOrderUpload.objects.create(batch=batch, file=upload)
        except Exception:
            if batch.pk:
                batch.delete_with_files()
            raise
        return batch

    @classmethod
    def attach_to_order(cls, *, token, order, uploaded_by):
        """Copy one active staged batch into an order under an authenticated owner."""

        batch = cls.objects.select_for_update().filter(
            token=token,
            expires_at__gt=timezone.now(),
        ).first()
        if batch is None:
            raise PublicOrderUploadUnavailable(
                "Your saved supporting files are no longer available. Return to Place order now to add them again."
            )

        uploads = list(PublicOrderUpload.objects.select_for_update().filter(batch=batch).order_by("pk"))
        copied_attachments = []
        source_files = []
        try:
            for upload in uploads:
                attachment = OrderAttachment(
                    order=order,
                    uploaded_by=uploaded_by,
                    kind=OrderAttachment.AttachmentKind.CLIENT_BRIEF,
                    original_filename=upload.original_filename,
                    file_size=upload.file_size,
                )
                upload.file.open("rb")
                try:
                    attachment.file.save(upload.original_filename, File(upload.file), save=False)
                finally:
                    upload.file.close()
                attachment.save()
                copied_attachments.append(attachment)
                source_files.append((upload.file.storage, upload.file.name))
        except Exception:
            for attachment in copied_attachments:
                attachment.file.delete(save=False)
            raise

        batch.delete()
        for storage, file_name in source_files:
            transaction.on_commit(
                lambda storage=storage, file_name=file_name: storage.delete(file_name)
            )
        return len(copied_attachments)

    def delete_with_files(self):
        """Delete a discarded or expired staged batch and its stored source files."""

        uploads = list(self.uploads.all())
        self.delete()
        for upload in uploads:
            upload.file.delete(save=False)


class PublicOrderUpload(models.Model):
    batch = models.ForeignKey(
        PublicOrderUploadBatch,
        on_delete=models.CASCADE,
        related_name="uploads",
    )
    file = models.FileField(upload_to=public_order_upload_path, validators=[validate_uploaded_file])
    original_filename = models.CharField(max_length=255, editable=False)
    file_size = models.PositiveBigIntegerField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def save(self, *args, **kwargs):
        if self.file:
            if not self.original_filename:
                self.original_filename = Path(self.file.name).name
            if not self.file_size:
                self.file_size = self.file.size
        super().save(*args, **kwargs)


class OrderSubmission(models.Model):
    class SubmissionKind(models.TextChoices):
        DRAFT = "draft", "Assignment draft"
        COMPLETED = "completed", "Completed work"
        REVISED = "revised", "Revised work"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="submissions")
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="order_submissions")
    kind = models.CharField(max_length=16, choices=SubmissionKind.choices)
    note = models.TextField(blank=True, max_length=3000)
    submitted_at = models.DateTimeField(auto_now_add=True)
    # The writer deadline in force when this work arrived, kept so later
    # revisions or extensions do not rewrite whether it was on time.
    writer_due_at = models.DateTimeField(null=True, blank=True)
    # Delivery is a distinct event from the overall order state.  An order can
    # enter a later revision while the client must retain access to work that
    # was already delivered.
    delivered_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_submissions",
    )

    class Meta:
        ordering = ["-submitted_at"]


class RevisionRequest(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        DECLINED = "declined", "Declined"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="revision_requests")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="revision_requests")
    details = models.TextField(max_length=5000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    # When the revised work is due (client and writer share it).
    due_at = models.DateTimeField(null=True, blank=True)
    resolution_note = models.TextField(blank=True, max_length=3000)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_revision_requests",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        if self.status == self.Status.RESOLVED and not self.resolved_at:
            self.resolved_at = timezone.now()
        super().save(*args, **kwargs)


class DeadlineExtensionRequest(models.Model):
    """A writer asking for more time.

    The administrator decides first.  If the new time would pass what the
    client is waiting for, the client must agree too.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Awaiting admin"
        AWAITING_CLIENT = "awaiting_client", "Awaiting client"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        CANCELLED = "cancelled", "Cancelled"

    OPEN_STATUSES = (Status.PENDING, Status.AWAITING_CLIENT)

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="extension_requests")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="extension_requests")
    previous_writer_deadline = models.DateTimeField()
    requested_deadline = models.DateTimeField()
    # Set when the change also moves what the client is waiting for.
    previous_client_deadline = models.DateTimeField(null=True, blank=True)
    proposed_client_deadline = models.DateTimeField(null=True, blank=True)
    reason = models.TextField(max_length=1000)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    decision_note = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="decided_extension_requests",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return f"More time for {self.order} ({self.get_status_display()})"

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def needs_client(self):
        return self.proposed_client_deadline is not None

    @classmethod
    def open_for(cls, order):
        return cls.objects.filter(order=order, status__in=cls.OPEN_STATUSES).order_by("-created_at").first()

    @classmethod
    def cancel_open(cls, order, note):
        cls.objects.filter(order=order, status__in=cls.OPEN_STATUSES).update(
            status=cls.Status.CANCELLED, decision_note=note[:500], decided_at=timezone.now()
        )

    @classmethod
    @transaction.atomic
    def submit(cls, *, order, writer, requested_deadline, reason):
        from .deadlines import client_facing_due, writer_due

        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.assigned_writer_id != writer.pk:
            raise ValueError("Only the assigned writer can ask for more time.")
        if locked.status not in {Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.REVISION}:
            raise ValueError("More time can only be requested while you are working on the order.")
        if cls.objects.filter(order=locked, status__in=cls.OPEN_STATUSES).exists():
            raise ValueError("You already have a request for more time on this order.")
        current = writer_due(locked)
        if requested_deadline <= max(current, timezone.now()):
            raise ValueError("Choose a time later than your current deadline.")
        client_due = client_facing_due(locked)
        previous_client = proposed_client = None
        if requested_deadline > client_due:
            # Keep the review gap the order had, so the administrator still
            # has time to check the work before the client receives it.
            gap = max(client_due - current, timedelta(0))
            previous_client = client_due
            proposed_client = requested_deadline + gap
        return cls.objects.create(
            order=locked,
            requested_by=writer,
            previous_writer_deadline=current,
            requested_deadline=requested_deadline,
            previous_client_deadline=previous_client,
            proposed_client_deadline=proposed_client,
            reason=reason,
        )

    def _apply(self, order):
        from .deadlines import active_revision

        order.writer_deadline = self.requested_deadline
        fields = ["writer_deadline", "updated_at"]
        if self.proposed_client_deadline:
            if order.status == Order.Status.REVISION:
                revision = active_revision(order)
                if revision:
                    revision.due_at = self.proposed_client_deadline
                    revision.save(update_fields=["due_at"])
            else:
                order.deadline = self.proposed_client_deadline
                fields.append("deadline")
        order.save(update_fields=fields)

    @transaction.atomic
    def admin_decide(self, *, admin, approve, note="", proposed_client_deadline=None):
        locked = type(self).objects.select_for_update().get(pk=self.pk)
        if locked.status != self.Status.PENDING:
            raise ValueError("This request has already been decided.")
        order = Order.objects.select_for_update().get(pk=locked.order_id)
        locked.decided_by = admin
        locked.decision_note = (note or "")[:500]
        if not approve:
            locked.status = self.Status.DECLINED
            locked.decided_at = timezone.now()
        elif locked.needs_client:
            if proposed_client_deadline is not None:
                if proposed_client_deadline < locked.requested_deadline:
                    raise ValueError("The new client deadline cannot be earlier than the writer's new deadline.")
                locked.proposed_client_deadline = proposed_client_deadline
            locked.status = self.Status.AWAITING_CLIENT
        else:
            locked.status = self.Status.APPROVED
            locked.decided_at = timezone.now()
            locked._apply(order)
        locked.save()
        self.refresh_from_db()
        return self

    @transaction.atomic
    def client_decide(self, *, client, approve, note=""):
        locked = type(self).objects.select_for_update().get(pk=self.pk)
        order = Order.objects.select_for_update().get(pk=locked.order_id)
        if order.client_id != client.pk:
            raise ValueError("Only the client can answer this request.")
        if locked.status != self.Status.AWAITING_CLIENT:
            raise ValueError("This request is no longer waiting for you.")
        locked.decided_at = timezone.now()
        if note:
            locked.decision_note = note[:500]
        if approve:
            locked.status = self.Status.APPROVED
            locked._apply(order)
        else:
            locked.status = self.Status.DECLINED
        locked.save()
        self.refresh_from_db()
        return self
