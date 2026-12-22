from __future__ import annotations

from django import forms
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User, UserRole
from catalog.course_picker import CourseUnitSelectionMixin
from catalog.models import CourseProvider

from .models import Order, OrderAttachment, OrderBid, PricingConfiguration, RevisionRequest
from .validators import validate_uploaded_file


DATETIME_LOCAL_FORMAT = "%Y-%m-%dT%H:%M"


def datetime_local_widget(**attrs):
    return forms.DateTimeInput(attrs={"type": "datetime-local", **attrs}, format=DATETIME_LOCAL_FORMAT)


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def clean(self, data, initial=None):
        if not data:
            if self.required:
                raise ValidationError(self.error_messages["required"], code="required")
            return []
        files = data if isinstance(data, (list, tuple)) else [data]
        cleaned_files = []
        errors = []
        for upload in files:
            try:
                cleaned_files.append(super(MultipleFileField, self).clean(upload, initial))
            except ValidationError as exc:
                errors.extend(f"{upload.name}: {message}" for message in exc.messages)
        if errors:
            raise ValidationError(errors)
        return cleaned_files


class CourseUnitSelectionForm(CourseUnitSelectionMixin, forms.ModelForm):
    """Shared server-side rules for catalogue and manually entered units."""

    manual_unit_code = forms.CharField(
        max_length=32,
        required=False,
        label="Manual unit code",
        help_text="Optional when your course materials do not provide a unit code.",
    )
    manual_unit_name = forms.CharField(
        max_length=255,
        required=False,
        label="Manual unit name",
        help_text="Enter the unit title exactly as shown in your course materials.",
    )

    class Meta:
        model = Order
        fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._initialize_course_unit_picker()


class OrderForm(CourseUnitSelectionForm):
    terms_accepted = forms.BooleanField(required=True)
    attachments = MultipleFileField(required=False, widget=MultipleFileInput(attrs={"multiple": True}))
    class Meta:
        model = Order
        fields = [
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "assignment_title",
            "assignment_description",
            "word_count",
            "referencing_style",
            "deadline",
            "priority",
        ]
        widgets = {"deadline": forms.DateTimeInput(attrs={"type": "datetime-local", "data-min-hours": "12"})}

    def __init__(self, *args, client, **kwargs):
        self.client = client
        self.pricing = PricingConfiguration.current()
        super().__init__(*args, **kwargs)
        self.fields["deadline"].help_text = "Choose a time at least 12 hours from now, so a writer has time to do the work well."

    def clean_deadline(self):
        from .deadlines import CLIENT_MINIMUM_NOTICE

        deadline = self.cleaned_data["deadline"]
        if deadline <= timezone.now():
            raise ValidationError("Choose a future deadline.")
        # An unchanged deadline on an existing order is kept as it is.
        if not self.instance.pk or "deadline" in self.changed_data:
            if deadline < timezone.now() + CLIENT_MINIMUM_NOTICE:
                raise ValidationError("Choose a deadline at least 12 hours from now.")
        return deadline

    def clean(self):
        cleaned = super().clean()
        cleaned = self._clean_course_unit_selection(cleaned)
        word_count = cleaned.get("word_count")
        if word_count:
            self.page_count, self.total_price = Order.calculate_pricing(
                word_count,
                self.pricing.words_per_page,
                self.pricing.price_for(self.instance.currency),
            )
        for upload in self.files.getlist("attachments"):
            validate_uploaded_file(upload)
        return cleaned

    def save(self, commit=True):
        order = super().save(commit=False)
        order.client = self.client
        # The writer's workflow preference is captured only when a writer
        # accepts work. Clients always create an order for admin review.
        if order._state.adding:
            order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
            # Client briefs are intentionally held as drafts until either a
            # verified provider payment or an administrator's documented
            # external-payment confirmation settles them.
            order.status = Order.Status.DRAFT
            order.payment_status = Order.PaymentStatus.PENDING
        order.apply_pricing(self.pricing)
        if commit:
            with transaction.atomic():
                order.save()
                for upload in self.files.getlist("attachments"):
                    OrderAttachment.objects.create(
                        order=order,
                        uploaded_by=self.client,
                        kind=OrderAttachment.AttachmentKind.CLIENT_BRIEF,
                        file=upload,
                    )
                self.save_m2m()
        return order


class ExternalPaymentConfirmationForm(forms.Form):
    """Administrator reconciliation details for an externally paid draft."""

    currency = forms.ChoiceField(
        required=False,
        choices=Order.Currency.choices,
        label="Payment currency",
        help_text="Use the currency that was actually received outside this application.",
    )
    external_payment_reference = forms.CharField(
        max_length=255,
        label="External payment reference",
        help_text="Enter the bank, payment-processor, or transfer reference received outside this application.",
    )
    confirmation_note = forms.CharField(
        max_length=1000,
        label="Confirmation note",
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Record how the payment was verified and any useful reconciliation details.",
    )
    confirmation = forms.BooleanField(
        required=True,
        label="I confirm this order was paid outside this application and has been reconciled.",
    )

    def __init__(self, *args, order=None, **kwargs):
        self.order = order
        super().__init__(*args, **kwargs)
        if order is not None:
            self.fields["currency"].initial = order.currency

    def clean_currency(self):
        return self.cleaned_data.get("currency") or getattr(self.order, "currency", Order.Currency.GBP)

    def clean_external_payment_reference(self):
        return self.cleaned_data["external_payment_reference"].strip()

    def clean_confirmation_note(self):
        return self.cleaned_data["confirmation_note"].strip()


class ClientOrderEditForm(OrderForm):
    """Allow a client to revise an unpaid brief without reaccepting terms.

    The view using this form is responsible for limiting edits to an unpaid,
    unassigned order.  Keeping the creation form's pricing and attachment
    handling here prevents the two client flows from drifting apart.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("terms_accepted", None)


class AdminOrderForm(CourseUnitSelectionForm):
    """Create a client-owned order from the administrator workspace."""

    make_available = forms.BooleanField(
        required=False,
        label="Make available for writer assignment",
        help_text="Confirms an offline/manual payment and adds the order to the paid writer queue.",
    )
    currency = forms.ChoiceField(
        required=False,
        choices=Order.Currency.choices,
        initial=Order.Currency.GBP,
        label="Order currency",
        help_text="Use the currency confirmed for a manual payment. Client checkout can choose its currency later.",
    )

    class Meta:
        model = Order
        fields = [
            "client",
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "assignment_title",
            "assignment_description",
            "word_count",
            "referencing_style",
            "deadline",
            "priority",
            "writer_rate_per_page",
            "delivery_workflow",
            "admin_notes",
        ]
        widgets = {"deadline": forms.DateTimeInput(attrs={"type": "datetime-local"})}

    def __init__(self, *args, **kwargs):
        self.pricing = PricingConfiguration.current()
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = User.objects.filter(
            role=UserRole.CLIENT,
            is_active=True,
            is_email_verified=True,
        ).order_by("first_name", "last_name", "email")

    def clean_deadline(self):
        deadline = self.cleaned_data["deadline"]
        if deadline <= timezone.now():
            raise ValidationError("Choose a future deadline.")
        return deadline

    def clean(self):
        cleaned = super().clean()
        cleaned = self._clean_course_unit_selection(cleaned)
        currency = cleaned.get("currency") or Order.Currency.GBP
        cleaned["currency"] = currency
        word_count = cleaned.get("word_count")
        if word_count:
            self.page_count, self.total_price = Order.calculate_pricing(
                word_count,
                self.pricing.words_per_page,
                self.pricing.price_for(currency),
            )
        if self.cleaned_data.get("make_available"):
            rate = cleaned.get("writer_rate_per_page")
            if rate is None or rate <= 0:
                self.add_error("writer_rate_per_page", "Set a positive writer rate before making this order available.")
        return cleaned

    def save(self, commit=True):
        order = super().save(commit=False)
        order.apply_pricing(self.pricing, currency=self.cleaned_data["currency"])
        # The order starts unpaid either way. When the administrator confirms
        # an offline payment, the view records it and the payment itself moves
        # the order to Paid and Available, exactly as every other payment does.
        # Saving it as paid first made that payment look like a duplicate.
        self.confirm_manual_payment = bool(self.cleaned_data.get("make_available"))
        order.payment_status = Order.PaymentStatus.PENDING
        order.status = Order.Status.PAYMENT_PENDING
        if commit:
            order.save()
        return order


class AdminOrderEditForm(CourseUnitSelectionForm):
    """Operational edits that do not transfer ownership or bypass payment state."""

    class Meta:
        model = Order
        fields = [
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "assignment_title",
            "assignment_description",
            "word_count",
            "referencing_style",
            "deadline",
            "priority",
            "writer_rate_per_page",
            "delivery_workflow",
            "writer_deadline",
            "admin_notes",
        ]
        labels = {"deadline": "Client deadline", "writer_deadline": "Writer deadline"}
        widgets = {"deadline": datetime_local_widget(), "writer_deadline": datetime_local_widget()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["writer_deadline"].help_text = (
            "When the writer must submit. Leave empty until a writer is assigned. "
            "The client and writer are told when you change their deadline."
        )

    def clean_deadline(self):
        deadline = self.cleaned_data["deadline"]
        # An unchanged deadline may already have passed on a late order.
        if "deadline" in self.changed_data and deadline <= timezone.now():
            raise ValidationError("Choose a future deadline.")
        return deadline

    def clean_writer_deadline(self):
        writer_deadline = self.cleaned_data.get("writer_deadline")
        if writer_deadline and "writer_deadline" in self.changed_data and writer_deadline <= timezone.now():
            raise ValidationError("Choose a future writer deadline.")
        return writer_deadline

    def clean(self):
        cleaned = super().clean()
        cleaned = self._clean_course_unit_selection(cleaned)
        if (
            self.instance.payment_status == Order.PaymentStatus.PAID
            and cleaned.get("word_count")
            and cleaned["word_count"] != self.instance.word_count
        ):
            self.add_error("word_count", "The scope cannot change after payment. Create a new order or record an approved change separately.")
        if self.instance.status in {Order.Status.AVAILABLE, Order.Status.ASSIGNED, Order.Status.IN_PROGRESS}:
            rate = cleaned.get("writer_rate_per_page")
            if rate is None or rate <= 0:
                self.add_error("writer_rate_per_page", "Active writer work requires a positive per-page writer rate.")
        writer_deadline = cleaned.get("writer_deadline")
        deadline = cleaned.get("deadline")
        if (
            writer_deadline
            and deadline
            and writer_deadline > deadline
            and self.instance.status != Order.Status.REVISION
        ):
            self.add_error("writer_deadline", "The writer deadline cannot be later than the client deadline.")
        return cleaned


class OwnFieldErrorsMixin:
    """Keep model checks on fields this form does not edit from crashing it.

    Order.clean() also checks fields such as the course unit. A form that edits
    only a few fields cannot show those errors, and Django would raise
    ValueError instead of showing a message. Errors on fields outside the form
    are left out; the model's own save logic still guards those fields.
    """

    def _update_errors(self, errors):
        if hasattr(errors, "error_dict"):
            kept = {
                field: messages
                for field, messages in errors.error_dict.items()
                if field in self.fields or field == NON_FIELD_ERRORS
            }
            if not kept:
                return
            errors = ValidationError(kept)
        super()._update_errors(errors)


class OrderAssignmentForm(OwnFieldErrorsMixin, forms.ModelForm):
    class Meta:
        model = Order
        fields = ["assigned_writer", "writer_rate_per_page", "writer_deadline", "admin_notes"]
        labels = {"writer_deadline": "Writer deadline"}
        widgets = {"writer_deadline": datetime_local_widget()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.previous_writer_id = None
        from .deadlines import suggest_writer_deadline

        field = self.fields["writer_deadline"]
        field.required = False
        field.help_text = (
            "The writer works to this time so you can check the work before the client deadline. "
            "Suggested: 20% of the time left, at least 3 hours and at most 24 hours before the client deadline. "
            "Leave empty to use the suggestion."
        )
        if self.instance.pk and not self.is_bound and self.instance.deadline:
            current = self.instance.writer_deadline
            if not current or current <= timezone.now():
                current = suggest_writer_deadline(self.instance.deadline)
            self.initial["writer_deadline"] = timezone.localtime(current)
        self.fields["assigned_writer"].queryset = User.objects.filter(
            role=UserRole.WRITER,
            is_active=True,
            is_email_verified=True,
            is_writer_approved=True,
        ).order_by("first_name", "last_name")
        self.fields["writer_rate_per_page"].required = True

    def clean(self):
        cleaned = super().clean()
        if self.instance.payment_status != Order.PaymentStatus.PAID:
            raise ValidationError("Only paid orders can be assigned to a writer.")
        if self.instance.status in {Order.Status.CANCELLED, Order.Status.COMPLETED}:
            raise ValidationError("Completed or cancelled orders cannot be assigned.")
        rate = cleaned.get("writer_rate_per_page")
        if rate is None or rate <= 0:
            self.add_error("writer_rate_per_page", "Set a positive writer rate before assigning an order.")
        writer_deadline = cleaned.get("writer_deadline")
        if writer_deadline:
            if writer_deadline <= timezone.now():
                self.add_error("writer_deadline", "Choose a writer deadline in the future.")
            elif self.instance.deadline and writer_deadline > self.instance.deadline:
                self.add_error("writer_deadline", "The writer deadline cannot be later than the client deadline.")
        return cleaned

    def save(self, commit=True):
        order = super().save(commit=False)
        writer = self.cleaned_data["assigned_writer"]
        if commit:
            # Do not save this ModelForm instance after assignment.  It can
            # contain stale values from before another administrator changed
            # the order.  The model method locks and updates every mutable
            # assignment field as one transition.
            self.previous_writer_id = order.assign_to(
                writer,
                writer_rate_per_page=self.cleaned_data.get("writer_rate_per_page"),
                admin_notes=self.cleaned_data.get("admin_notes", ""),
                writer_deadline=self.cleaned_data.get("writer_deadline"),
            )
        return order


class OrderBidForm(forms.Form):
    """A writer's optional note when requesting an administrator assignment."""

    message = forms.CharField(
        required=False,
        max_length=1000,
        label="Message to the administrator",
        help_text="Optional. Briefly explain why you are available and suitable for this assignment.",
        widget=forms.Textarea(attrs={"rows": 5, "placeholder": "For example, I am available to complete this brief before the deadline."}),
    )

    def __init__(self, *args, order, writer, **kwargs):
        self.order = order
        self.writer = writer
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if not OrderBid._writer_is_eligible(self.writer):
            raise ValidationError("Writer approval and email verification are required before submitting a bid.")
        if (
            self.order.status != Order.Status.AVAILABLE
            or self.order.payment_status != Order.PaymentStatus.PAID
            or self.order.assigned_writer_id
        ):
            raise ValidationError("This order is no longer available for bid requests.")
        return cleaned


class OrderStatusForm(forms.Form):
    status = forms.ChoiceField(choices=())

    def __init__(self, *args, order, actor, **kwargs):
        self.order = order
        self.actor = actor
        super().__init__(*args, **kwargs)
        transitions = self._allowed_transitions()
        self.fields["status"].choices = [(value, label) for value, label in Order.Status.choices if value in transitions]

    def _allowed_transitions(self, order=None):
        order = order or self.order
        if self.actor.is_administrator:
            # Keep financial, delivery, revision, and cancellation transitions
            # behind dedicated audited actions. Administrators can still
            # correct the active work state after a writer is assigned.
            if not order.assigned_writer_id:
                return set()
            return {
                Order.Status.ASSIGNED: {Order.Status.IN_PROGRESS},
                Order.Status.IN_PROGRESS: {Order.Status.ASSIGNED},
            }.get(order.status, set())
        if self.actor.role == UserRole.WRITER and order.assigned_writer_id == self.actor.pk:
            return {
                Order.Status.ASSIGNED: {Order.Status.IN_PROGRESS},
            }.get(order.status, set())
        # Learners cancel through the dedicated cancellation flow, which asks
        # for a reason, checks for an open checkout and notifies the team.
        return set()

    def clean_status(self):
        status = self.cleaned_data["status"]
        if status not in self._allowed_transitions():
            raise ValidationError("This status change is not permitted.")
        return status

    def save(self):
        with transaction.atomic():
            locked_order = Order.objects.select_for_update().get(pk=self.order.pk)
            status = self.cleaned_data["status"]
            if status not in self._allowed_transitions(locked_order):
                raise ValueError("This status change is no longer permitted.")
            locked_order.status = status
            if locked_order.status == Order.Status.COMPLETED:
                locked_order.completed_at = timezone.now()
            locked_order.save(update_fields=["status", "completed_at", "updated_at"])
        self.order = locked_order
        return locked_order


class OrderUploadForm(forms.Form):
    kind = forms.ChoiceField(
        choices=[
            (OrderAttachment.AttachmentKind.DRAFT, "Assignment draft"),
            (OrderAttachment.AttachmentKind.COMPLETED_WORK, "Completed work"),
            (OrderAttachment.AttachmentKind.REVISION, "Revised work"),
        ]
    )
    files = MultipleFileField(
        label="Work files",
        validators=[validate_uploaded_file],
        widget=MultipleFileInput(
            attrs={
                "multiple": True,
            }
        ),
    )
    note = forms.CharField(required=False, max_length=3000, widget=forms.Textarea)

    def __init__(self, *args, allowed_kinds=None, **kwargs):
        """Limit the work type to the order's current writer workflow state."""

        super().__init__(*args, **kwargs)
        if allowed_kinds is not None:
            allowed_kinds = set(allowed_kinds)
            self.fields["kind"].choices = [
                choice for choice in self.fields["kind"].choices if choice[0] in allowed_kinds
            ]

    def clean_kind(self):
        kind = self.cleaned_data["kind"]
        if kind not in {
            OrderAttachment.AttachmentKind.DRAFT,
            OrderAttachment.AttachmentKind.COMPLETED_WORK,
            OrderAttachment.AttachmentKind.REVISION,
        }:
            raise ValidationError("Writers may only upload work deliverables here.")
        return kind


class ClientAttachmentForm(forms.Form):
    kind = forms.ChoiceField(
        choices=[
            (OrderAttachment.AttachmentKind.CLIENT_BRIEF, "Client brief"),
            (OrderAttachment.AttachmentKind.SUPPORTING_FILE, "Supporting file"),
        ]
    )
    files = MultipleFileField(
        label="Order files",
        validators=[validate_uploaded_file],
        widget=MultipleFileInput(attrs={"multiple": True}),
    )


class RevisionRequestForm(forms.ModelForm):
    class Meta:
        model = RevisionRequest
        fields = ["details"]
        widgets = {"details": forms.Textarea(attrs={"rows": 5})}


class OrderCancellationForm(forms.Form):
    reason = forms.CharField(max_length=3000, widget=forms.Textarea(attrs={"rows": 5}))

    def clean_reason(self):
        reason = self.cleaned_data["reason"].strip()
        if not reason:
            raise ValidationError("Provide a reason for the cancellation.")
        return reason


class RevisionProcessForm(forms.Form):
    action = forms.ChoiceField(
        choices=[
            ("in_progress", "Send to writer for revision"),
            ("deliver", "Approve revised work and deliver"),
            ("decline", "Decline revision request and retain delivery"),
        ]
    )
    note = forms.CharField(required=False, max_length=3000, widget=forms.Textarea(attrs={"rows": 4}))
    due_at = forms.DateTimeField(
        required=False,
        label="Revision deadline",
        widget=datetime_local_widget(),
        help_text="When the revised work is due. Used when sending the revision to the writer; the client and writer both see it.",
    )

    def clean(self):
        cleaned = super().clean()
        due_at = cleaned.get("due_at")
        if cleaned.get("action") == "in_progress" and due_at and due_at <= timezone.now():
            self.add_error("due_at", "Choose a revision deadline in the future.")
        return cleaned


class PricingConfigurationForm(forms.ModelForm):
    class Meta:
        model = PricingConfiguration
        fields = [
            "words_per_page",
            "gbp_price_per_page",
            "eur_price_per_page",
            "usd_price_per_page",
        ]
        labels = {
            "gbp_price_per_page": "GBP (£) price per page",
            "eur_price_per_page": "EUR (€) price per page",
            "usd_price_per_page": "USD ($) price per page",
        }

    def clean_words_per_page(self):
        value = self.cleaned_data["words_per_page"]
        if value < 1:
            raise ValidationError("Words per page must be at least 1.")
        return value


class OrderSearchForm(forms.Form):
    order_number = forms.CharField(required=False, max_length=16)
    timing = forms.ChoiceField(required=False, choices=[("", "Any timing"), ("late", "Late")])
    status = forms.ChoiceField(required=False, choices=[("", "All statuses")] + list(Order.Status.choices))
    course_type = forms.ChoiceField(required=False, choices=[("", "All courses")] + list(CourseProvider.choices))
    payment = forms.ChoiceField(
        required=False,
        choices=[("", "Any payment state"), (Order.PaymentStatus.PAID, "Paid"), (Order.PaymentStatus.PENDING, "Pending")],
    )


class ExtensionRequestForm(forms.Form):
    """A writer asking for a later deadline."""

    requested_deadline = forms.DateTimeField(label="New deadline you need", widget=datetime_local_widget())
    reason = forms.CharField(
        label="Why you need more time",
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "For example, the brief needs sources I am waiting for."}),
    )

    def __init__(self, *args, current_deadline=None, **kwargs):
        self.current_deadline = current_deadline
        super().__init__(*args, **kwargs)

    def clean_requested_deadline(self):
        value = self.cleaned_data["requested_deadline"]
        floor = max(self.current_deadline or timezone.now(), timezone.now())
        if value <= floor:
            raise ValidationError("Choose a time later than your current deadline.")
        return value


class ExtensionDecisionForm(forms.Form):
    """An administrator approving or declining a request for more time."""

    decision = forms.ChoiceField(choices=[("approve", "Approve"), ("decline", "Decline")])
    note = forms.CharField(required=False, max_length=500, label="Note to the writer")
    proposed_client_deadline = forms.DateTimeField(
        required=False,
        label="New client deadline to propose",
        widget=datetime_local_widget(),
    )


class ExtensionClientAnswerForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approve", "Agree"), ("decline", "Decline")])
    note = forms.CharField(required=False, max_length=500, label="Message (optional)")
