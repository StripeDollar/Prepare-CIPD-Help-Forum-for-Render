"""Side effects for in-app communications.

Order emails include event details and, for file events, original filenames
and upload times. Recipients must authenticate to preview or download files.
"""

from __future__ import annotations

from datetime import timedelta
import hashlib
import logging
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserRole
from config.seo import public_absolute_url
from orders.models import Order, OrderAttachment, OrderBid, format_currency

from .models import AppNotification, Message, OrderLifecycleEmailDelivery, OrderPlacementEmailDelivery


logger = logging.getLogger(__name__)


def _order_summary(order: Order) -> str:
    """Build a clear operational summary for an order placement notice."""

    deadline = timezone.localtime(order.deadline).strftime("%d %b %Y, %H:%M %Z")
    course = order.course_level.display_name
    return (
        f"Order: {order.order_number}\n"
        f"Learner: {order.client.full_name or order.client.email}\n"
        f"Course: {course}\n"
        f"Unit: {order.unit_display}\n"
        f"Assignment: {order.assignment_title}\n"
        f"Word count: {order.word_count}\n"
        f"Deadline: {deadline}\n"
        f"Estimate: {order.display_total}\n"
        f"Order status: {order.get_status_display()}\n"
        f"Payment status: {order.get_payment_status_display()}"
    )


def _wants_order_email(user) -> bool:
    """Respect the account's email-notification preference when available."""

    try:
        return user.profile.notification_email
    except ObjectDoesNotExist:
        # Legacy accounts without a profile should not silently lose an
        # important transactional confirmation.
        return True


def _send_order_email(subject: str, body: str, recipient: str) -> bool:
    """Best-effort transactional delivery that never blocks an order action."""

    try:
        return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True) == 1
    except Exception:
        logger.warning("Unable to send transactional order notification.", exc_info=True)
        return False


def _event_key(prefix: str, occurred_at, *, suffix: str = "") -> str:
    """Return a stable, compact idempotency key for one lifecycle event."""

    stamp = occurred_at.strftime("%Y%m%dT%H%M%S%f%z") if occurred_at else "unknown"
    return f"{prefix}-{stamp}{('-' + suffix) if suffix else ''}"


def _event_snapshot_matches(
    *,
    actual_at,
    actual_event_key: str,
    expected_at=None,
    expected_event_key: str | None = None,
) -> bool:
    """Check that a deferred callback still represents the current event."""

    if expected_at is not None and actual_at != expected_at:
        return False
    return expected_event_key is None or actual_event_key == expected_event_key


def _lifecycle_order(order: Order, *, lock=False) -> Order:
    """Reload an order and optionally retain its row lock for an event send."""

    queryset = Order.objects.select_related(
        "client",
        "client__profile",
        "assigned_writer",
        "assigned_writer__profile",
        "course_level",
        "unit",
    )
    if lock:
        # ``assigned_writer`` and ``unit`` are optional relationships, so
        # ``select_related`` uses outer joins for them. PostgreSQL cannot lock
        # the nullable side of those joins. The lifecycle guard only needs to
        # serialize changes to the order itself.
        queryset = queryset.select_for_update(of=("self",))
    return queryset.get(pk=order.pk)


def _due_timing(order: Order) -> tuple[str, str]:
    """Return a human due-time phrase and precise local deadline.

    Used in messages to the writer, so it uses the writer's own deadline.
    """

    from orders.deadlines import writer_due

    due = writer_due(order)
    now = timezone.now()
    seconds_remaining = (due - now).total_seconds()
    if seconds_remaining <= 0:
        due_phrase = "is overdue"
    else:
        days_remaining = max(1, int((seconds_remaining + 86399) // 86400))
        unit = "day" if days_remaining == 1 else "days"
        due_phrase = f"is due in {days_remaining} {unit}"
    deadline = timezone.localtime(due).strftime("%d %b %Y, %H:%M %Z")
    return due_phrase, deadline


def _format_remaining_time(seconds_remaining: float) -> str:
    seconds = max(0, int(seconds_remaining))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes and len(parts) < 2:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if not parts:
        parts.append(f"{seconds} second{'s' if seconds != 1 else ''}")
    return " and ".join(parts[:2])


def _uploaded_attachment_details(attachments, *, limit: int) -> str:
    rows = []
    for attachment in attachments[:limit]:
        filename = "".join(
            character if character.isprintable() and character not in "\r\n" else " "
            for character in attachment.original_filename
        )
        filename = " ".join(filename.split()) or "Attachment"
        uploaded_at = timezone.localtime(attachment.created_at).strftime("%d %b %Y, %H:%M %Z")
        rows.append(f"- {filename} | Uploaded {uploaded_at}")
    omitted = len(attachments) - len(rows)
    if omitted:
        rows.append(f"- {omitted} more file{'s' if omitted != 1 else ''}; see the order workspace for details")
    return "\n".join(rows)


def _assignment_message_details(order: Order) -> str:
    """Build the detailed, non-sensitive assignment summary for a writer."""

    due_phrase, deadline = _due_timing(order)
    writer_payout = (
        f"{format_currency(order.writer_total, 'GBP')} (writer payout)"
        if order.writer_total is not None
        else "To be confirmed by Support Department"
    )
    return (
        "A new message has been sent to you.\n\n"
        f"You have been assigned order {order.order_number}, which {due_phrase}.\n"
        "Please complete the work by the deadline.\n\n"
        "Message details\n"
        "From: Support Department\n"
        "Subject: New Order Assignment\n"
        f"Order ID: {order.order_number}\n"
        f"Priority: {order.get_priority_display()}\n"
        f"Your deadline: {deadline}\n"
        f"Word count: {order.word_count}\n"
        f"Writer payout: {writer_payout}\n\n"
        f"Message: You have been assigned to do order {order.order_number}."
    )


def lifecycle_email_claim_timeout() -> timedelta:
    """Return the maximum age of an in-progress lifecycle email claim.

    The default is deliberately longer than a normal email-provider request.
    It prevents duplicate sends during ordinary concurrent requests while
    allowing a deployment or worker crash to recover automatically.
    """

    try:
        seconds = int(getattr(settings, "ORDER_LIFECYCLE_EMAIL_CLAIM_TTL_SECONDS", 600))
    except (TypeError, ValueError):
        seconds = 600
    return timedelta(seconds=max(1, seconds))


def _get_or_create_lifecycle_delivery(
    *,
    order: Order,
    recipient: str,
    kind: str,
    event_key: str,
    subject: str,
    body: str,
) -> OrderLifecycleEmailDelivery:
    """Create one delivery record, tolerating a concurrent first request."""

    lookup = {
        "order": order,
        "recipient": recipient,
        "kind": kind,
        "event_key": event_key,
    }
    try:
        delivery, _ = OrderLifecycleEmailDelivery.objects.get_or_create(
            **lookup,
            defaults={"subject": subject, "body": body},
        )
        return delivery
    except IntegrityError:
        # Another transaction won the unique-key race.  Its stored copy is
        # the canonical event email and remains safe to retry.
        return OrderLifecycleEmailDelivery.objects.get(**lookup)


def _claim_lifecycle_delivery(delivery_id: int) -> tuple[OrderLifecycleEmailDelivery, str] | None:
    """Atomically reserve one unsent lifecycle delivery for this worker."""

    now = timezone.now()
    expires_before = now - lifecycle_email_claim_timeout()
    with transaction.atomic():
        delivery = OrderLifecycleEmailDelivery.objects.select_for_update().get(pk=delivery_id)
        if delivery.sent_at is not None:
            return None
        if delivery.send_claimed_at is not None and delivery.send_claimed_at > expires_before:
            return None

        claim_token = uuid.uuid4().hex
        delivery.attempts += 1
        delivery.last_attempt_at = now
        delivery.send_claimed_at = now
        delivery.send_claim_token = claim_token
        delivery.save(
            update_fields=[
                "attempts",
                "last_attempt_at",
                "send_claimed_at",
                "send_claim_token",
            ]
        )
    return delivery, claim_token


def _finish_lifecycle_delivery(delivery_id: int, claim_token: str, *, delivered: bool) -> bool:
    """Record a completed send attempt only when this worker owns the claim."""

    now = timezone.now()
    with transaction.atomic():
        delivery = OrderLifecycleEmailDelivery.objects.select_for_update().get(pk=delivery_id)
        if delivery.sent_at is not None or delivery.send_claim_token != claim_token:
            return False

        if delivered:
            delivery.sent_at = now
        delivery.send_claimed_at = None
        delivery.send_claim_token = ""
        delivery.save(update_fields=["sent_at", "send_claimed_at", "send_claim_token"])
    return delivered


def _deliver_lifecycle_email(
    *,
    order: Order,
    recipient: str,
    kind: str,
    event_key: str,
    subject: str,
    body: str,
) -> bool:
    """Deliver one event-specific email without duplicating a prior success.

    Email providers cannot offer a fully transactional handoff to our
    database.  This durable claim gives normal concurrent requests exactly
    one sender, and safely exposes an unfinished claim for a later retry if
    the worker stops before recording its result.
    """

    delivery = _get_or_create_lifecycle_delivery(
        order=order,
        recipient=recipient,
        kind=kind,
        event_key=event_key,
        subject=subject,
        body=body,
    )
    claim = _claim_lifecycle_delivery(delivery.pk)
    if claim is None:
        return False

    claimed_delivery, claim_token = claim
    delivered = _send_order_email(claimed_delivery.subject, claimed_delivery.body, recipient)
    finalized = _finish_lifecycle_delivery(claimed_delivery.pk, claim_token, delivered=delivered)
    if not delivered:
        logger.warning(
            "Order lifecycle email delivery needs a retry.",
            extra={"order_id": order.pk, "kind": kind},
        )
    return finalized


def retry_order_lifecycle_email_delivery(delivery_id: int) -> bool:
    """Retry one persisted lifecycle email delivery if it is still unsent."""

    delivery = (
        OrderLifecycleEmailDelivery.objects.select_related("order")
        .filter(pk=delivery_id, sent_at__isnull=True)
        .first()
    )
    if delivery is None:
        return False
    return _deliver_lifecycle_email(
        order=delivery.order,
        recipient=delivery.recipient,
        kind=delivery.kind,
        event_key=delivery.event_key,
        subject=delivery.subject,
        body=delivery.body,
    )


def _notify_order_recipient(
    *,
    order: Order,
    recipient,
    kind: str,
    event_key: str,
    title: str,
    notification_body: str,
    email_subject: str,
    email_body: str,
    order_url: str,
    link: str | None = None,
    email_url: str | None = None,
) -> dict[str, int]:
    """Create an in-app notice and, when enabled, its event-safe email."""

    notice, created = AppNotification.objects.get_or_create(
        recipient=recipient,
        order=order,
        kind=kind,
        event_key=event_key,
        defaults={
            "title": title,
            "body": notification_body,
            "link": link or reverse("orders:detail", kwargs={"order_number": order.order_number}),
        },
    )
    # A legacy record may pre-date the link or copy improvements.  Never
    # overwrite a recipient's read state while processing a repeat request.
    del notice
    emails_sent = 0
    if _wants_order_email(recipient):
        emails_sent = int(
            _deliver_lifecycle_email(
                order=order,
                recipient=recipient.email,
                kind=kind,
                event_key=event_key,
                subject=email_subject,
                body=f"{email_body}\n\nView this update securely: {email_url or order_url}",
            )
        )
    return {"notifications_created": int(created), "emails_sent": emails_sent}


def _combine_delivery_counts(*results: dict[str, int]) -> dict[str, int]:
    return {
        "notifications_created": sum(result["notifications_created"] for result in results),
        "emails_sent": sum(result["emails_sent"] for result in results),
    }


@transaction.atomic
def notify_order_assigned(
    order: Order,
    *,
    order_url: str,
    previous_writer_id: int | None = None,
    notification_url: str | None = None,
    expected_writer_id: int | None = None,
    expected_assigned_at=None,
    expected_event_key: str | None = None,
    expected_status: str | None = None,
) -> dict[str, int]:
    """Notify assignment recipients when the expected event is still current."""

    # Lock the event source while checking its deferred snapshot and creating
    # recipient records. A competing transition is then ordered either before
    # this guard (which suppresses it) or after this coherent event.
    order = _lifecycle_order(order, lock=True)
    if not order.assigned_writer_id:
        return {"notifications_created": 0, "emails_sent": 0}

    event_key = _event_key(
        "assignment",
        order.assigned_at,
        suffix=f"writer-{order.assigned_writer_id}",
    )
    if (
        (expected_writer_id is not None and order.assigned_writer_id != expected_writer_id)
        or (expected_status is not None and order.status != expected_status)
        or not _event_snapshot_matches(
            actual_at=order.assigned_at,
            actual_event_key=event_key,
            expected_at=expected_assigned_at,
            expected_event_key=expected_event_key,
        )
    ):
        return {"notifications_created": 0, "emails_sent": 0}
    is_reassignment = bool(previous_writer_id and previous_writer_id != order.assigned_writer_id)
    writer_details = _assignment_message_details(order)
    bid_approved = OrderBid.objects.filter(
        order=order, writer_id=order.assigned_writer_id, status=OrderBid.Status.SELECTED
    ).exists()
    if bid_approved:
        writer_title = f"Your bid for order {order.order_number} was approved"
        writer_body = (
            "The administrator approved your bid and assigned the order to you. "
            f"Open the order and press Start work to begin. The order {_due_timing(order)[0]}."
        )
        writer_details = (
            f"Good news: your bid for order {order.order_number} was approved.\n"
            "Open the order and press Start work to accept it and begin.\n\n" + writer_details
        )
    else:
        writer_title = f"New order assignment: {order.order_number}"
        writer_body = (
            f"You have been assigned this {order.get_priority_display().lower()} priority order. "
            f"{_due_timing(order)[0].capitalize()}."
        )
    results = [
        _notify_order_recipient(
            order=order,
            recipient=order.assigned_writer,
            kind=AppNotification.Kind.BID_APPROVED if bid_approved else AppNotification.Kind.ORDER_ASSIGNED,
            event_key=event_key,
            title=writer_title,
            notification_body=writer_body,
            email_subject=writer_title,
            email_body=writer_details,
            order_url=order_url,
        ),
    ]

    if is_reassignment:
        User = get_user_model()
        previous_writer = User.objects.filter(pk=previous_writer_id).select_related("profile").first()
        if previous_writer is not None:
            results.append(
                _notify_order_recipient(
                    order=order,
                    recipient=previous_writer,
                    kind=AppNotification.Kind.ORDER_REASSIGNED,
                    event_key=event_key,
                    title=f"Order {order.order_number} has been reassigned",
                    notification_body="This order is no longer assigned to you. No further work is required.",
                    email_subject=f"Order {order.order_number} has been reassigned",
                    email_body=(
                        f"Order {order.order_number} has been reassigned to another writer. "
                        "No further work is required from you."
                    ),
                    order_url=order_url,
                    link=reverse("communications:notifications"),
                    email_url=notification_url,
                )
            )

    client_kind = AppNotification.Kind.ORDER_REASSIGNED if is_reassignment else AppNotification.Kind.ORDER_ASSIGNED
    client_title = (
        f"Order {order.order_number} has been reassigned"
        if is_reassignment
        else f"A writer has been assigned to order {order.order_number}"
    )
    client_message = (
        "Your order has been reassigned to another writer and work will continue."
        if is_reassignment
        else "A writer has been allocated to your order and it is now being worked on."
    )
    results.append(
        _notify_order_recipient(
            order=order,
            recipient=order.client,
            kind=client_kind,
            event_key=event_key,
            title=client_title,
            notification_body=client_message,
            email_subject=client_title,
            email_body=(
                f"{client_message}\n\n{_order_summary(order)}"
            ),
            order_url=order_url,
        )
    )
    return _combine_delivery_counts(*results)


@transaction.atomic
def notify_order_cancelled(
    order: Order,
    *,
    order_url: str,
    cancelled_by_client: bool = False,
    expected_cancelled_at=None,
    expected_event_key: str | None = None,
    expected_status: str | None = None,
) -> dict[str, int]:
    """Notify cancellation recipients when the expected event is still current."""

    order = _lifecycle_order(order, lock=True)
    event_key = _event_key("cancellation", order.cancelled_at)
    if (
        (expected_status is not None and order.status != expected_status)
        or not _event_snapshot_matches(
            actual_at=order.cancelled_at,
            actual_event_key=event_key,
            expected_at=expected_cancelled_at,
            expected_event_key=expected_event_key,
        )
    ):
        return {"notifications_created": 0, "emails_sent": 0}
    reason = (order.cancellation_reason or "No reason was recorded.").strip()
    short_reason = reason[:800]
    if cancelled_by_client:
        client_title = f"You cancelled order {order.order_number}"
        client_body = "Your cancellation has been recorded. Support will review any eligible refund separately."
        client_kind = AppNotification.Kind.ORDER_CLIENT_CANCELLED
        client_email_body = f"{client_body}\n\nReason recorded: {reason}\n\n{_order_summary(order)}"
    else:
        client_title = f"Order {order.order_number} has been cancelled"
        client_body = "This order has been cancelled. Review the recorded reason and contact support if you need help."
        client_kind = AppNotification.Kind.ORDER_CANCELLED
        client_email_body = f"{client_body}\n\nReason: {reason}\n\n{_order_summary(order)}"

    results = [
        _notify_order_recipient(
            order=order,
            recipient=order.client,
            kind=client_kind,
            event_key=event_key,
            title=client_title,
            notification_body=f"{client_body} Reason: {short_reason}",
            email_subject=client_title,
            email_body=client_email_body,
            order_url=order_url,
        )
    ]
    if not cancelled_by_client and order.assigned_writer_id:
        writer_title = f"Order {order.order_number} has been cancelled"
        results.append(
            _notify_order_recipient(
                order=order,
                recipient=order.assigned_writer,
                kind=AppNotification.Kind.ORDER_CANCELLED,
                event_key=event_key,
                title=writer_title,
                notification_body="This assigned order has been cancelled. No further work is required.",
                email_subject=writer_title,
                email_body=(
                    f"Order {order.order_number}, which was assigned to you, has been cancelled.\n\n"
                    f"Reason: {reason}\n\nNo further work is required."
                ),
                order_url=order_url,
            )
        )
    return _combine_delivery_counts(*results)


@transaction.atomic
def notify_order_delivered(
    order: Order,
    *,
    order_url: str,
    submission_id: int | None = None,
    expected_completed_at=None,
    expected_event_key: str | None = None,
    expected_status: str | None = None,
) -> dict[str, int]:
    """Tell the client about the expected completed-work delivery event."""

    order = _lifecycle_order(order, lock=True)
    event_key = _event_key("delivery", order.completed_at, suffix=f"submission-{submission_id or 'none'}")
    if (
        (expected_status is not None and order.status != expected_status)
        or not _event_snapshot_matches(
            actual_at=order.completed_at,
            actual_event_key=event_key,
            expected_at=expected_completed_at,
            expected_event_key=expected_event_key,
        )
    ):
        return {"notifications_created": 0, "emails_sent": 0}
    title = f"Completed work is available for order {order.order_number}"
    delivered_attachments = []
    if submission_id is not None:
        delivered_attachments = list(
            OrderAttachment.objects.filter(
                order=order,
                submission_id=submission_id,
                kind__in=[OrderAttachment.AttachmentKind.COMPLETED_WORK, OrderAttachment.AttachmentKind.REVISION],
            ).order_by("created_at", "pk")
        )
    attachment_details = _uploaded_attachment_details(delivered_attachments, limit=6)
    file_summary = f"\n\nSubmitted files:\n{attachment_details}" if attachment_details else ""
    body = "Completed work has been submitted and is now available to preview or download from your order."
    email_attachments = _uploaded_attachment_details(delivered_attachments, limit=30)
    email_file_summary = f"\n\nSubmitted files:\n{email_attachments}" if email_attachments else ""
    return _notify_order_recipient(
        order=order,
        recipient=order.client,
        kind=AppNotification.Kind.ORDER_DELIVERED,
        event_key=event_key,
        title=title,
        notification_body=f"{body}{file_summary}",
        email_subject=title,
        email_body=f"{body}{email_file_summary}\n\n{_order_summary(order)}",
        order_url=order_url,
    )


@transaction.atomic
def notify_client_files_added(
    order: Order,
    *,
    attachment_ids,
    order_url: str,
    expected_writer_id: int | None = None,
    expected_status: str | None = None,
) -> dict[str, int]:
    """Tell the assigned writer that the client added order files.

    The attachment IDs are the durable identity of one client upload batch.
    They make retries idempotent and tie the notice to the saved files.
    """

    normalized_attachment_ids = tuple(sorted({int(attachment_id) for attachment_id in attachment_ids}))
    if not normalized_attachment_ids:
        return {"notifications_created": 0, "emails_sent": 0}

    order = _lifecycle_order(order, lock=True)
    if (
        not order.assigned_writer_id
        or order.status not in {Order.Status.IN_PROGRESS, Order.Status.COMPLETED}
        or (expected_writer_id is not None and order.assigned_writer_id != expected_writer_id)
        or (expected_status is not None and order.status != expected_status)
    ):
        return {"notifications_created": 0, "emails_sent": 0}

    attachments = list(
        OrderAttachment.objects.filter(
            order=order,
            pk__in=normalized_attachment_ids,
            uploaded_by_id=order.client_id,
            kind__in=[
                OrderAttachment.AttachmentKind.CLIENT_BRIEF,
                OrderAttachment.AttachmentKind.SUPPORTING_FILE,
            ],
        ).order_by("created_at", "pk")
    )
    if len(attachments) != len(normalized_attachment_ids):
        return {"notifications_created": 0, "emails_sent": 0}

    attachment_count = len(attachments)
    batch_identity = ",".join(str(attachment_id) for attachment_id in normalized_attachment_ids)
    event_key = f"client-files-{hashlib.sha256(batch_identity.encode('ascii')).hexdigest()[:32]}"
    file_label = "file" if attachment_count == 1 else "files"
    title = f"New client {file_label} for order {order.order_number}"
    notification_body = (
        f"The client added {attachment_count} new {file_label} to this order. "
        "Open the order to securely preview or download them.\n\n"
        f"Uploaded files:\n{_uploaded_attachment_details(attachments, limit=6)}"
    )
    email_body = (
        f"The client added {attachment_count} new {file_label} to order {order.order_number}.\n\n"
        "Uploaded files:\n"
        f"{_uploaded_attachment_details(attachments, limit=30)}\n\n"
        "Sign in to your writer dashboard and open the order to securely review the new files."
    )
    return _notify_order_recipient(
        order=order,
        recipient=order.assigned_writer,
        kind=AppNotification.Kind.CLIENT_FILES_ADDED,
        event_key=event_key,
        title=title,
        notification_body=notification_body,
        email_subject=title,
        email_body=email_body,
        order_url=order_url,
    )


@transaction.atomic
def notify_order_bid_submitted(order: Order, bid) -> dict[str, int]:
    """Create an in-app assignment-queue alert for each active administrator.

    Writer bids are intentionally dashboard-only. They are operational queue
    items, not a client-visible order update and do not require an email.
    """

    with transaction.atomic():
        # Match Order.assign_to's lock order.  If assignment won the race,
        # this waits for it and then observes the settled order and bid rather
        # than adding a stale administrative queue item.
        order = Order.objects.select_for_update().get(pk=order.pk)
        if (
            order.status != Order.Status.AVAILABLE
            or order.payment_status != Order.PaymentStatus.PAID
            or order.assigned_writer_id
        ):
            return {"notifications_created": 0, "emails_sent": 0}
        bid = (
            OrderBid.objects.select_for_update()
            .select_related("writer")
            .filter(pk=bid.pk, order_id=order.pk, status=OrderBid.Status.PENDING)
            .first()
        )
        if bid is None:
            # An administrator may settle a bid immediately after a writer
            # submits it.  Locking and checking its current state avoids
            # adding a stale assignment-queue alert in that race.
            return {"notifications_created": 0, "emails_sent": 0}
        User = get_user_model()
        administrators = (
            User.objects.filter(Q(role=UserRole.ADMIN) | Q(is_superuser=True), is_active=True)
            .distinct()
        )
        event_key = f"bid-{bid.pk}"
        writer_name = bid.writer.full_name or bid.writer.email
        created_count = 0
        assignment_link = reverse("orders:assign", kwargs={"order_number": order.order_number})
        for administrator in administrators:
            _, created = AppNotification.objects.get_or_create(
                recipient=administrator,
                order=order,
                kind=AppNotification.Kind.WRITER_BID,
                event_key=event_key,
                defaults={
                    "title": f"New writer bid for order {order.order_number}",
                    "body": f"{writer_name} submitted a bid. Review the writer and assign the order when ready.",
                    "link": assignment_link,
                },
            )
            created_count += int(created)
    return {"notifications_created": created_count, "emails_sent": 0}


def _deliver_order_email(
    *,
    order: Order,
    recipient: str,
    recipient_type: str,
    subject: str,
    body: str,
) -> bool:
    """Attempt an unsent notification email and retain its retry state."""

    delivery, _ = OrderPlacementEmailDelivery.objects.get_or_create(
        order=order,
        recipient=recipient,
        recipient_type=recipient_type,
    )
    if delivery.sent_at is not None:
        return False

    now = timezone.now()
    delivered = _send_order_email(subject, body, recipient)
    delivery.attempts += 1
    delivery.last_attempt_at = now
    if delivered:
        delivery.sent_at = now
    delivery.save(update_fields=["attempts", "last_attempt_at", "sent_at"])
    if not delivered:
        logger.warning(
            "Order placement email delivery needs a retry.",
            extra={"order_id": order.pk, "recipient_type": recipient_type},
        )
    return delivered


def notify_order_placed(order: Order, *, order_url: str) -> dict[str, int]:
    """Create in-app notices and send concise order confirmations.

    The event is idempotent per recipient and order. It is safe for a request
    to retry after a transient email failure without giving users duplicate
    dashboard notices or duplicate emails.
    """

    order = (
        Order.objects.select_related("client", "client__profile", "course_level", "unit")
        .get(pk=order.pk)
    )
    relative_order_url = reverse("orders:detail", kwargs={"order_number": order.order_number})
    summary = _order_summary(order)
    client_title = f"Order {order.order_number} was saved"
    client_body = (
        f"Your order has been saved as a draft while payment is pending.\n\n{summary}\n\n"
        f"Review or continue to payment: {order_url}"
    )
    client_notice, client_created = AppNotification.objects.get_or_create(
        recipient=order.client,
        order=order,
        kind=AppNotification.Kind.ORDER_PLACED,
        defaults={
            "title": client_title,
            "body": "Your order was saved as a draft. Review the quote and complete payment when ready.",
            "link": relative_order_url,
        },
    )
    emails_sent = 0
    if _wants_order_email(order.client):
        emails_sent += int(
            _deliver_order_email(
                order=order,
                recipient=order.client.email,
                recipient_type=OrderPlacementEmailDelivery.RecipientType.CLIENT,
                subject=f"Order {order.order_number} saved",
                body=client_body,
            )
        )

    User = get_user_model()
    administrators = (
        User.objects.filter(Q(role=UserRole.ADMIN) | Q(is_superuser=True), is_active=True)
        .distinct()
        .select_related("profile")
    )
    admin_body = (
        f"A learner has placed an order that is awaiting payment.\n\n{summary}\n\n"
        f"Review the order: {order_url}"
    )
    admin_created_count = 0
    admin_email_recipients: set[str] = set()
    configured_admin_email = getattr(settings, "ADMIN_EMAIL", "").strip()
    if configured_admin_email:
        admin_email_recipients.add(configured_admin_email)
    for administrator in administrators:
        _, created = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=order,
            kind=AppNotification.Kind.ORDER_PLACED,
            defaults={
                "title": f"New order {order.order_number} awaiting payment",
                "body": "A learner placed an order. Review the brief, payment status, and next action.",
                "link": relative_order_url,
            },
        )
        if created:
            admin_created_count += 1
        if _wants_order_email(administrator):
            admin_email_recipients.add(administrator.email)

    for recipient in sorted(admin_email_recipients):
        emails_sent += int(
            _deliver_order_email(
                order=order,
                recipient=recipient,
                recipient_type=OrderPlacementEmailDelivery.RecipientType.ADMIN,
                subject=f"New order {order.order_number} awaiting payment",
                body=admin_body,
            )
        )

    return {
        "client_notification_created": int(client_created),
        "admin_notifications_created": admin_created_count,
        "notifications_created": int(client_created) + admin_created_count,
        "emails_sent": emails_sent,
    }


def notify_message_recipients(message: Message, *, dashboard_url: str) -> None:
    """Send opt-in email notices to everyone except the message sender.

    Notification delivery is intentionally best-effort.  A mail backend outage
    must never prevent an already-valid in-app message from being sent.
    """

    recipients = message.conversation.participants.exclude(pk=message.sender_id).select_related("profile")
    for recipient in recipients:
        try:
            profile = recipient.profile
        except ObjectDoesNotExist:
            # Profiles are normally created by a signal, but do not make a
            # missing legacy profile block the message workflow.
            continue

        if not (profile.notification_email and profile.notification_messages):
            continue

        try:
            send_mail(
                "New CIPD Help Forum message available",
                (
                    "A new message is available in your CIPD Help Forum account.\n\n"
                    "Sign in to view it securely:\n"
                    f"{dashboard_url}\n\n"
                    "For your privacy, this email does not include message contents or attachments."
                ),
                settings.DEFAULT_FROM_EMAIL,
                [recipient.email],
                fail_silently=True,
            )
        except Exception:
            # Do not include message content, attachment names, or email
            # addresses in logs.
            logger.warning(
                "Unable to send message availability notification.",
                extra={"message_id": message.pk, "recipient_id": recipient.pk},
                exc_info=True,
            )


def notify_client_review_submitted(review) -> dict[str, int]:
    """Tell the writer (and administrators) that a learner reviewed an order.

    The writer's notice invites them to rate the learner back. Administrators
    are told so they can check the published review against the review policy.
    """

    order = review.order
    if order is None:
        return {"notifications_created": 0, "emails_sent": 0}
    rate_link = reverse("content:writer_feedback", kwargs={"order_number": order.order_number})
    event_key = f"review-{review.pk}"
    created_count = 0
    emails_sent = 0
    writer = review.writer if review.writer_id else None
    if writer is not None and writer.is_active:
        _, created = AppNotification.objects.get_or_create(
            recipient=writer,
            order=order,
            kind=AppNotification.Kind.CLIENT_REVIEW,
            event_key=event_key,
            defaults={
                "title": f"Please rate the learner for order {order.order_number}",
                "body": (
                    f"The learner gave your work {review.rating} out of 5 stars. "
                    "Now leave your own rating and feedback for the learner."
                ),
                "link": rate_link,
            },
        )
        created_count += int(created)
        if created and writer.email and _wants_order_email(writer):
            emails_sent += int(
                _send_order_email(
                    f"Please rate the learner for order {order.order_number}",
                    (
                        f"Hello {writer.full_name or writer.email},\n\n"
                        f"The learner has reviewed order {order.order_number} (\"{order.assignment_title}\") "
                        f"and gave your work {review.rating} out of 5 stars.\n\n"
                        "Please leave your own rating and feedback for the learner. It takes a minute and "
                        "cannot be changed afterwards:\n"
                        f"{public_absolute_url(rate_link)}\n"
                    ),
                    writer.email,
                )
            )
    User = get_user_model()
    administrators = User.objects.filter(Q(role=UserRole.ADMIN) | Q(is_superuser=True), is_active=True).distinct()
    admin_link = reverse("content:admin_reviews")
    for administrator in administrators:
        _, created = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=order,
            kind=AppNotification.Kind.CLIENT_REVIEW,
            event_key=event_key,
            defaults={
                "title": f"New {review.rating}-star review published for order {order.order_number}",
                "body": "A learner review is now live on the website. No approval is needed; you can edit, hide or remove it if it breaks the review policy.",
                "link": admin_link,
            },
        )
        created_count += int(created)
    return {"notifications_created": created_count, "emails_sent": emails_sent}


def notify_writer_feedback_submitted(feedback) -> dict[str, int]:
    """Tell the learner that their writer has rated them back."""

    order = feedback.order
    if order is None or not feedback.client_id:
        return {"notifications_created": 0, "emails_sent": 0}
    _, created = AppNotification.objects.get_or_create(
        recipient_id=feedback.client_id,
        order=order,
        kind=AppNotification.Kind.WRITER_FEEDBACK,
        event_key=f"writer-feedback-{feedback.pk}",
        defaults={
            "title": f"Your writer left feedback for order {order.order_number}",
            "body": "Thank you for your review. Your writer has rated the order experience too.",
            "link": reverse("orders:detail", kwargs={"order_number": order.order_number}) + "#order-reviews",
        },
    )
    return {"notifications_created": int(created), "emails_sent": 0}


def _active_administrators():
    User = get_user_model()
    return User.objects.filter(Q(role=UserRole.ADMIN) | Q(is_superuser=True), is_active=True).distinct()


def notify_payment_confirmed(payment) -> dict[str, int]:
    """In-app notices for the learner and administrators after a verified payment."""

    order = payment.order
    created = 0
    payment_link = reverse("payments:detail", kwargs={"payment_id": payment.pk})
    _, made = AppNotification.objects.get_or_create(
        recipient=payment.client,
        order=order,
        kind=AppNotification.Kind.PAYMENT_CONFIRMED,
        event_key=f"payment-{payment.pk}",
        defaults={
            "title": f"Payment received for {order.order_number}",
            "body": (
                f"We received {payment.display_amount}. Receipt {payment.receipt_number} is ready to download."
                if not payment.attention_reason
                else f"We received {payment.display_amount}. Our team is reviewing it and will contact you."
            ),
            "link": payment_link,
        },
    )
    created += int(made)
    for administrator in _active_administrators():
        _, made = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=order,
            kind=AppNotification.Kind.PAYMENT_CONFIRMED,
            event_key=f"payment-{payment.pk}",
            defaults={
                "title": f"Payment {payment.display_amount} received for {order.order_number}",
                "body": (
                    "The order is paid and ready to be offered to writers."
                    if not payment.attention_reason
                    else payment.attention_reason
                ),
                "link": payment_link if payment.attention_reason else reverse("orders:detail", kwargs={"order_number": order.order_number}),
            },
        )
        created += int(made)
    return {"notifications_created": created}


def notify_payment_needs_review(payment) -> dict[str, int]:
    """Alert administrators to verified money that could not be applied automatically."""

    created = 0
    link = reverse("payments:detail", kwargs={"payment_id": payment.pk})
    for administrator in _active_administrators():
        _, made = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=payment.order,
            kind=AppNotification.Kind.PAYMENT_NEEDS_REVIEW,
            event_key=f"payment-review-{payment.pk}",
            defaults={
                "title": f"Payment needs review: {payment.order.order_number}",
                "body": payment.attention_reason or "A verified payment needs administrator review.",
                "link": link,
            },
        )
        created += int(made)
    configured_admin_email = getattr(settings, "ADMIN_EMAIL", "").strip()
    if configured_admin_email:
        send_mail(
            f"Action needed: payment {payment.receipt_number or payment.pk} for {payment.order.order_number}",
            f"{payment.attention_reason}\n\nAmount: {payment.display_amount}\nProvider reference: {payment.provider_reference}",
            settings.DEFAULT_FROM_EMAIL,
            [configured_admin_email],
            fail_silently=True,
        )
    return {"notifications_created": created}


def notify_payout_updated(payout) -> dict[str, int]:
    """Tell a writer when their payout is paid or placed on hold."""

    if payout.status == payout.Status.PAID:
        title = f"Payout sent for {payout.order.order_number}"
        body = f"{format_currency(payout.amount, payout.currency)} was paid. Reference {payout.payout_reference}."
    elif payout.status == payout.Status.ON_HOLD:
        title = f"Payout on hold for {payout.order.order_number}"
        body = payout.hold_reason or "An administrator placed this payout on hold."
    else:
        title = f"Payout pending for {payout.order.order_number}"
        body = f"{format_currency(payout.amount, payout.currency)} is waiting to be paid."
    _, made = AppNotification.objects.get_or_create(
        recipient=payout.writer,
        order=payout.order,
        kind=AppNotification.Kind.PAYOUT_UPDATED,
        event_key=f"payout-{payout.pk}-{payout.status}-{int(payout.updated_at.timestamp())}",
        defaults={"title": title, "body": body, "link": reverse("payments:writer_payout_history")},
    )
    return {"notifications_created": int(made)}


def notify_refund_after_payout(payout) -> dict[str, int]:
    """A learner was refunded after the writer had already been paid."""

    created = 0
    for administrator in _active_administrators():
        _, made = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=payout.order,
            kind=AppNotification.Kind.PAYMENT_NEEDS_REVIEW,
            event_key=f"refund-after-payout-{payout.pk}-{timezone.now():%Y%m%d%H%M%S}",
            defaults={
                "title": f"Refund after writer payout: {payout.order.order_number}",
                "body": "A learner refund was recorded after this writer had been paid. Review the payout.",
                "link": reverse("payments:writer_payout_manage", kwargs={"payout_id": payout.pk}),
            },
        )
        created += int(made)
    return {"notifications_created": created}


def notify_payment_notice_submitted(claim) -> dict[str, int]:
    """Ask administrators to verify a payment the learner made outside the website."""

    order = claim.order
    link = reverse("payments:payment_notice_detail", kwargs={"claim_id": claim.pk})
    created = 0
    for administrator in _active_administrators():
        _, made = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=order,
            kind=AppNotification.Kind.PAYMENT_NOTICE,
            event_key=f"payment-notice-{claim.pk}",
            defaults={
                "title": f"Verify an outside payment for {order.order_number}",
                "body": (
                    f"{claim.payer_name} reports paying {claim.display_amount} by "
                    f"{claim.get_method_display().lower()}, reference {claim.transaction_reference}. "
                    "Find it in the account before confirming."
                ),
                "link": link,
            },
        )
        created += int(made)
    configured_admin_email = getattr(settings, "ADMIN_EMAIL", "").strip()
    if configured_admin_email:
        send_mail(
            f"Verify payment for {order.order_number}: {claim.display_amount}",
            (
                f"A learner reports paying order {order.order_number} outside the website.\n\n"
                f"Method: {claim.get_method_display()}\n"
                f"Amount: {claim.display_amount} (order price {claim.display_amount_due})\n"
                f"Paid on: {claim.paid_on:%d %b %Y}\n"
                f"Payer name: {claim.payer_name}\n"
                f"Reference: {claim.transaction_reference}\n"
                f"Paid to: {claim.paid_to or 'Not given'}\n\n"
                "Check the business account or provider dashboard, then confirm or decline the notice "
                f"in the payments area: {link}"
            ),
            settings.DEFAULT_FROM_EMAIL,
            [configured_admin_email],
            fail_silently=True,
        )
    return {"notifications_created": created}


def notify_payment_notice_rejected(claim) -> dict[str, int]:
    """Tell the learner their outside payment could not be confirmed, and why."""

    order = claim.order
    link = reverse("payments:payment_notice_detail", kwargs={"claim_id": claim.pk})
    _, made = AppNotification.objects.get_or_create(
        recipient=claim.client,
        order=order,
        kind=AppNotification.Kind.PAYMENT_NOTICE,
        event_key=f"payment-notice-{claim.pk}-rejected",
        defaults={
            "title": f"We could not confirm your payment for {order.order_number}",
            "body": claim.review_note,
            "link": link,
        },
    )
    if claim.client.email:
        send_mail(
            f"Payment for {order.order_number} not confirmed yet",
            (
                f"Hello {claim.client.full_name or claim.client.email},\n\n"
                f"We could not confirm the {claim.display_amount} payment you reported for order "
                f"{order.order_number} (reference {claim.transaction_reference}).\n\n"
                f"Reason: {claim.review_note}\n\n"
                "Your order is saved. You can send corrected payment details or pay online from your "
                "order page. Reply to support if you need help."
            ),
            settings.DEFAULT_FROM_EMAIL,
            [claim.client.email],
            fail_silently=True,
        )
    return {"notifications_created": int(made)}


def _notify_administrators(*, kind, event_key: str, title: str, body: str, link: str, order=None) -> int:
    created = 0
    for administrator in _active_administrators():
        _, made = AppNotification.objects.get_or_create(
            recipient=administrator,
            order=order,
            kind=kind,
            event_key=event_key,
            defaults={"title": title[:255], "body": body[:3000], "link": link},
        )
        created += int(made)
    return created


def notify_work_submitted(order: Order, submission) -> dict[str, int]:
    """Ask administrators to check work a writer sent for review."""

    is_revision = submission.kind == "revised"
    created = _notify_administrators(
        kind=AppNotification.Kind.WORK_SUBMITTED,
        order=order,
        event_key=f"submission-{submission.pk}",
        title=(
            f"Revised work ready for review: {order.order_number}"
            if is_revision
            else f"Work ready for review: {order.order_number}"
        ),
        body=(
            f"{order.assigned_writer.full_name if order.assigned_writer_id else 'The writer'} submitted "
            f"{'revised ' if is_revision else ''}work for \"{order.assignment_title}\". "
            "Check it, then approve it for delivery or send it back."
        ),
        link=reverse("orders:detail", kwargs={"order_number": order.order_number}),
    )
    return {"notifications_created": created}


def notify_revision_requested(revision) -> dict[str, int]:
    """Tell administrators and the assigned writer that the client wants changes."""

    order = revision.order
    link = reverse("orders:detail", kwargs={"order_number": order.order_number})
    summary = (revision.details or "").strip()
    body = f"The client asked for changes to \"{order.assignment_title}\"."
    if summary:
        body = f"{body} {summary[:400]}"
    created = _notify_administrators(
        kind=AppNotification.Kind.REVISION_REQUESTED,
        order=order,
        event_key=f"revision-{revision.pk}",
        title=f"Revision requested: {order.order_number}",
        body=body,
        link=link,
    )
    writer = order.assigned_writer if order.assigned_writer_id else None
    if writer is not None and writer.is_active:
        _, made = AppNotification.objects.get_or_create(
            recipient=writer,
            order=order,
            kind=AppNotification.Kind.REVISION_REQUESTED,
            event_key=f"revision-{revision.pk}",
            defaults={"title": f"Revision requested: {order.order_number}", "body": body[:3000], "link": link},
        )
        created += int(made)
    return {"notifications_created": created}


def notify_complaint_submitted(complaint) -> dict[str, int]:
    """Alert administrators to a new client complaint."""

    order_part = f" about {complaint.order.order_number}" if complaint.order_id else ""
    created = _notify_administrators(
        kind=AppNotification.Kind.COMPLAINT_SUBMITTED,
        order=complaint.order if complaint.order_id else None,
        event_key=f"complaint-{complaint.pk}",
        title=f"New complaint {complaint.complaint_number}{order_part}",
        body=f"{complaint.client.full_name or complaint.client.email}: {complaint.subject}",
        link=reverse("communications:complaint_manage", kwargs={"complaint_id": complaint.pk}),
    )
    return {"notifications_created": created}


def notify_complaint_updated(complaint) -> dict[str, int]:
    """Tell the client that their complaint was answered or its status changed."""

    stamp = complaint.updated_at or timezone.now()
    body = f"Status: {complaint.get_status_display()}."
    if complaint.admin_response.strip():
        body = f"{body} {complaint.admin_response.strip()[:600]}"
    _, made = AppNotification.objects.get_or_create(
        recipient=complaint.client,
        order=complaint.order if complaint.order_id else None,
        kind=AppNotification.Kind.COMPLAINT_UPDATED,
        event_key=f"complaint-{complaint.pk}-{int(stamp.timestamp())}",
        defaults={
            "title": f"Update on your complaint {complaint.complaint_number}",
            "body": body[:3000],
            "link": reverse("communications:complaint_list"),
        },
    )
    return {"notifications_created": int(made)}


def notify_writer_application(writer) -> dict[str, int]:
    """Tell administrators a new writer signed up and is waiting for approval."""

    created = _notify_administrators(
        kind=AppNotification.Kind.WRITER_APPLICATION,
        event_key=f"writer-application-{writer.pk}",
        title=f"New writer application: {writer.full_name or writer.email}",
        body="A writer created an account. Check their profile, then approve them once their email is verified.",
        link=reverse("accounts:user_detail", kwargs={"user_id": writer.pk}),
    )
    return {"notifications_created": created}


def notify_bid_not_approved(bid) -> dict[str, int]:
    """Tell a writer their bid was turned down or the order went to someone else."""

    order = bid.order
    stamp = bid.reviewed_at or timezone.now()
    _, made = AppNotification.objects.get_or_create(
        recipient=bid.writer,
        order=order,
        kind=AppNotification.Kind.BID_DECLINED,
        event_key=f"bid-{bid.pk}-declined-{int(stamp.timestamp())}",
        defaults={
            "title": f"Your bid for order {order.order_number} was not approved",
            "body": (
                (f"Reason: {bid.review_note} " if bid.review_note else "The administrator chose another option for this order. ")
                + "Keep an eye on Available orders for new work you can bid on."
            ),
            "link": reverse("orders:my_bids") + "?status=not_selected",
        },
    )
    return {"notifications_created": int(made)}


def notify_bids_settled(order) -> dict[str, int]:
    """After an assignment, tell every writer whose bid on the order was not chosen."""

    created = 0
    for bid in OrderBid.objects.filter(order=order, status=OrderBid.Status.NOT_SELECTED).select_related("writer", "order"):
        if order.assigned_writer_id and bid.writer_id == order.assigned_writer_id:
            continue
        created += notify_bid_not_approved(bid)["notifications_created"]
    return {"notifications_created": created}


def notify_writer_approved(writer) -> dict[str, int]:
    """Tell a writer the administrator approved them for assignments.

    The in-app notice carries a per-approval key, so approving the same writer
    again after a removal is announced again, while a repeated request for one
    approval never sends a second email.
    """

    writer.refresh_from_db()
    if not writer.can_work_on_orders:
        return {"notifications_created": 0, "emails_sent": 0}
    stamp = writer.writer_approved_at or timezone.now()
    available_link = reverse("orders:list") + "?status=available"
    _, created = AppNotification.objects.get_or_create(
        recipient=writer,
        order=None,
        kind=AppNotification.Kind.WRITER_APPROVED,
        event_key=_event_key("writer-approved", stamp, suffix=f"writer-{writer.pk}"),
        defaults={
            "title": "Your writer account is approved",
            "body": (
                "You can now see Available orders, bid for them and accept work. "
                "We will alert you each time a new paid order is ready."
            ),
            "link": available_link,
        },
    )
    emails_sent = 0
    if created and _wants_order_email(writer):
        emails_sent = int(
            _send_order_email(
                "Your CIPD Help Forum writer account is approved",
                (
                    f"Hello {writer.first_name or 'there'},\n\n"
                    "Good news: an administrator has approved your writer account.\n\n"
                    "You can now:\n"
                    "- see Available orders,\n"
                    "- bid for an order or accept it straight away when a writer rate is shown,\n"
                    "- receive alerts when new paid orders are ready.\n\n"
                    f"Open Available orders: {public_absolute_url(available_link)}"
                ),
                writer.email,
            )
        )
    return {"notifications_created": int(created), "emails_sent": emails_sent}


def _eligible_writers():
    User = get_user_model()
    return User.objects.filter(
        role=UserRole.WRITER,
        is_active=True,
        is_email_verified=True,
        is_writer_approved=True,
    ).select_related("profile")


def notify_order_available(order: Order) -> dict[str, int]:
    """Tell every approved writer that a newly paid order is open for work.

    Sent once per order: an order that returns to the queue after a decline is
    already visible to writers and does not trigger a second round. The alert
    never shows the client's price, only the work itself.
    """

    from orders.deadlines import suggest_writer_deadline

    order = Order.objects.select_related("course_level", "unit").get(pk=order.pk)
    if (
        order.status != Order.Status.AVAILABLE
        or order.payment_status != Order.PaymentStatus.PAID
        or order.assigned_writer_id
    ):
        return {"notifications_created": 0, "emails_sent": 0}

    unit = order.unit.name if order.unit_id else (order.manual_unit_name or "").strip()
    level = str(order.course_level) if order.course_level_id else "Course"
    writer_deadline = timezone.localtime(suggest_writer_deadline(order.deadline)).strftime("%d %b %Y, %H:%M %Z")
    summary = f"{level}{' · ' + unit if unit else ''} · {order.word_count} words · {order.get_priority_display()} priority"
    title = f"New order available: {order.order_number}"
    body = f"{summary}. Open it to read the brief and bid, or accept it if a writer rate is shown."
    email_body = (
        f"A new paid order is ready for writers.\n\n"
        f"Order ID: {order.order_number}\n"
        f"Course: {level}\n"
        + (f"Unit: {unit}\n" if unit else "")
        + f"Word count: {order.word_count}\n"
        f"Priority: {order.get_priority_display()}\n"
        f"Time you would have: until {writer_deadline}\n\n"
        "Orders go to the first suitable writer, so open it soon if you are interested."
    )
    order_url = public_absolute_url(reverse("orders:detail", kwargs={"order_number": order.order_number}))
    results = [
        _notify_order_recipient(
            order=order,
            recipient=writer,
            kind=AppNotification.Kind.ORDER_AVAILABLE,
            event_key="available",
            title=title,
            notification_body=body,
            email_subject=title,
            email_body=email_body,
            order_url=order_url,
        )
        for writer in _eligible_writers()
    ]
    return _combine_delivery_counts(*results) if results else {"notifications_created": 0, "emails_sent": 0}


def notify_writer_declined_order(order, writer_id) -> dict[str, int]:
    """Tell administrators an assigned writer turned the order down; it is open again."""

    User = get_user_model()
    writer = User.objects.filter(pk=writer_id).first()
    name = (writer.full_name or writer.email) if writer else "The writer"
    created = _notify_administrators(
        kind=AppNotification.Kind.BID_DECLINED,
        order=order,
        event_key=f"writer-declined-{writer_id}-{int(order.updated_at.timestamp())}",
        title=f"{name} declined order {order.order_number}",
        body="The order is back in Available orders. Approve another bid or assign a different writer.",
        link=reverse("orders:bids") + "?status=pending",
    )
    return {"notifications_created": created}


# --- Deadlines ---------------------------------------------------------------
# Reminders, late alerts, requests for more time and deadline changes.  Each
# notice carries an event key built from the deadline it is about, so it is
# sent once per deadline and again only if that deadline changes.


def _deadline_text(when) -> str:
    return timezone.localtime(when).strftime("%A, %d %B %Y at %H:%M %Z")


def _hashed_key(prefix: str, *parts) -> str:
    identity = ":".join(str(part) for part in parts)
    return f"{prefix}-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}"


def _email_admin_inbox(subject: str, body: str) -> bool:
    configured = getattr(settings, "ADMIN_EMAIL", "").strip()
    if not configured:
        return False
    return _send_order_email(subject, body, configured)


WRITER_WORKING_STATUSES = (Order.Status.ASSIGNED, Order.Status.IN_PROGRESS, Order.Status.REVISION)


def notify_writer_deadline_reminder(
    order: Order,
    *,
    order_url: str,
    window: timedelta,
    next_window: timedelta | None = None,
    expected_writer_id: int | None = None,
    expected_due=None,
    now=None,
) -> dict[str, int]:
    """Remind the writer once when their deadline is within ``window``.

    ``next_window`` is the next smaller reminder; when the time left is
    already inside it, that smaller reminder is sent instead.
    """

    from orders.deadlines import format_duration, writer_due

    empty = {"notifications_created": 0, "emails_sent": 0}
    now = now or timezone.now()
    with transaction.atomic():
        order = _lifecycle_order(order, lock=True)
        due = writer_due(order)
        if (
            order.status not in WRITER_WORKING_STATUSES
            or not order.assigned_writer_id
            or (expected_writer_id is not None and order.assigned_writer_id != expected_writer_id)
            or (expected_due is not None and due != expected_due)
        ):
            return empty
        remaining = due - now
        if remaining <= timedelta(0) or remaining > window:
            return empty
        if next_window is not None and remaining <= next_window:
            return empty
        is_revision = order.status == Order.Status.REVISION
        what = "revision" if is_revision else "deadline"
        title = f"{format_duration(remaining)} left: order {order.order_number}"
        body = (
            f"Your {what} for order {order.order_number} is {_deadline_text(due)}. "
            f"Time left: {format_duration(remaining)}. Submit the work on time, or ask for more time from the order page."
        )
        email_body = (
            f"Your {what} for order {order.order_number} is approaching.\n\n"
            f"Due: {_deadline_text(due)}\n"
            f"Time left when this email was sent: {format_duration(remaining)}\n\n"
            "Please submit the work before the deadline. If you need more time, use Request more time on the order page."
        )
        return _notify_order_recipient(
            order=order,
            recipient=order.assigned_writer,
            kind=AppNotification.Kind.ORDER_DEADLINE_APPROACHING,
            event_key=_hashed_key("deadline", order.assigned_writer_id, due.isoformat(), int(window.total_seconds())),
            title=title,
            notification_body=body,
            email_subject=f"Reminder: order {order.order_number} is due in {format_duration(remaining)}",
            email_body=email_body,
            order_url=order_url,
        )


# Kept for callers of the earlier name.
def notify_order_deadline_approaching(order: Order, *, order_url: str, warning_window: timedelta = timedelta(hours=24),
                                      expected_writer_id=None, expected_deadline=None, now=None) -> dict[str, int]:
    return notify_writer_deadline_reminder(
        order,
        order_url=order_url,
        window=warning_window,
        expected_writer_id=expected_writer_id,
        expected_due=expected_deadline,
        now=now,
    )


def notify_writer_overdue(order: Order, *, order_url: str, expected_writer_id=None, expected_due=None, now=None) -> dict[str, int]:
    """Tell the writer and the administrators once that a writer deadline passed."""

    from orders.deadlines import format_duration, writer_due

    empty = {"notifications_created": 0, "emails_sent": 0}
    now = now or timezone.now()
    with transaction.atomic():
        order = _lifecycle_order(order, lock=True)
        due = writer_due(order)
        if (
            order.status not in WRITER_WORKING_STATUSES
            or not order.assigned_writer_id
            or (expected_writer_id is not None and order.assigned_writer_id != expected_writer_id)
            or (expected_due is not None and due != expected_due)
            or due >= now
        ):
            return empty
        late_by = format_duration(now - due)
        key = _hashed_key("overdue", order.assigned_writer_id, due.isoformat())
        writer_result = _notify_order_recipient(
            order=order,
            recipient=order.assigned_writer,
            kind=AppNotification.Kind.ORDER_OVERDUE,
            event_key=key,
            title=f"Order {order.order_number} is past your deadline",
            notification_body=(
                f"Your deadline was {_deadline_text(due)}. Submit the work now, or ask for more time "
                "from the order page so the administrator can plan."
            ),
            email_subject=f"Order {order.order_number} is past your deadline",
            email_body=(
                f"Order {order.order_number} was due on {_deadline_text(due)} and no work has been submitted yet.\n\n"
                "Please submit the work as soon as possible, or use Request more time on the order page."
            ),
            order_url=order_url,
        )
        writer_name = order.assigned_writer.full_name or order.assigned_writer.email
        admin_created = _notify_administrators(
            kind=AppNotification.Kind.ORDER_OVERDUE,
            order=order,
            event_key=key,
            title=f"Late: order {order.order_number}",
            body=(
                f"{writer_name} has not submitted order {order.order_number}. Their deadline was "
                f"{_deadline_text(due)} ({late_by} ago). Client deadline: {_deadline_text(order.deadline)}. "
                "Contact the writer, extend the deadline, or reassign the order."
            ),
            link=reverse("orders:detail", kwargs={"order_number": order.order_number}),
        )
    emails = writer_result["emails_sent"]
    if admin_created:
        emails += int(
            _email_admin_inbox(
                f"Late order {order.order_number}",
                f"{writer_name} has not submitted order {order.order_number}.\n\n"
                f"Writer deadline: {_deadline_text(due)}\nClient deadline: {_deadline_text(order.deadline)}\n\n"
                f"Open the order: {order_url}",
            )
        )
    return {"notifications_created": writer_result["notifications_created"] + admin_created, "emails_sent": emails}


CLIENT_WAITING_STATUSES = (
    Order.Status.AVAILABLE,
    Order.Status.ASSIGNED,
    Order.Status.IN_PROGRESS,
    Order.Status.AWAITING_REVIEW,
    Order.Status.REVISION,
)


def notify_client_deadline_near(order: Order, *, order_url: str, window: timedelta, now=None) -> dict[str, int]:
    """Warn administrators once when the client deadline is close and the work is not with the client."""

    from orders.deadlines import client_facing_due, format_duration

    now = now or timezone.now()
    order = Order.objects.select_related("assigned_writer").get(pk=order.pk)
    due = client_facing_due(order)
    if (
        order.status not in CLIENT_WAITING_STATUSES
        or order.payment_status == Order.PaymentStatus.PENDING
        or not (now < due <= now + window)
    ):
        return {"notifications_created": 0, "emails_sent": 0}
    stage = {
        Order.Status.AVAILABLE: "no writer is assigned yet",
        Order.Status.ASSIGNED: "the writer has not started yet",
        Order.Status.IN_PROGRESS: "the writer is still working",
        Order.Status.AWAITING_REVIEW: "the work is waiting for your review",
        Order.Status.REVISION: "the revision is still open",
    }[order.status]
    created = _notify_administrators(
        kind=AppNotification.Kind.CLIENT_DEADLINE_NEAR,
        order=order,
        event_key=_hashed_key("client-due", due.isoformat()),
        title=f"Client deadline in {format_duration(due - now)}: order {order.order_number}",
        body=f"The client expects order {order.order_number} by {_deadline_text(due)}, and {stage}.",
        link=reverse("orders:detail", kwargs={"order_number": order.order_number}),
    )
    emails = 0
    if created:
        emails = int(
            _email_admin_inbox(
                f"Client deadline close: order {order.order_number}",
                f"The client expects order {order.order_number} by {_deadline_text(due)}, and {stage}.\n\n"
                f"Open the order: {order_url}",
            )
        )
    return {"notifications_created": created, "emails_sent": emails}


def _order_link(order) -> str:
    return reverse("orders:detail", kwargs={"order_number": order.order_number})


def notify_extension_requested(extension) -> dict[str, int]:
    order = extension.order
    writer = extension.requested_by
    body = (
        f"{writer.full_name or writer.email} asks to move their deadline for order {order.order_number} "
        f"from {_deadline_text(extension.previous_writer_deadline)} to {_deadline_text(extension.requested_deadline)}."
    )
    if extension.needs_client:
        body += f" This passes the client's time, so the client must agree too (new client time {_deadline_text(extension.proposed_client_deadline)})."
    body += f" Reason: {extension.reason[:600]}"
    created = _notify_administrators(
        kind=AppNotification.Kind.EXTENSION_REQUESTED,
        order=order,
        event_key=f"extension-{extension.pk}",
        title=f"More time requested: order {order.order_number}",
        body=body,
        link=reverse("orders:time_requests"),
    )
    return {"notifications_created": created}


def notify_extension_needs_client(extension) -> dict[str, int]:
    order = extension.order
    url = public_absolute_url(_order_link(order))
    return _notify_order_recipient(
        order=order,
        recipient=order.client,
        kind=AppNotification.Kind.EXTENSION_REQUESTED,
        event_key=f"extension-{extension.pk}-client",
        title=f"Can we have more time for order {order.order_number}?",
        notification_body=(
            f"The writer needs more time. New delivery time: {_deadline_text(extension.proposed_client_deadline)} "
            f"(currently {_deadline_text(extension.previous_client_deadline)}). Open the order to agree or decline."
        ),
        email_subject=f"More time needed for order {order.order_number}",
        email_body=(
            f"The writer working on order {order.order_number} has asked for more time, and we have checked the request.\n\n"
            f"Current delivery time: {_deadline_text(extension.previous_client_deadline)}\n"
            f"Proposed delivery time: {_deadline_text(extension.proposed_client_deadline)}\n\n"
            "Open the order to agree or decline. Nothing changes unless you agree."
        ),
        order_url=url,
    )


def notify_extension_decided(extension, *, by_client: bool = False) -> dict[str, int]:
    """Tell the writer the outcome; tell administrators when the client answered."""

    order = extension.order
    url = public_absolute_url(_order_link(order))
    approved = extension.status == extension.Status.APPROVED
    note = f" Note: {extension.decision_note}" if extension.decision_note else ""
    if approved:
        title = f"More time approved for order {order.order_number}"
        body = f"Your new deadline is {_deadline_text(extension.requested_deadline)}.{note}"
    else:
        title = f"More time not approved for order {order.order_number}"
        body = f"Your deadline stays {_deadline_text(extension.previous_writer_deadline)}.{note}"
    result = _notify_order_recipient(
        order=order,
        recipient=extension.requested_by,
        kind=AppNotification.Kind.EXTENSION_DECIDED,
        event_key=f"extension-{extension.pk}-{extension.status}",
        title=title,
        notification_body=body,
        email_subject=title,
        email_body=body,
        order_url=url,
    )
    if by_client:
        answered = "agreed to" if approved else "declined"
        result["notifications_created"] += _notify_administrators(
            kind=AppNotification.Kind.EXTENSION_DECIDED,
            order=order,
            event_key=f"extension-{extension.pk}-{extension.status}",
            title=f"Client {answered} more time: order {order.order_number}",
            body=(
                f"The client {answered} the new delivery time {_deadline_text(extension.proposed_client_deadline)}."
                + note
            ),
            link=_order_link(order),
        )
    return result


def notify_deadline_changed(order: Order, *, client_changed: bool, writer_changed: bool) -> dict[str, int]:
    """Tell the people affected when an administrator moves a deadline."""

    from orders.deadlines import writer_due

    order = Order.objects.select_related("client", "assigned_writer").get(pk=order.pk)
    url = public_absolute_url(_order_link(order))
    stamp = int(order.updated_at.timestamp())
    results = []
    if client_changed and order.status not in {Order.Status.CANCELLED, Order.Status.COMPLETED}:
        text = f"The deadline for order {order.order_number} is now {_deadline_text(order.deadline)}."
        results.append(
            _notify_order_recipient(
                order=order,
                recipient=order.client,
                kind=AppNotification.Kind.DEADLINE_CHANGED,
                event_key=_hashed_key("client-deadline", order.deadline.isoformat(), stamp),
                title=f"New deadline for order {order.order_number}",
                notification_body=text,
                email_subject=f"New deadline for order {order.order_number}",
                email_body=text,
                order_url=url,
            )
        )
    if writer_changed and order.assigned_writer_id and order.status in WRITER_WORKING_STATUSES:
        due = writer_due(order)
        text = f"Your deadline for order {order.order_number} is now {_deadline_text(due)}."
        results.append(
            _notify_order_recipient(
                order=order,
                recipient=order.assigned_writer,
                kind=AppNotification.Kind.DEADLINE_CHANGED,
                event_key=_hashed_key("writer-deadline", due.isoformat(), stamp),
                title=f"New deadline for order {order.order_number}",
                notification_body=text,
                email_subject=f"New deadline for order {order.order_number}",
                email_body=text,
                order_url=url,
            )
        )
    if not results:
        return {"notifications_created": 0, "emails_sent": 0}
    return _combine_delivery_counts(*results)
