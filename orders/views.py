from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import UserRole
from accounts.permissions import role_required
from audit.services import log_event
from catalog.models import CourseLevel, CourseUnit
from config.seo import public_absolute_url

from .forms import (
    ExtensionClientAnswerForm,
    ExtensionDecisionForm,
    ExtensionRequestForm,
    AdminOrderEditForm,
    AdminOrderForm,
    ClientAttachmentForm,
    ClientOrderEditForm,
    ExternalPaymentConfirmationForm,
    OrderCancellationForm,
    OrderAssignmentForm,
    OrderBidForm,
    OrderForm,
    OrderSearchForm,
    OrderStatusForm,
    OrderUploadForm,
    PricingConfigurationForm,
    RevisionProcessForm,
    RevisionRequestForm,
)
from .deadlines import REVISION_DEFAULT
from .models import (
    PUBLIC_ORDER_UPLOAD_SESSION_KEY,
    DeadlineExtensionRequest,
    Order,
    OrderAttachment,
    OrderBid,
    OrderSubmission,
    PricingConfiguration,
    PublicOrderUpload,
    PublicOrderUploadBatch,
    PublicOrderUploadUnavailable,
    RevisionRequest,
    format_currency,
)


logger = logging.getLogger(__name__)


def _delete_order_attachment_from_storage(storage, file_name, order_id, failures, shared_files):
    """Delete one committed order attachment and report storage failures."""

    try:
        if OrderAttachment.objects.filter(file=file_name).exists():
            shared_files.add(file_name)
            return
        if storage.exists(file_name):
            storage.delete(file_name)
        if storage.exists(file_name):
            raise OSError("The storage backend still reports the file after deletion.")
    except Exception:
        failures.append(file_name)
        logger.exception(
            "Unable to delete an attachment for a deleted order",
            extra={"order_id": order_id, "file_name": file_name},
        )


def _schedule_assignment_notification(*, order, order_url, previous_writer_id=None, notification_url=None):
    """Send an assignment notice only after its locked state change commits."""

    order_id = order.pk
    expected_writer_id = order.assigned_writer_id
    expected_assigned_at = order.assigned_at
    expected_status = order.status

    def notify_after_commit():
        try:
            from communications.services import notify_order_assigned

            current_order = Order.objects.get(pk=order_id)
            # A later reassignment can commit before a deferred callback runs.
            # Never attach this transition's previous-writer attribution to a
            # newer assignment event.
            if (
                current_order.assigned_writer_id != expected_writer_id
                or current_order.assigned_at != expected_assigned_at
                or current_order.status != expected_status
            ):
                return
            notify_order_assigned(
                current_order,
                order_url=order_url,
                previous_writer_id=previous_writer_id,
                notification_url=notification_url,
                expected_writer_id=expected_writer_id,
                expected_assigned_at=expected_assigned_at,
                expected_status=expected_status,
            )
        except Exception:
            logger.exception("Unable to create order-assignment notifications", extra={"order_id": order_id})

    transaction.on_commit(notify_after_commit)


def _schedule_cancellation_notification(*, order, order_url, cancelled_by_client=False):
    """Send a cancellation notice only after its locked state change commits."""

    order_id = order.pk
    expected_cancelled_at = order.cancelled_at
    expected_status = order.status

    def notify_after_commit():
        try:
            from communications.services import notify_order_cancelled

            current_order = Order.objects.get(pk=order_id)
            if current_order.status != expected_status or current_order.cancelled_at != expected_cancelled_at:
                return
            notify_order_cancelled(
                current_order,
                order_url=order_url,
                cancelled_by_client=cancelled_by_client,
                expected_cancelled_at=expected_cancelled_at,
                expected_status=expected_status,
            )
        except Exception:
            logger.exception("Unable to create order-cancellation notifications", extra={"order_id": order_id})

    transaction.on_commit(notify_after_commit)


def _schedule_review_alert(order_id, submission_id):
    """Alert administrators after commit that work is waiting in the review queue."""

    def send():
        try:
            from communications.services import notify_work_submitted

            order = Order.objects.select_related("assigned_writer").get(pk=order_id)
            notify_work_submitted(order, OrderSubmission.objects.get(pk=submission_id))
        except Exception:
            logger.exception("Unable to send review-queue alert", extra={"order_id": order_id})

    transaction.on_commit(send)


def _schedule_revision_alert(revision_id):
    """Alert administrators and the writer after commit that the client wants changes."""

    def send():
        try:
            from communications.services import notify_revision_requested

            notify_revision_requested(
                RevisionRequest.objects.select_related("order", "order__assigned_writer").get(pk=revision_id)
            )
        except Exception:
            logger.exception("Unable to send revision alert", extra={"revision_id": revision_id})

    transaction.on_commit(send)


def _schedule_delivery_notification(*, order, order_url, submission_id):
    """Send a client delivery notice only after the delivery commits."""

    order_id = order.pk
    expected_completed_at = order.completed_at
    expected_status = order.status

    def notify_after_commit():
        try:
            from communications.services import notify_order_delivered

            current_order = Order.objects.get(pk=order_id)
            if current_order.status != expected_status or current_order.completed_at != expected_completed_at:
                return
            notify_order_delivered(
                current_order,
                order_url=order_url,
                submission_id=submission_id,
                expected_completed_at=expected_completed_at,
                expected_status=expected_status,
            )
        except Exception:
            logger.exception("Unable to create order-delivery notification", extra={"order_id": order_id})

    transaction.on_commit(notify_after_commit)


def _schedule_client_file_notification(*, order, attachment_ids, order_url):
    """Notify the current writer only after a client upload batch commits."""

    attachment_ids = tuple(sorted({int(attachment_id) for attachment_id in attachment_ids}))
    if (
        not attachment_ids
        or not order.assigned_writer_id
        or order.status not in {Order.Status.IN_PROGRESS, Order.Status.COMPLETED}
    ):
        return

    order_id = order.pk
    expected_writer_id = order.assigned_writer_id
    expected_status = order.status

    def notify_after_commit():
        try:
            from communications.services import notify_client_files_added

            current_order = Order.objects.get(pk=order_id)
            notify_client_files_added(
                current_order,
                attachment_ids=attachment_ids,
                order_url=order_url,
                expected_writer_id=expected_writer_id,
                expected_status=expected_status,
            )
        except Order.DoesNotExist:
            return
        except Exception:
            logger.exception(
                "Unable to create client-file notifications",
                extra={"order_id": order_id, "attachment_ids": attachment_ids},
            )

    transaction.on_commit(notify_after_commit)


# Only formats that browsers render safely and natively are served inline.
# Office documents and archives deliberately use the download response instead.
ATTACHMENT_PREVIEW_CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

ATTACHMENT_FILE_TYPE_LABELS = {
    ".pdf": "PDF document",
    ".doc": "Word document",
    ".docx": "Word document",
    ".xls": "Excel spreadsheet",
    ".xlsx": "Excel spreadsheet",
    ".ods": "OpenDocument spreadsheet",
    ".ppt": "PowerPoint presentation",
    ".pptx": "PowerPoint presentation",
    ".odp": "OpenDocument presentation",
    ".odt": "OpenDocument text document",
    ".txt": "Text document",
    ".csv": "CSV file",
    ".rtf": "Rich text document",
    ".png": "PNG image",
    ".jpg": "JPEG image",
    ".jpeg": "JPEG image",
    ".gif": "GIF image",
    ".webp": "WebP image",
    ".bmp": "Bitmap image",
    ".tif": "TIFF image",
    ".tiff": "TIFF image",
    ".zip": "ZIP archive",
}

DELIVERABLE_ATTACHMENT_KINDS = frozenset(
    {
        OrderAttachment.AttachmentKind.COMPLETED_WORK,
        OrderAttachment.AttachmentKind.REVISION,
    }
)


def _latest_non_draft_submission(order):
    """Return the most recent deliverable batch, with a stable tie-breaker."""

    return (
        order.submissions.exclude(kind=OrderSubmission.SubmissionKind.DRAFT)
        .order_by("-submitted_at", "-pk")
        .first()
    )


def _allowed_writer_submission_attachment_kinds(order):
    """Return work types the assigned writer may submit in the current state.

    A later batch never overwrites an earlier one.  Once a delivery is awaiting
    review or has already been delivered, a writer may submit a correction only
    in the same completed/revised category as the latest delivery batch.
    """

    draft = OrderAttachment.AttachmentKind.DRAFT
    completed = OrderAttachment.AttachmentKind.COMPLETED_WORK
    revision = OrderAttachment.AttachmentKind.REVISION

    if order.status == Order.Status.ASSIGNED:
        return frozenset({draft})
    if order.status == Order.Status.IN_PROGRESS:
        return frozenset({draft, completed})
    if order.status == Order.Status.REVISION:
        return frozenset({draft, revision})
    if order.status not in {Order.Status.AWAITING_REVIEW, Order.Status.COMPLETED}:
        return frozenset()

    latest = _latest_non_draft_submission(order)
    if latest is None:
        return frozenset()
    if latest.kind == OrderSubmission.SubmissionKind.COMPLETED:
        return frozenset({completed})
    if latest.kind == OrderSubmission.SubmissionKind.REVISED:
        return frozenset({revision})
    return frozenset()


def _writer_can_submit_work(user, order):
    """Whether this user can add a new work batch without changing history."""

    return bool(
        user.role == UserRole.WRITER
        and order.assigned_writer_id == user.pk
        and _allowed_writer_submission_attachment_kinds(order)
    )


def _attachment_filename(attachment):
    return attachment.original_filename or Path(attachment.file.name).name or "attachment"


def _attachment_extension(attachment):
    return Path(_attachment_filename(attachment)).suffix.lower()


def _attachment_preview_content_type(attachment):
    return ATTACHMENT_PREVIEW_CONTENT_TYPES.get(_attachment_extension(attachment))


def _attachment_file_type_label(attachment):
    extension = _attachment_extension(attachment)
    label = ATTACHMENT_FILE_TYPE_LABELS.get(extension, "File")
    return f"{label} ({extension.upper()})" if extension else label


def _attachment_is_delivered_to_client(attachment):
    """Return whether this writer file has reached the client workspace."""

    return bool(
        attachment.kind in DELIVERABLE_ATTACHMENT_KINDS
        and attachment.submission_id
        and attachment.submission.delivered_at
    )


def _can_access_order(user, order):
    return bool(
        user.is_administrator
        or order.client_id == user.pk
        or order.assigned_writer_id == user.pk
        or (
            user.role == UserRole.WRITER
            and order.status == Order.Status.AVAILABLE
            and order.payment_status == Order.PaymentStatus.PAID
            and user.can_work_on_orders
        )
    )


def _get_accessible_order(request, order_number):
    order = get_object_or_404(
        Order.objects.select_related("client", "assigned_writer", "course_level", "unit").prefetch_related(
            "attachments__submission", "payments", "submissions", "revision_requests"
        ),
        order_number=order_number,
    )
    if not _can_access_order(request.user, order):
        raise PermissionDenied("You cannot access this order.")
    return order


def _can_access_attachment(user, order, attachment):
    """Use the same delivery controls for previews and downloaded files."""

    if user.is_administrator:
        return True
    if user.role == UserRole.CLIENT:
        return bool(
            attachment.uploaded_by_id == user.pk
            or _attachment_is_delivered_to_client(attachment)
        )
    return bool(user.role == UserRole.WRITER and order.assigned_writer_id == user.pk)


def _get_accessible_attachment(request, order_number, attachment_id):
    order = _get_accessible_order(request, order_number)
    attachment = get_object_or_404(OrderAttachment, pk=attachment_id, order=order)
    if not _can_access_attachment(request.user, order, attachment):
        raise PermissionDenied("This file is not available to your account.")
    return order, attachment


def _attachment_file_response(attachment, *, as_attachment, content_type=None):
    """Return a private file response without trusting an uploaded MIME type."""

    try:
        file_handle = attachment.file.open("rb")
    except (FileNotFoundError, OSError) as exc:
        raise Http404("The attachment file is no longer available.") from exc

    response_kwargs = {
        "as_attachment": as_attachment,
        "filename": _attachment_filename(attachment),
    }
    if content_type:
        response_kwargs["content_type"] = content_type
    response = FileResponse(file_handle, **response_kwargs)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def _has_processing_payment(order):
    return order.payments.filter(status="processing").exists()


def _has_open_payment_notice(order):
    """The learner reported paying outside the website and it is being checked."""

    return order.payment_claims.filter(status="submitted").exists()


def _can_confirm_external_payment(order):
    """Whether an administrator may safely reconcile this unpaid brief.

    Abandoned or cancelled online checkouts do not block it; an open checkout
    is closed with the provider first. When the learner sent a payment notice,
    the administrator confirms that notice instead, so its details are kept.
    """

    from payments.models import Payment

    return bool(
        order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
        and order.payment_status == Order.PaymentStatus.PENDING
        and not order.assigned_writer_id
        and not order.payments.filter(status__in=Payment.SETTLED_STATUSES).exists()
        and not _has_open_payment_notice(order)
    )


def _client_can_edit_order(order, *, has_processing_payment=None):
    if has_processing_payment is None:
        has_processing_payment = _has_processing_payment(order)
    return bool(
        order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
        and order.payment_status == Order.PaymentStatus.PENDING
        and not has_processing_payment
        # The price must not change while support checks a reported payment.
        and not _has_open_payment_notice(order)
    )


def _client_can_cancel_order(order, *, has_processing_payment=None):
    if has_processing_payment is None:
        has_processing_payment = _has_processing_payment(order)
    return bool(
        order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING, Order.Status.AVAILABLE}
        and order.assigned_writer_id is None
        and not has_processing_payment
        and not _has_open_payment_notice(order)
    )


@role_required(UserRole.CLIENT, UserRole.WRITER)
def order_list(request):
    if request.user.is_administrator:
        orders = Order.objects.all()
    elif request.user.role == UserRole.CLIENT:
        orders = Order.objects.for_client(request.user)
    else:
        assigned_orders = Order.objects.filter(assigned_writer=request.user)
        available_orders = Order.objects.available_to_writers() if request.user.can_work_on_orders else Order.objects.none()
        orders = assigned_orders | available_orders
    form = OrderSearchForm(request.GET or None)
    if form.is_valid():
        if form.cleaned_data["order_number"]:
            orders = orders.filter(order_number__iexact=form.cleaned_data["order_number"])
        if form.cleaned_data["status"]:
            orders = orders.filter(status=form.cleaned_data["status"])
        if form.cleaned_data["timing"] == "late":
            from .deadlines import overdue_filter

            orders = orders.filter(overdue_filter())
        if form.cleaned_data["course_type"]:
            orders = orders.filter(course_level__provider=form.cleaned_data["course_type"])
        if form.cleaned_data["payment"]:
            orders = orders.filter(payment_status=form.cleaned_data["payment"])
            if request.user.role == UserRole.CLIENT and form.cleaned_data["payment"] == Order.PaymentStatus.PENDING:
                orders = orders.filter(status__in=[Order.Status.DRAFT, Order.Status.PAYMENT_PENDING])
    return render(
        request,
        "dashboard/orders.html",
        {"orders": orders.select_related("client", "assigned_writer", "course_level", "unit"), "search_form": form, "order_statuses": Order.Status.choices},
    )


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def order_create(request):
    if request.user.is_administrator:
        return redirect("orders:admin_create")
    draft = request.session.get("pending_order_draft", {})
    initial = {
        key: draft[key]
        for key in ("assignment_title", "assignment_description", "word_count", "deadline", "referencing_style", "priority")
        if draft.get(key)
    }
    course_level = None
    draft_level = draft.get("course_level", "")
    if str(draft_level).isdigit():
        course_level = CourseLevel.objects.filter(pk=draft_level, is_active=True).first()
    if course_level is None:
        # Keep drafts made before the level-ID picker deployable.
        provider = draft.get("course_type")
        level_match = __import__("re").search(r"(\d+)$", str(draft_level))
        if provider and level_match:
            course_level = CourseLevel.objects.filter(
                provider=provider,
                level=int(level_match.group(1)),
                is_active=True,
            ).first()
    if course_level:
        initial["course_level"] = course_level.pk
        unit = None
        draft_unit = draft.get("unit", "")
        if str(draft_unit).isdigit():
            unit = CourseUnit.objects.filter(pk=draft_unit, course_level=course_level, is_active=True).first()
        if unit is None and draft.get("unit_code"):
            unit = CourseUnit.objects.filter(
                course_level=course_level,
                code__iexact=draft.get("unit_code", ""),
                is_active=True,
            ).first()
        if unit:
            initial["unit"] = unit.pk
        else:
            initial["manual_unit_code"] = draft.get("manual_unit_code") or draft.get("unit_code", "")
            initial["manual_unit_name"] = draft.get("manual_unit_name") or draft.get("unit_name", "")
    upload_batch_token = request.session.get(PUBLIC_ORDER_UPLOAD_SESSION_KEY)
    staged_upload_count = 0
    if draft and upload_batch_token:
        staged_upload_count = PublicOrderUpload.objects.filter(
            batch__token=upload_batch_token,
            batch__expires_at__gt=timezone.now(),
        ).count()

    form = OrderForm(request.POST or None, request.FILES or None, client=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                order = form.save()
                if draft and upload_batch_token:
                    PublicOrderUploadBatch.attach_to_order(
                        token=upload_batch_token,
                        order=order,
                        uploaded_by=request.user,
                    )
        except PublicOrderUploadUnavailable as error:
            form.add_error(None, str(error))
        else:
            request.session.pop("pending_order_draft", None)
            request.session.pop(PUBLIC_ORDER_UPLOAD_SESSION_KEY, None)
            request.session.modified = True
            log_event(request, "order.created", order, {"order_number": order.order_number})
            try:
                from communications.services import notify_order_placed

                notify_order_placed(
                    order,
                    order_url=request.build_absolute_uri(
                        reverse("orders:detail", kwargs={"order_number": order.order_number})
                    ),
                )
            except Exception:
                # The saved order remains valid even if a mail provider or
                # optional notification service is temporarily unavailable.
                logger.exception("Unable to create order-placement notifications", extra={"order_id": order.pk})
            messages.success(request, f"Order {order.order_number} was created. Review the quote before payment.")
            return redirect("orders:detail", order_number=order.order_number)
    if request.method == "GET" and draft:
        if staged_upload_count:
            file_label = "file" if staged_upload_count == 1 else "files"
            messages.info(
                request,
                f"Your saved brief and {staged_upload_count} supporting {file_label} have been added. Confirm the course and unit before submitting.",
            )
        else:
            messages.info(request, "Your saved brief has been added where possible. Confirm the course and unit before submitting.")
    return render(
        request,
        "dashboard/order_form.html",
        {"form": form, "pricing": form.pricing, "staged_upload_count": staged_upload_count},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_order_create(request):
    """Create a client-owned order and optionally confirm a manual payment."""
    form = AdminOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # The order and its manual payment are saved together, so an order is
        # never left half-created as unpaid when the payment step fails.
        with transaction.atomic():
            order = form.save()
            if form.confirm_manual_payment:
                # A manual record keeps back-office orders visible in finance reports
                # and gives the selected client the same receipt/invoice trail.
                from payments.models import Payment

                payment = Payment.objects.create(
                    order=order,
                    client=order.client,
                    provider=Payment.Provider.MANUAL,
                    amount=order.total_price,
                    currency=order.currency,
                )
                payment.mark_succeeded(f"manual-{order.pk}-{payment.pk}", {"source": "admin_order_create"})
        order.refresh_from_db()
        log_event(
            request,
            "order.admin_created",
            order,
            {"client_id": order.client_id, "available": order.status == Order.Status.AVAILABLE},
        )
        messages.success(request, f"Order {order.order_number} was created for {order.client.full_name or order.client.email}.")
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/admin_order_form.html", {"form": form, "pricing": form.pricing, "mode": "create"})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_order_edit(request, order_number):
    order = get_object_or_404(Order, order_number=order_number)
    previous_deadline, previous_writer_deadline = order.deadline, order.writer_deadline
    form = AdminOrderEditForm(request.POST or None, instance=order)
    if request.method == "POST" and form.is_valid():
        order = form.save()
        _schedule_deadline_change_notice(
            order.pk,
            client_changed=order.deadline != previous_deadline,
            writer_changed=order.writer_deadline != previous_writer_deadline,
        )
        log_event(request, "order.edited", order, {"order_number": order.order_number})
        messages.success(request, "Order details updated.")
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/admin_order_form.html", {"form": form, "order": order, "mode": "edit"})


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def client_order_edit(request, order_number):
    """Let a client correct an unpaid brief before a provider checkout starts."""

    if request.user.role != UserRole.CLIENT:
        raise PermissionDenied("Only the client who owns an order can edit its brief.")

    order = get_object_or_404(Order.objects.for_client(request.user), order_number=order_number)
    if request.method == "POST":
        updated = False
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update().for_client(request.user), pk=order.pk)
            if not _client_can_edit_order(order):
                raise PermissionDenied("Only unpaid orders without an active checkout or payment being checked can be edited.")
            form = ClientOrderEditForm(request.POST, request.FILES, instance=order, client=request.user)
            if form.is_valid():
                order = form.save()
                updated = True
        if updated:
            log_event(request, "order.client_edited", order, {"order_number": order.order_number})
            messages.success(request, "Your unpaid order brief has been updated. Review the revised total before payment.")
            return redirect("orders:detail", order_number=order.order_number)
    else:
        if not _client_can_edit_order(order):
            raise PermissionDenied("Only unpaid orders without an active checkout or payment being checked can be edited.")
        form = ClientOrderEditForm(instance=order, client=request.user)
    return render(request, "orders/client_order_form.html", {"form": form, "order": order})


def _render_order_detail(request, order, *, external_payment_confirmation_form=None):
    """Render a detail page for a loaded, access-checked order."""

    attachments = list(order.attachments.all())
    has_processing_payment = _has_processing_payment(order)
    has_payment_record = bool(order.payments.all()) or order.payment_claims.exists()
    is_order_client = request.user.role == UserRole.CLIENT and order.client_id == request.user.pk
    writer_can_submit_work = _writer_can_submit_work(request.user, order)
    writer_has_prior_submission = bool(
        request.user.role == UserRole.WRITER
        and order.assigned_writer_id == request.user.pk
        and order.submissions.exists()
    )
    writer_bid = None
    pending_bids = []
    if request.user.role == UserRole.WRITER:
        writer_bid = OrderBid.objects.filter(order=order, writer=request.user).first()
    elif request.user.is_administrator:
        pending_bids = list(
            OrderBid.objects.filter(order=order, status=OrderBid.Status.PENDING)
            .select_related("writer")
            .order_by("-submitted_at", "-pk")
        )
    # Keep the page list and the preview/download endpoints on exactly the
    # same visibility policy.  A delivered file remains accessible even if
    # the parent order later enters another revision.
    visible_attachments = [
        attachment for attachment in attachments if _can_access_attachment(request.user, order, attachment)
    ]
    for attachment in visible_attachments:
        # These presentation fields are derived from the trusted filename,
        # never the MIME type provided by the uploader.
        attachment.is_previewable = _attachment_preview_content_type(attachment) is not None
        attachment.file_type_label = _attachment_file_type_label(attachment)
    order_events = [
        {"title": "Order created", "description": "The client submitted the assignment brief.", "created_at": order.created_at, "is_complete": True},
        {
            "title": "Payment",
            "description": "Payment confirmed." if order.payment_status == Order.PaymentStatus.PAID else "Payment is pending.",
            "created_at": next((payment.paid_at for payment in order.payments.all() if payment.paid_at), None),
            "is_complete": order.payment_status == Order.PaymentStatus.PAID,
            "is_current": order.payment_status == Order.PaymentStatus.PENDING,
        },
        {
            "title": "Writer allocation",
            "description": "A writer is assigned." if order.assigned_writer_id else "Awaiting writer allocation.",
            "created_at": order.assigned_at,
            "is_complete": bool(order.assigned_writer_id),
            "is_current": order.status in {Order.Status.AVAILABLE, Order.Status.ASSIGNED},
        },
        {
            "title": "Delivery",
            "description": "Completed work is available." if order.status == Order.Status.COMPLETED else "Work is in progress.",
            "created_at": order.completed_at,
            "is_complete": order.status == Order.Status.COMPLETED,
            "is_current": order.status in {Order.Status.IN_PROGRESS, Order.Status.AWAITING_REVIEW, Order.Status.REVISION},
        },
    ]
    # Two-way reviews: the learner rates the work first; only then can the
    # writer who delivered it rate the learner. Both are read-only once saved.
    from content.models import Review, WriterFeedback

    order_review = Review.objects.filter(order=order).select_related("writer").first()
    order_writer_feedback = WriterFeedback.objects.filter(order=order).first()
    review_writer_id = (order_review.writer_id if order_review and order_review.writer_id else order.assigned_writer_id)
    is_review_writer = bool(review_writer_id and review_writer_id == request.user.pk)
    # Requests for more time: the writer sees their own, the administrator
    # decides, and the client is shown one only when their agreement is needed.
    open_time_request = DeadlineExtensionRequest.open_for(order)
    is_order_writer = request.user.role == UserRole.WRITER and order.assigned_writer_id == request.user.pk
    if open_time_request and not (
        request.user.is_administrator
        or is_order_writer
        or (is_order_client and open_time_request.status == DeadlineExtensionRequest.Status.AWAITING_CLIENT)
    ):
        open_time_request = None
    can_request_more_time = bool(
        is_order_writer
        and not open_time_request
        and order.status in {Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.REVISION}
    )
    return render(
        request,
        "dashboard/order_detail.html",
        {
            "order": order,
            "order_review": order_review,
            "order_writer_feedback": order_writer_feedback,
            "is_review_writer": is_review_writer,
            "open_time_request": open_time_request,
            "can_request_more_time": can_request_more_time,
            "show_reviews": bool(order_review or order_writer_feedback or (is_order_client and order.status == Order.Status.COMPLETED)),
            "order_events": order_events,
            "visible_attachments": visible_attachments,
            "writer_can_submit_work": writer_can_submit_work,
            "writer_has_prior_submission": writer_has_prior_submission,
            "writer_bid": writer_bid,
            "pending_bids": pending_bids,
            "has_processing_payment": has_processing_payment,
            "processing_payment": order.payments.filter(status="processing").order_by("-created_at").first() if has_processing_payment else None,
            "client_can_edit_order": is_order_client and _client_can_edit_order(order, has_processing_payment=has_processing_payment),
            "client_can_cancel_order": is_order_client and _client_can_cancel_order(order, has_processing_payment=has_processing_payment),
            "client_can_delete_order": bool(
                is_order_client
                and order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
                and order.payment_status == Order.PaymentStatus.PENDING
                and not has_payment_record
            ),
            "payment_notice": order.payment_claims.filter(status="submitted").first(),
            "client_can_report_outside_payment": bool(
                is_order_client
                and order.status in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}
                and order.payment_status == Order.PaymentStatus.PENDING
                and not _has_open_payment_notice(order)
            ),
            "can_confirm_external_payment": bool(
                request.user.is_administrator and _can_confirm_external_payment(order)
            ),
            "external_payment_confirmation_form": (
                external_payment_confirmation_form
                if request.user.is_administrator and _can_confirm_external_payment(order)
                else None
            ),
        },
    )


@role_required(UserRole.CLIENT, UserRole.WRITER)
def order_detail(request, order_number):
    order = _get_accessible_order(request, order_number)
    form = ExternalPaymentConfirmationForm(order=order) if _can_confirm_external_payment(order) else None
    return _render_order_detail(request, order, external_payment_confirmation_form=form)


@role_required(UserRole.ADMIN)
@require_POST
def confirm_external_payment(request, order_number):
    """Record an administrator-verified external payment for a draft order."""

    order = get_object_or_404(
        Order.objects.select_related("client", "assigned_writer", "course_level", "unit").prefetch_related(
            "attachments", "payments", "submissions", "revision_requests"
        ),
        order_number=order_number,
    )
    form = ExternalPaymentConfirmationForm(request.POST, order=order)
    if not form.is_valid():
        return _render_order_detail(request, order, external_payment_confirmation_form=form)

    from payments.models import Payment
    from payments.services import CHECKOUT_PAID
    from payments.views import CHECKOUTS_BLOCKED, release_open_checkouts

    outcome, detail = release_open_checkouts(order, reason="An administrator confirmed a payment made outside the website.")
    if outcome == CHECKOUT_PAID:
        messages.info(request, "The learner's online checkout was paid, so the order is already paid.")
        return redirect("payments:detail", payment_id=detail.pk)
    if outcome == CHECKOUTS_BLOCKED:
        messages.error(request, detail)
        return redirect("orders:detail", order_number=order.order_number)

    try:
        # Keep the financial state change and its audit trail in one outer
        # transaction. Payment.confirm_external_payment takes the order row
        # lock and performs its own nested atomic work.
        with transaction.atomic():
            payment = Payment.confirm_external_payment(
                order_id=order.pk,
                actor=request.user,
                provider_reference=form.cleaned_data["external_payment_reference"],
                confirmation_note=form.cleaned_data["confirmation_note"],
                currency=form.cleaned_data["currency"],
            )
            log_event(
                request,
                "order.external_payment_confirmed",
                payment.order,
                {
                    "payment_id": payment.pk,
                    "amount": str(payment.amount),
                    "provider": payment.provider,
                    "currency": payment.currency,
                },
            )
    except ValueError as exc:
        form.add_error(None, str(exc))
        messages.error(request, str(exc))
        order.refresh_from_db()
        return _render_order_detail(request, order, external_payment_confirmation_form=form)

    from payments.notifications import send_payment_confirmation_once

    send_payment_confirmation_once(payment)
    messages.success(request, "External payment confirmed. The order is now paid and available.")
    return redirect("orders:detail", order_number=payment.order.order_number)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def assign_order(request, order_number):
    order = get_object_or_404(Order, order_number=order_number)
    initial = {}
    approving_bid = None
    bid_id = request.GET.get("bid", "")
    if request.method == "GET" and bid_id.isdigit():
        approving_bid = (
            OrderBid.objects.select_related("writer")
            .filter(pk=int(bid_id), order=order, status=OrderBid.Status.PENDING)
            .first()
        )
        if approving_bid is not None:
            initial["assigned_writer"] = approving_bid.writer_id
    form = OrderAssignmentForm(request.POST or None, instance=order, initial=initial)
    if request.method == "POST" and form.is_valid():
        assigned_writer_id = form.cleaned_data["assigned_writer"].pk
        try:
            with transaction.atomic():
                order = form.save()
                previous_writer_id = form.previous_writer_id
                if previous_writer_id != assigned_writer_id:
                    _schedule_assignment_notification(
                        order=order,
                        order_url=request.build_absolute_uri(
                            reverse("orders:detail", kwargs={"order_number": order.order_number})
                        ),
                        previous_writer_id=previous_writer_id,
                        notification_url=request.build_absolute_uri(reverse("communications:notifications")),
                    )
        except ValueError as exc:
            # A concurrent payment, cancellation, or account change can make
            # a form valid at render time invalid at the locked transition.
            form.add_error(None, str(exc))
            order.refresh_from_db()
        else:
            _schedule_bids_settled_alert(order.pk)
            approved_bid = OrderBid.objects.filter(
                order=order, writer_id=order.assigned_writer_id, status=OrderBid.Status.SELECTED
            ).exists()
            log_event(request, "order.assigned", order, {"writer_id": order.assigned_writer_id, "bid_approved": approved_bid})
            messages.success(
                request,
                "Bid approved. The writer has been notified and can now start work."
                if approved_bid
                else "Writer assigned.",
            )
            return redirect("orders:detail", order_number=order.order_number)
    pending_bids = OrderBid.objects.filter(order=order, status=OrderBid.Status.PENDING).select_related("writer")
    return render(
        request,
        "orders/order_assign.html",
        {"form": form, "order": order, "pending_bids": pending_bids, "approving_bid": approving_bid},
    )


def _schedule_writer_declined_alert(order_id, writer_id):
    """Tell administrators a writer turned down an assigned order, so it can be reassigned."""

    def send():
        try:
            from communications.services import notify_writer_declined_order

            notify_writer_declined_order(Order.objects.get(pk=order_id), writer_id)
        except Exception:
            logger.exception("Unable to send writer-declined alert", extra={"order_id": order_id})

    transaction.on_commit(send)


def _schedule_bids_settled_alert(order_id):
    """Once an assignment commits, tell writers whose bids were not chosen."""

    def send():
        try:
            from communications.services import notify_bids_settled

            notify_bids_settled(Order.objects.get(pk=order_id))
        except Exception:
            logger.exception("Unable to send bid outcome alerts", extra={"order_id": order_id})

    transaction.on_commit(send)


def _schedule_deadline_change_notice(order_id, *, client_changed, writer_changed):
    """After an administrator moves a deadline, tell the client and writer affected."""

    if not (client_changed or writer_changed):
        return

    def send():
        try:
            from communications.services import notify_deadline_changed

            notify_deadline_changed(
                Order.objects.get(pk=order_id), client_changed=client_changed, writer_changed=writer_changed
            )
        except Exception:
            logger.exception("Unable to send deadline change notice", extra={"order_id": order_id})

    transaction.on_commit(send)


def _schedule_extension_notice(extension_id, event):
    """Send the notice for a request for more time once the change commits."""

    def send():
        try:
            from communications import services

            extension = DeadlineExtensionRequest.objects.select_related(
                "order", "order__client", "requested_by"
            ).get(pk=extension_id)
            if event == "requested":
                services.notify_extension_requested(extension)
            elif event == "needs_client":
                services.notify_extension_needs_client(extension)
            elif event == "client_answered":
                services.notify_extension_decided(extension, by_client=True)
            else:
                services.notify_extension_decided(extension)
        except Exception:
            logger.exception("Unable to send more-time notice", extra={"extension_id": extension_id})

    transaction.on_commit(send)


def _safe_next(request, fallback, *args, **kwargs):
    next_url = request.POST.get("next", "")
    if next_url.startswith("/") and not next_url.startswith("//"):
        return redirect(next_url)
    return redirect(fallback, *args, **kwargs)


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
def request_extension(request, order_number):
    from .deadlines import writer_due

    order = _get_accessible_order(request, order_number)
    if order.assigned_writer_id != request.user.pk or order.status not in {
        Order.Status.ASSIGNED,
        Order.Status.IN_PROGRESS,
        Order.Status.REVISION,
    }:
        raise PermissionDenied("Only the writer working on this order can ask for more time.")
    if DeadlineExtensionRequest.open_for(order):
        messages.info(request, "You have already asked for more time on this order. You will be told the answer.")
        return redirect("orders:detail", order_number=order.order_number)
    current = writer_due(order)
    suggested = max(current, timezone.now()) + timedelta(hours=24)
    form = ExtensionRequestForm(
        request.POST or None,
        current_deadline=current,
        initial={"requested_deadline": timezone.localtime(suggested).replace(second=0, microsecond=0)},
    )
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                extension = DeadlineExtensionRequest.submit(
                    order=order,
                    writer=request.user,
                    requested_deadline=form.cleaned_data["requested_deadline"],
                    reason=form.cleaned_data["reason"],
                )
                _schedule_extension_notice(extension.pk, "requested")
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            log_event(request, "order.extension_requested", order, {"extension_id": extension.pk})
            messages.success(
                request,
                "Your request for more time was sent to the administrator. Your current deadline applies until it is approved.",
            )
            return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/extension_request.html", {"form": form, "order": order, "current_deadline": current})


_TIME_TABS = [
    ("pending", "Awaiting you"),
    ("awaiting_client", "Awaiting client"),
    ("approved", "Approved"),
    ("declined", "Declined"),
    ("cancelled", "Cancelled"),
    ("all", "All"),
]


@role_required(UserRole.ADMIN)
def time_request_list(request):
    status = request.GET.get("status", "pending")
    if status not in {key for key, _ in _TIME_TABS}:
        status = "pending"
    base = DeadlineExtensionRequest.objects.select_related(
        "order", "order__assigned_writer", "requested_by", "decided_by"
    )
    counts = {row["status"]: row["total"] for row in base.values("status").annotate(total=Count("pk"))}
    counts["all"] = sum(counts.values())
    rows = list(base if status == "all" else base.filter(status=status))
    return render(
        request,
        "orders/time_request_list.html",
        {
            "time_requests": rows,
            "status": status,
            "tabs": [(key, label, counts.get(key, 0)) for key, label in _TIME_TABS],
        },
    )


@role_required(UserRole.ADMIN)
@require_POST
def time_request_decide(request, request_id):
    extension = get_object_or_404(DeadlineExtensionRequest, pk=request_id)
    form = ExtensionDecisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose Approve or Decline, and check the dates.")
        return _safe_next(request, "orders:time_requests")
    approve = form.cleaned_data["decision"] == "approve"
    try:
        with transaction.atomic():
            extension.admin_decide(
                admin=request.user,
                approve=approve,
                note=form.cleaned_data["note"],
                proposed_client_deadline=form.cleaned_data["proposed_client_deadline"],
            )
            _schedule_extension_notice(
                extension.pk,
                "needs_client" if extension.status == DeadlineExtensionRequest.Status.AWAITING_CLIENT else "decided",
            )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        log_event(request, "order.extension_decided", extension.order, {"extension_id": extension.pk, "status": extension.status})
        if extension.status == DeadlineExtensionRequest.Status.AWAITING_CLIENT:
            messages.success(request, "Approved. The client has been asked to agree to the new delivery time.")
        elif extension.status == DeadlineExtensionRequest.Status.APPROVED:
            messages.success(request, "More time approved. The writer has been told their new deadline.")
        else:
            messages.success(request, "Request declined. The writer has been told.")
    return _safe_next(request, "orders:time_requests")


@role_required(UserRole.CLIENT)
@require_POST
def time_request_answer(request, request_id):
    extension = get_object_or_404(DeadlineExtensionRequest, pk=request_id, order__client=request.user)
    form = ExtensionClientAnswerForm(request.POST)
    if form.is_valid():
        approve = form.cleaned_data["decision"] == "approve"
        try:
            with transaction.atomic():
                extension.client_decide(client=request.user, approve=approve, note=form.cleaned_data["note"])
                _schedule_extension_notice(extension.pk, "client_answered")
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            log_event(request, "order.extension_answered", extension.order, {"extension_id": extension.pk, "status": extension.status})
            if approve:
                messages.success(request, "Thank you. The new delivery time is now shown on your order.")
            else:
                messages.success(request, "You declined. Your original delivery time stays.")
    else:
        messages.error(request, "Choose Agree or Decline.")
    return redirect("orders:detail", order_number=extension.order.order_number)


_BID_TABS = [
    ("pending", "Awaiting review"),
    ("selected", "Approved"),
    ("not_selected", "Not approved"),
    ("withdrawn", "Withdrawn"),
]


def _bid_tab_counts(bids):
    counts = {value: 0 for value, _ in _BID_TABS}
    for row in bids.values("status").annotate(total=Count("id")):
        counts[row["status"]] = row["total"]
    counts["all"] = sum(counts.values())
    return counts


@role_required(UserRole.ADMIN)
def bid_admin_list(request):
    """Every writer bid in one place, newest first, with approve and decline actions."""

    status = request.GET.get("status", "pending")
    all_bids = OrderBid.objects.all()
    counts = _bid_tab_counts(all_bids)
    bids = all_bids.select_related("order", "order__course_level", "writer", "order__assigned_writer").annotate(
        bids_on_order=Count("order__bids", filter=Q(order__bids__status=OrderBid.Status.PENDING), distinct=True)
    )
    if status in OrderBid.Status.values:
        bids = bids.filter(status=status)
    else:
        status = "all"
    pending = all_bids.filter(status=OrderBid.Status.PENDING)
    summary = {
        "pending": counts["pending"],
        "writers": pending.values("writer").distinct().count(),
        "orders": pending.values("order").distinct().count(),
    }
    from content.ratings import writer_rating

    bids = list(bids)
    ratings = {}
    for bid in bids:
        if bid.writer_id not in ratings:
            ratings[bid.writer_id] = writer_rating(bid.writer)
        bid.writer_record = ratings[bid.writer_id]
    return render(
        request,
        "orders/bid_admin_list.html",
        {
            "bids": bids,
            "status": status,
            "tabs": _BID_TABS,
            "counts": counts,
            "summary": summary,
        },
    )


@role_required(UserRole.ADMIN)
@require_POST
def bid_decline(request, bid_id):
    try:
        bid = OrderBid.decline(bid_id=bid_id, reason=request.POST.get("reason", ""))
    except OrderBid.DoesNotExist:
        raise Http404("Bid not found.")
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        from communications.services import notify_bid_not_approved

        transaction.on_commit(lambda: notify_bid_not_approved(bid))
        log_event(request, "order.bid_declined", bid.order, {"bid_id": bid.pk, "writer_id": bid.writer_id})
        messages.success(request, "Bid declined. The writer has been told, and the order stays open.")
    next_url = request.POST.get("next", "")
    if next_url.startswith("/") and not next_url.startswith("//"):
        return redirect(next_url)
    return redirect("orders:bids")


@role_required(UserRole.WRITER)
def my_bids(request):
    """A writer's own bids: awaiting review, approved, not approved and withdrawn."""

    if request.user.role != UserRole.WRITER:
        raise PermissionDenied("Only writer accounts have bids.")
    status = request.GET.get("status", "pending")
    own = OrderBid.objects.filter(writer=request.user)
    counts = _bid_tab_counts(own)
    bids = own.select_related("order", "order__course_level", "order__assigned_writer")
    if status in OrderBid.Status.values:
        bids = bids.filter(status=status)
    else:
        status = "all"
    return render(
        request,
        "orders/my_bids.html",
        {"bids": bids, "status": status, "tabs": _BID_TABS, "counts": counts},
    )


@role_required(UserRole.WRITER)
@require_POST
def bid_withdraw(request, bid_id):
    try:
        bid = OrderBid.withdraw(bid_id=bid_id, writer=request.user)
    except OrderBid.DoesNotExist:
        raise Http404("Bid not found.")
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        log_event(request, "order.bid_withdrawn", bid.order, {"bid_id": bid.pk})
        messages.success(request, f"Your bid for order {bid.order.order_number} was withdrawn.")
    return redirect(reverse("orders:my_bids") + "?status=withdrawn")


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
def submit_order_bid(request, order_number):
    """Let an eligible writer request allocation of an available paid order."""

    if request.user.role != UserRole.WRITER:
        raise PermissionDenied("Only writer accounts can submit order bids.")

    order = _get_accessible_order(request, order_number)
    form = OrderBidForm(request.POST or None, order=order, writer=request.user)
    existing_bid = OrderBid.objects.filter(order=order, writer=request.user).first()
    if request.method == "POST" and form.is_valid():
        try:
            # Keep the order lock held until the administrator alert exists.
            # An administrator assignment waits on this transaction, so it
            # cannot resolve the bid and leave a stale unread queue alert.
            with transaction.atomic():
                bid, submitted = OrderBid.submit(
                    order_id=order.pk,
                    writer=request.user,
                    message=form.cleaned_data["message"],
                )
                if submitted:
                    from communications.services import notify_order_bid_submitted

                    notify_order_bid_submitted(order, bid)
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            if submitted:
                log_event(request, "order.bid_submitted", bid.order, {"bid_id": bid.pk, "writer_id": request.user.pk})
                messages.success(
                    request,
                    "Your bid was sent to the administrator for review. Follow it under My bids.",
                )
            else:
                messages.info(request, "You already have a bid awaiting review for this order.")
            return redirect("orders:my_bids")
    return render(request, "orders/order_bid.html", {"form": form, "order": order, "existing_bid": existing_bid})


@role_required(UserRole.WRITER)
@require_POST
def take_order(request, order_number):
    if not request.user.can_work_on_orders:
        raise PermissionDenied("Writer approval and email verification are required before taking orders.")
    order = get_object_or_404(Order, order_number=order_number)
    try:
        order.take_by(request.user)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        _schedule_assignment_notification(
            order=order,
            order_url=request.build_absolute_uri(
                reverse("orders:detail", kwargs={"order_number": order.order_number})
            ),
        )
        _schedule_bids_settled_alert(order.pk)
        log_event(request, "order.taken", order, {"writer_id": request.user.pk})
        messages.success(request, "Order accepted.")
    return redirect("orders:detail", order_number=order.order_number)


@role_required(UserRole.WRITER)
@require_POST
def decline_order(request, order_number):
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
        # A reassignment or acceptance may have occurred after the writer
        # loaded the page, so authorize against the locked current row.
        if order.assigned_writer_id != request.user.pk or order.status != Order.Status.ASSIGNED:
            raise PermissionDenied("Only the assigned writer may decline this order before work begins.")
        order.assigned_writer = None
        order.assigned_at = None
        order.status = Order.Status.AVAILABLE
        order.save(update_fields=["assigned_writer", "assigned_at", "status", "updated_at"])
        # An approved bid the writer turns down is closed, so the admin can choose again.
        OrderBid.objects.filter(order=order, writer=request.user, status=OrderBid.Status.SELECTED).update(
            status=OrderBid.Status.WITHDRAWN, reviewed_at=timezone.now()
        )
        _schedule_writer_declined_alert(order.pk, request.user.pk)
    log_event(request, "order.declined", order, {"writer_id": request.user.pk})
    messages.success(request, "Order declined and returned to the available queue.")
    return redirect("orders:list")


@role_required(UserRole.WRITER)
@require_POST
def accept_assignment(request, order_number):
    """Explicitly accept an admin-assigned order and begin work."""

    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
        if order.assigned_writer_id != request.user.pk or order.status != Order.Status.ASSIGNED:
            raise PermissionDenied("Only your assigned, unstarted order can be accepted.")
        order.status = Order.Status.IN_PROGRESS
        if request.user.profile.submission_workflow in Order.DeliveryWorkflow.values:
            order.delivery_workflow = request.user.profile.submission_workflow
        order.save(update_fields=["status", "delivery_workflow", "updated_at"])
    log_event(request, "order.assignment_accepted", order, {"writer_id": request.user.pk})
    messages.success(request, "Order accepted and moved to in progress.")
    return redirect("orders:detail", order_number=order.order_number)


@role_required(UserRole.WRITER)
@require_POST
def take_revision(request, order_number):
    """Record that the assigned writer has taken ownership of an open revision."""

    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
        if order.assigned_writer_id != request.user.pk or order.status != Order.Status.REVISION:
            raise PermissionDenied("Only the assigned writer can take this revision.")
        revision = (
            RevisionRequest.objects.select_for_update()
            .filter(order=order, status__in=[RevisionRequest.Status.OPEN, RevisionRequest.Status.IN_PROGRESS])
            .order_by("created_at")
            .first()
        )
        if revision is None:
            messages.info(request, "This revision is already in progress or resolved.")
            return redirect("orders:detail", order_number=order.order_number)
        if revision.status == RevisionRequest.Status.OPEN:
            revision.status = RevisionRequest.Status.IN_PROGRESS
            revision.save(update_fields=["status"])
    log_event(request, "order.revision_taken", order, {"revision_id": revision.pk})
    messages.success(request, "Revision accepted. Upload the revised work when it is ready.")
    return redirect("orders:detail", order_number=order.order_number)


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
def update_order_status(request, order_number):
    order = _get_accessible_order(request, order_number)
    form = OrderStatusForm(request.POST or None, order=order, actor=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            order = form.save()
        except ValueError as exc:
            # The state can change after the browser loaded its transition
            # choices.  Never write the stale form value over that change.
            form.add_error("status", str(exc))
            order.refresh_from_db()
        else:
            log_event(request, "order.status_changed", order, {"status": order.status})
            messages.success(request, "Order status updated.")
            return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/order_status_form.html", {"form": form, "order": order})


@role_required(UserRole.ADMIN)
@require_POST
def approve_submission(request, order_number):
    """Approve the latest writer delivery and expose it to the client."""
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
        # Recheck the state after taking the row lock.  This prevents two
        # administrators from independently approving the same work and
        # creating delivery events with different completion timestamps.
        if order.status != Order.Status.AWAITING_REVIEW:
            messages.error(request, "This order is not awaiting administrator review.")
            return redirect("orders:detail", order_number=order.order_number)
        submission = (
            order.submissions.select_for_update()
            .exclude(kind=OrderSubmission.SubmissionKind.DRAFT)
            .order_by("-submitted_at", "-pk")
            .first()
        )
        deliverable_exists = submission and OrderAttachment.objects.select_for_update().filter(
            submission=submission,
            kind__in=[OrderAttachment.AttachmentKind.COMPLETED_WORK, OrderAttachment.AttachmentKind.REVISION],
        ).exists()
        if not submission or not deliverable_exists:
            messages.error(request, "A completed writer submission and deliverable file are required before approval.")
            return redirect("orders:detail", order_number=order.order_number)
        now = timezone.now()
        submission.delivered_at = now
        submission.reviewed_at = now
        submission.reviewed_by = request.user
        submission.save(update_fields=["delivered_at", "reviewed_at", "reviewed_by"])
        order.status = Order.Status.COMPLETED
        order.completed_at = now
        order.save(update_fields=["status", "completed_at", "updated_at"])
        from payments.models import WriterPayout

        WriterPayout.ensure_for_order(order)
        if submission.kind == OrderSubmission.SubmissionKind.REVISED:
            order.revision_requests.exclude(
                status__in=[RevisionRequest.Status.RESOLVED, RevisionRequest.Status.DECLINED]
            ).update(
                status=RevisionRequest.Status.RESOLVED,
                resolution_note="Revised work approved and delivered.",
                resolved_by=request.user,
                resolved_at=now,
            )
        _schedule_delivery_notification(
            order=order,
            order_url=request.build_absolute_uri(
                reverse("orders:detail", kwargs={"order_number": order.order_number})
            ),
            submission_id=submission.pk,
        )
    log_event(request, "order.submission_approved", order, {"submission_id": submission.pk})
    messages.success(request, "Submission approved and delivered to the client workspace.")
    return redirect("orders:detail", order_number=order.order_number)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def process_revision(request, order_number):
    order = get_object_or_404(Order.objects.prefetch_related("revision_requests", "attachments"), order_number=order_number)
    open_revisions = order.revision_requests.exclude(
        status__in=[RevisionRequest.Status.RESOLVED, RevisionRequest.Status.DECLINED]
    )
    if not open_revisions.exists():
        messages.info(request, "There are no active revision requests for this order.")
        return redirect("orders:detail", order_number=order.order_number)
    current_due = next((revision.due_at for revision in open_revisions if revision.due_at), None)
    if not current_due or current_due <= timezone.now():
        current_due = timezone.now() + REVISION_DEFAULT
    form = RevisionProcessForm(
        request.POST or None,
        initial={"due_at": timezone.localtime(current_due).replace(second=0, microsecond=0)},
    )
    if request.method == "POST" and form.is_valid():
        action = form.cleaned_data["action"]
        note = form.cleaned_data["note"]
        transition = None
        revision_submission = None
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
            # Re-read every active revision under the same order lock.  A
            # concurrent delivery can otherwise let two administrators create
            # separate completion events and client notices.
            locked_revisions = list(
                order.revision_requests.select_for_update()
                .exclude(status__in=[RevisionRequest.Status.RESOLVED, RevisionRequest.Status.DECLINED])
            )
            if not locked_revisions:
                messages.info(request, "There are no active revision requests for this order.")
                return redirect("orders:detail", order_number=order.order_number)
            if order.status == Order.Status.CANCELLED:
                form.add_error(None, "Cancelled orders cannot be processed for revision.")
            elif action == "in_progress":
                if not order.assigned_writer_id:
                    form.add_error(None, "Assign a writer before sending a revision for work.")
                else:
                    now = timezone.now()
                    due_at = form.cleaned_data.get("due_at") or next(
                        (revision.due_at for revision in locked_revisions if revision.due_at and revision.due_at > now),
                        now + REVISION_DEFAULT,
                    )
                    RevisionRequest.objects.filter(pk__in=[revision.pk for revision in locked_revisions]).update(
                        status=RevisionRequest.Status.IN_PROGRESS,
                        resolution_note=note,
                        due_at=due_at,
                    )
                    order.status = Order.Status.REVISION
                    order.writer_deadline = due_at
                    order.save(update_fields=["status", "writer_deadline", "updated_at"])
                    transition = "in_progress"
            elif action == "deliver":
                # PostgreSQL does not permit ``FOR UPDATE`` on a DISTINCT
                # result set. Filter the locked submissions through an
                # attachment subquery instead of joining attachments and
                # deduplicating the parent rows.
                revision_submission_ids = OrderAttachment.objects.filter(
                    order=order,
                    kind=OrderAttachment.AttachmentKind.REVISION,
                    submission__isnull=False,
                ).values("submission_id")
                revision_submission = (
                    OrderSubmission.objects.select_for_update()
                    .filter(
                        order=order,
                        kind=OrderSubmission.SubmissionKind.REVISED,
                        pk__in=revision_submission_ids,
                    )
                    .order_by("-submitted_at", "-pk")
                    .first()
                )
                if revision_submission is None:
                    form.add_error(None, "Upload a revised work file before delivering the revision.")
                else:
                    now = timezone.now()
                    revision_submission.delivered_at = now
                    revision_submission.reviewed_at = now
                    revision_submission.reviewed_by = request.user
                    revision_submission.save(update_fields=["delivered_at", "reviewed_at", "reviewed_by"])
                    RevisionRequest.objects.filter(pk__in=[revision.pk for revision in locked_revisions]).update(
                        status=RevisionRequest.Status.RESOLVED,
                        resolution_note=note,
                        resolved_by=request.user,
                        resolved_at=now,
                    )
                    order.status = Order.Status.COMPLETED
                    order.completed_at = now
                    order.save(update_fields=["status", "completed_at", "updated_at"])
                    from payments.models import WriterPayout

                    WriterPayout.ensure_for_order(order)
                    _schedule_delivery_notification(
                        order=order,
                        order_url=request.build_absolute_uri(
                            reverse("orders:detail", kwargs={"order_number": order.order_number})
                        ),
                        submission_id=revision_submission.pk,
                    )
                    transition = "deliver"
            else:
                now = timezone.now()
                RevisionRequest.objects.filter(pk__in=[revision.pk for revision in locked_revisions]).update(
                    status=RevisionRequest.Status.DECLINED,
                    resolution_note=note,
                    resolved_by=request.user,
                    resolved_at=now,
                )
                order.status = Order.Status.COMPLETED
                order.save(update_fields=["status", "updated_at"])
                from payments.models import WriterPayout

                WriterPayout.ensure_for_order(order)
                transition = "decline"
        if transition == "in_progress":
            log_event(request, "order.revision_started", order, {"note": note})
            messages.success(request, "Revision request sent to the assigned writer.")
            return redirect("orders:detail", order_number=order.order_number)
        if transition == "deliver":
            log_event(request, "order.revision_delivered", order, {"note": note})
            messages.success(request, "Revised work approved and delivered to the client.")
            return redirect("orders:detail", order_number=order.order_number)
        if transition == "decline":
            log_event(request, "order.revision_declined", order, {"note": note})
            messages.success(request, "Revision request declined; the original delivery remains available.")
            return redirect("orders:detail", order_number=order.order_number)
    return render(
        request,
        "orders/revision_process.html",
        {"form": form, "order": order, "revision_requests": open_revisions},
    )


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def cancel_order(request, order_number):
    order = get_object_or_404(Order, order_number=order_number)
    if order.status == Order.Status.COMPLETED:
        messages.error(request, "Completed orders cannot be cancelled. Process a refund separately if required.")
        return redirect("orders:detail", order_number=order.order_number)
    if order.status == Order.Status.CANCELLED:
        messages.info(request, "This order is already cancelled.")
        return redirect("orders:detail", order_number=order.order_number)
    form = OrderCancellationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            order = get_object_or_404(Order.objects.select_for_update(), order_number=order_number)
            # Recheck after taking the lock because delivery or another
            # cancellation can happen after this page was rendered.
            if order.status == Order.Status.COMPLETED:
                messages.error(request, "Completed orders cannot be cancelled. Process a refund separately if required.")
                return redirect("orders:detail", order_number=order.order_number)
            if order.status == Order.Status.CANCELLED:
                messages.info(request, "This order is already cancelled.")
                return redirect("orders:detail", order_number=order.order_number)
            order.status = Order.Status.CANCELLED
            order.cancellation_reason = form.cleaned_data["reason"]
            order.cancelled_at = timezone.now()
            order.save(update_fields=["status", "cancellation_reason", "cancelled_at", "updated_at"])
            OrderBid.resolve_for_cancellation(order=order)
            DeadlineExtensionRequest.cancel_open(order, "The order was cancelled.")
            _schedule_cancellation_notification(
                order=order,
                order_url=request.build_absolute_uri(
                    reverse("orders:detail", kwargs={"order_number": order.order_number})
                ),
            )
        log_event(request, "order.cancelled", order, {"reason": order.cancellation_reason})
        messages.success(request, "Order cancelled. Use the payments area to record any applicable refund.")
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/order_cancel.html", {"form": form, "order": order})


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def client_cancel_order(request, order_number):
    """Record a client cancellation before a writer has begun work.

    A client cannot cancel active work from the browser because that can affect
    a writer and may require a provider-confirmed refund.  Those requests stay
    with the administrator workflow instead.
    """

    if request.user.role != UserRole.CLIENT:
        raise PermissionDenied("Only the client who owns an order can cancel it.")

    order = get_object_or_404(Order.objects.for_client(request.user), order_number=order_number)
    if not _client_can_cancel_order(order):
        raise PermissionDenied("This order is already active. Contact support to request a cancellation.")

    form = OrderCancellationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            if not _client_can_cancel_order(order):
                raise PermissionDenied("This order can no longer be cancelled from your account.")
            order.status = Order.Status.CANCELLED
            order.cancellation_reason = form.cleaned_data["reason"]
            order.cancelled_at = timezone.now()
            order.save(update_fields=["status", "cancellation_reason", "cancelled_at", "updated_at"])
            OrderBid.resolve_for_cancellation(order=order)
            DeadlineExtensionRequest.cancel_open(order, "The order was cancelled.")
            _schedule_cancellation_notification(
                order=order,
                order_url=request.build_absolute_uri(
                    reverse("orders:detail", kwargs={"order_number": order.order_number})
                ),
                cancelled_by_client=True,
            )
        log_event(request, "order.client_cancelled", order, {"order_number": order.order_number})
        messages.success(
            request,
            "Order cancellation recorded. If payment was completed, an administrator will review any eligible refund separately.",
        )
        return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/client_order_cancel.html", {"form": form, "order": order})


@role_required(UserRole.WRITER)
@require_http_methods(["GET", "POST"])
def upload_submission(request, order_number):
    order = _get_accessible_order(request, order_number)
    allowed_kinds = _allowed_writer_submission_attachment_kinds(order)
    if order.assigned_writer_id != request.user.pk:
        raise PermissionDenied("Only the assigned writer can submit work.")
    if not allowed_kinds:
        raise PermissionDenied("Work can only be uploaded for an assigned order that is still open for submission.")
    is_resubmission = order.submissions.exists()
    form = OrderUploadForm(
        request.POST or None,
        request.FILES or None,
        allowed_kinds=allowed_kinds,
    )
    if request.method == "POST" and form.is_valid():
        attachment_kind = form.cleaned_data["kind"]
        submission_kind = {
            OrderAttachment.AttachmentKind.DRAFT: OrderSubmission.SubmissionKind.DRAFT,
            OrderAttachment.AttachmentKind.COMPLETED_WORK: OrderSubmission.SubmissionKind.COMPLETED,
            OrderAttachment.AttachmentKind.REVISION: OrderSubmission.SubmissionKind.REVISED,
        }[attachment_kind]
        delivery_submission_id = None
        review_submission_id = None
        attachments = []
        try:
            with transaction.atomic():
                # Recheck the mutable assignment state under a row lock before
                # accepting a batch so concurrent actions cannot submit stale work.
                order = Order.objects.select_for_update().get(pk=order.pk)
                if order.assigned_writer_id != request.user.pk:
                    raise PermissionDenied("Only the assigned writer can submit work.")
                locked_allowed_kinds = _allowed_writer_submission_attachment_kinds(order)
                if attachment_kind not in locked_allowed_kinds:
                    raise PermissionDenied("This work type is not available for the order's current submission state.")
                is_resubmission = order.submissions.exists()

                submission = OrderSubmission.objects.create(
                    order=order,
                    submitted_by=request.user,
                    kind=submission_kind,
                    note=form.cleaned_data["note"],
                )
                for upload in form.cleaned_data["files"]:
                    # Keep every object so a failed transaction can also remove
                    # any file that storage accepted before the database rolled back.
                    attachment = OrderAttachment(
                        order=order,
                        submission=submission,
                        uploaded_by=request.user,
                        kind=attachment_kind,
                        file=upload,
                    )
                    attachments.append(attachment)
                    attachment.save()

                if submission_kind != OrderSubmission.SubmissionKind.DRAFT:
                    order.record_work_submission(submission)

                if submission_kind == OrderSubmission.SubmissionKind.DRAFT:
                    event_name = "order.draft_uploaded"
                    event_data = {
                        "submission_id": submission.pk,
                        "attachment_ids": [attachment.pk for attachment in attachments],
                        "attachment_count": len(attachments),
                        "is_resubmission": is_resubmission,
                    }
                    success_message = (
                        "Updated draft files uploaded. The order remains in progress."
                        if is_resubmission
                        else "Assignment draft files uploaded. The order remains in progress."
                    )
                elif order.delivery_workflow == Order.DeliveryWorkflow.DIRECT_CLIENT:
                    order.status = Order.Status.COMPLETED
                    order.completed_at = timezone.now()
                    submission.delivered_at = order.completed_at
                    submission.save(update_fields=["delivered_at"])
                    if submission_kind == OrderSubmission.SubmissionKind.REVISED:
                        order.revision_requests.exclude(
                            status__in=[RevisionRequest.Status.RESOLVED, RevisionRequest.Status.DECLINED]
                        ).update(
                            status=RevisionRequest.Status.RESOLVED,
                            resolution_note="Revised work delivered directly to the client.",
                            resolved_by=request.user,
                            resolved_at=order.completed_at,
                        )
                    event_name = "order.submitted"
                    delivery_submission_id = submission.pk
                    event_data = {
                        "submission_id": submission.pk,
                        "attachment_ids": [attachment.pk for attachment in attachments],
                        "attachment_count": len(attachments),
                        "is_resubmission": is_resubmission,
                    }
                    success_message = (
                        "Your updated work has been delivered to the client."
                        if is_resubmission
                        else "Your work has been delivered to the client."
                    )
                else:
                    order.status = Order.Status.AWAITING_REVIEW
                    event_name = "order.submitted"
                    review_submission_id = submission.pk
                    event_data = {
                        "submission_id": submission.pk,
                        "attachment_ids": [attachment.pk for attachment in attachments],
                        "attachment_count": len(attachments),
                        "is_resubmission": is_resubmission,
                    }
                    success_message = (
                        "Your updated work files have been submitted for review."
                        if is_resubmission
                        else "Your work files have been submitted for review."
                    )

                if submission_kind != OrderSubmission.SubmissionKind.DRAFT:
                    order.save(update_fields=["status", "completed_at", "updated_at"])
                    if order.status == Order.Status.COMPLETED:
                        from payments.models import WriterPayout

                        WriterPayout.ensure_for_order(order)
        except PermissionDenied:
            raise
        except Exception:
            # A storage, database, or integration failure must not leave the
            # writer with a blank 500 page or a partially persisted submission.
            for attachment in attachments:
                try:
                    if attachment.file and attachment.file._committed:
                        attachment.file.delete(save=False)
                except Exception:
                    logger.exception(
                        "Unable to clean up a failed writer submission file",
                        extra={"order_id": order.pk, "writer_id": request.user.pk},
                    )
            try:
                order.refresh_from_db()
            except Exception:
                # A database outage can be the original failure. Keep the
                # form response available even when the stale order object
                # cannot be refreshed for its re-render.
                logger.exception(
                    "Unable to refresh order after failed writer submission",
                    extra={"order_id": order.pk, "writer_id": request.user.pk},
                )
            logger.exception(
                "Unable to save writer submission",
                extra={
                    "order_id": order.pk,
                    "writer_id": request.user.pk,
                    "attachment_count": len(form.cleaned_data["files"]),
                },
            )
            form.add_error(
                None,
                "We could not save these work files, so nothing was submitted. Please try again. "
                "If the problem continues, contact support and quote this order number.",
            )
        else:
            try:
                log_event(request, event_name, order, event_data)
            except Exception:
                # Auditing must never turn an already-persisted submission into
                # a failed browser request. The server log retains the traceback.
                logger.exception("Unable to record writer-submission audit event", extra={"order_id": order.pk})
            if delivery_submission_id is not None:
                _schedule_delivery_notification(
                    order=order,
                    order_url=request.build_absolute_uri(
                        reverse("orders:detail", kwargs={"order_number": order.order_number})
                    ),
                    submission_id=delivery_submission_id,
                )
            if review_submission_id is not None:
                _schedule_review_alert(order.pk, review_submission_id)
            messages.success(request, success_message)
            return redirect("orders:detail", order_number=order.order_number)
    return render(
        request,
        "orders/order_upload.html",
        {"form": form, "order": order, "is_resubmission": is_resubmission},
    )


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def upload_client_attachment(request, order_number):
    order = _get_accessible_order(request, order_number)
    if order.client_id != request.user.pk:
        raise PermissionDenied("Only the client may add brief files.")
    form = ClientAttachmentForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        attachments = []
        try:
            with transaction.atomic():
                order = get_object_or_404(
                    Order.objects.select_for_update().for_client(request.user),
                    order_number=order_number,
                )
                for upload in form.cleaned_data["files"]:
                    attachment = OrderAttachment(
                        order=order,
                        uploaded_by=request.user,
                        kind=form.cleaned_data["kind"],
                        file=upload,
                    )
                    attachments.append(attachment)
                    attachment.save()
                _schedule_client_file_notification(
                    order=order,
                    attachment_ids=[attachment.pk for attachment in attachments],
                    order_url=request.build_absolute_uri(
                        reverse("orders:detail", kwargs={"order_number": order.order_number})
                    ),
                )
        except Exception:
            for attachment in attachments:
                try:
                    if attachment.file and attachment.file._committed:
                        attachment.file.delete(save=False)
                except Exception:
                    logger.exception(
                        "Unable to clean up a failed client attachment file",
                        extra={"order_id": order.pk, "client_id": request.user.pk},
                    )
            logger.exception(
                "Unable to save client attachment batch",
                extra={"order_id": order.pk, "client_id": request.user.pk},
            )
            form.add_error(None, "We could not save these files. Please try again.")
        else:
            file_label = "file" if len(attachments) == 1 else "files"
            messages.success(request, f"{len(attachments)} {file_label} uploaded.")
            return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/client_attachment_form.html", {"form": form, "order": order})


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def request_revision(request, order_number):
    order = _get_accessible_order(request, order_number)
    if order.client_id != request.user.pk:
        raise PermissionDenied("Only the client may request a revision.")
    if order.status != Order.Status.COMPLETED:
        raise PermissionDenied("A revision can be requested only after completed work has been delivered.")
    form = RevisionRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        revision = None
        with transaction.atomic():
            order = get_object_or_404(
                Order.objects.select_for_update().for_client(request.user),
                order_number=order_number,
            )
            if order.status != Order.Status.COMPLETED:
                raise PermissionDenied("A revision can be requested only after completed work has been delivered.")
            active_revision_exists = order.revision_requests.select_for_update().exclude(
                status__in=[RevisionRequest.Status.RESOLVED, RevisionRequest.Status.DECLINED]
            ).exists()
            if active_revision_exists:
                form.add_error(None, "A revision request is already active for this order.")
            else:
                revision = form.save(commit=False)
                revision.order = order
                revision.requested_by = request.user
                revision.due_at = (timezone.now() + REVISION_DEFAULT).replace(second=0, microsecond=0)
                revision.save()
                order.status = Order.Status.REVISION
                order.writer_deadline = revision.due_at
                order.save(update_fields=["status", "writer_deadline", "updated_at"])
        if revision is not None:
            log_event(request, "order.revision_requested", order, {"revision_id": revision.pk})
            _schedule_revision_alert(revision.pk)
            messages.success(request, "Your revision request was sent.")
            return redirect("orders:detail", order_number=order.order_number)
    return render(request, "orders/revision_request.html", {"form": form, "order": order})


@role_required(UserRole.CLIENT, UserRole.WRITER)
@require_http_methods(["GET", "HEAD"])
def preview_attachment(request, order_number, attachment_id):
    """Open browser-native document formats inline, otherwise download safely."""

    _order, attachment = _get_accessible_attachment(request, order_number, attachment_id)
    preview_content_type = _attachment_preview_content_type(attachment)
    return _attachment_file_response(
        attachment,
        as_attachment=preview_content_type is None,
        content_type=preview_content_type,
    )


@role_required(UserRole.CLIENT, UserRole.WRITER)
@require_http_methods(["GET", "HEAD"])
def download_attachment(request, order_number, attachment_id):
    _order, attachment = _get_accessible_attachment(request, order_number, attachment_id)
    return _attachment_file_response(attachment, as_attachment=True)


@role_required(UserRole.CLIENT)
@require_POST
def delete_draft_order(request, order_number):
    order = _get_accessible_order(request, order_number)
    if order.client_id != request.user.pk or order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING}:
        raise PermissionDenied("This order cannot be deleted.")
    if order.payment_status != Order.PaymentStatus.PENDING:
        raise PermissionDenied("Paid orders must be cancelled through support.")
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update().for_client(request.user), pk=order.pk)
        if order.status not in {Order.Status.DRAFT, Order.Status.PAYMENT_PENDING} or order.payment_status != Order.PaymentStatus.PENDING:
            raise PermissionDenied("This order can no longer be deleted.")
        if order.payments.exists() or order.payment_claims.exists():
            messages.info(request, "A payment record exists for this order. Use the cancellation flow so the financial history is retained.")
            return redirect("orders:detail", order_number=order.order_number)
        order_number_value = order.order_number
        order.delete()
    log_event(request, "order.deleted", None, {"order_number": order_number_value})
    messages.success(request, "Order deleted.")
    return redirect("orders:list")


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def admin_delete_order(request, order_number):
    """Delete one order and only its related payment ledger records.

    Customer reviews use SET_NULL for their order relation, so a review remains
    published with its original content and rating after its order is removed.
    """

    from content.models import Review
    from payments.models import Payment, PaymentRefund, WriterPayout

    if request.method == "GET":
        order = get_object_or_404(
            Order.objects.select_related("client", "course_level"),
            order_number=order_number,
        )
        payments = Payment.objects.filter(order_id=order.pk)
        attachment_names = list(
            OrderAttachment.objects.filter(order_id=order.pk)
            .exclude(file="")
            .values_list("file", flat=True)
            .distinct()
        )
        return render(
            request,
            "orders/admin_order_delete.html",
            {
                "order": order,
                "attachment_count": len(attachment_names),
                "payment_count": payments.count(),
                "refund_count": PaymentRefund.objects.filter(payment__order_id=order.pk).count(),
                "payout_count": WriterPayout.objects.filter(order_id=order.pk).count(),
                "customer_review_retained": Review.objects.filter(order_id=order.pk).exists(),
            },
        )

    file_delete_failures = []
    shared_file_names = set()
    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update(),
            order_number=order_number,
        )
        order_id = order.pk
        order_number_value = order.order_number or str(order.pk)
        retained_review = Review.objects.filter(order_id=order_id).exists()
        attachment_field = OrderAttachment._meta.get_field("file")
        attachment_names = list(
            OrderAttachment.objects.filter(order_id=order_id)
            .exclude(file="")
            .values_list("file", flat=True)
            .distinct()
        )
        file_names_to_delete = []
        for file_name in attachment_names:
            if OrderAttachment.objects.filter(file=file_name).exclude(order_id=order_id).exists():
                shared_file_names.add(file_name)
            else:
                file_names_to_delete.append(file_name)

        payment_ids = list(
            Payment.objects.filter(order_id=order_id).values_list("pk", flat=True)
        )
        refunds_deleted, _ = PaymentRefund.objects.filter(payment_id__in=payment_ids).delete()
        payments_deleted, _ = Payment.objects.filter(pk__in=payment_ids).delete()
        payouts_deleted, _ = WriterPayout.objects.filter(order_id=order_id).delete()

        log_event(
            request,
            "order.admin_deleted",
            order,
            {
                "order_number": order_number_value,
                "payment_records_deleted": payments_deleted,
                "refund_records_deleted": refunds_deleted,
                "writer_payout_records_deleted": payouts_deleted,
                "customer_review_retained": retained_review,
                "stored_files_queued_for_deletion": len(file_names_to_delete),
                "stored_files_shared_with_other_orders": len(shared_file_names),
            },
        )
        order.delete()
        for file_name in file_names_to_delete:
            transaction.on_commit(
                lambda storage=attachment_field.storage, name=file_name, deleted_order_id=order_id: (
                    _delete_order_attachment_from_storage(
                        storage,
                        name,
                        deleted_order_id,
                        file_delete_failures,
                        shared_file_names,
                    )
                )
            )

    if file_delete_failures:
        messages.error(
            request,
            f"Order {order_number_value} and its ledger records were deleted, but "
            f"{len(file_delete_failures)} attached file(s) could not be removed from storage. Check the server log and remove them manually.",
        )
    else:
        messages.success(
            request,
            f"Order {order_number_value}, its related payment ledger records, and "
            f"{len(file_names_to_delete)} attached file(s) were deleted."
            + (" Its customer review was retained." if retained_review else ""),
        )
    if shared_file_names:
        messages.warning(
            request,
            f"{len(shared_file_names)} stored file(s) were kept because another order still references them.",
        )
    return redirect("orders:list")


def quote_calculator(request):
    """Public, non-persistent price preview. Order creation still requires login."""
    word_count = request.GET.get("word_count")
    pricing = PricingConfiguration.current()
    currency = str(request.GET.get("currency") or Order.Currency.GBP).upper()
    if currency not in Order.Currency.values:
        currency = Order.Currency.GBP
        quote_error = "Choose GBP, EUR, or USD."
    else:
        quote_error = ""
    context = {
        "canonical_url": public_absolute_url(reverse("orders:quote")),
        "pricing": pricing,
        "currency": currency,
        "order_currency_choices": Order.Currency.choices,
        "currency_rates": pricing.currency_rates(0),
        "price_per_page": pricing.price_for(currency),
        "quote_rate_display": format_currency(pricing.price_for(currency), currency),
        "quote_total_display": format_currency(0, currency),
    }
    if quote_error:
        context["quote_error"] = quote_error
    if word_count:
        try:
            word_count_int = int(word_count)
            context["page_count"], context["total_price"] = Order.calculate_pricing(
                word_count_int,
                pricing.words_per_page,
                pricing.price_for(currency),
            )
            context["currency_rates"] = pricing.currency_rates(context["page_count"])
            context["quote_total_display"] = format_currency(context["total_price"], currency)
        except (TypeError, ValueError):
            context["quote_error"] = "Enter a positive whole-word count."
    return render(request, "orders/quote_calculator.html", context)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def pricing_settings(request):
    pricing = PricingConfiguration.current()
    form = PricingConfigurationForm(request.POST or None, instance=pricing)
    if request.method == "POST" and form.is_valid():
        pricing = form.save(commit=False)
        pricing.updated_by = request.user
        pricing.save()
        log_event(
            request,
            "pricing.updated",
            pricing,
            {
                "words_per_page": pricing.words_per_page,
                "gbp_price_per_page": str(pricing.gbp_price_per_page),
                "eur_price_per_page": str(pricing.eur_price_per_page),
                "usd_price_per_page": str(pricing.usd_price_per_page),
            },
        )
        messages.success(request, "Pricing settings updated. Existing orders keep their recorded price snapshots.")
        return redirect("orders:pricing_settings")
    return render(request, "orders/pricing_settings.html", {"form": form, "pricing": pricing})
