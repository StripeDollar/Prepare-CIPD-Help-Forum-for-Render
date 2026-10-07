"""Side effects for in-app communications.

Email notices deliberately contain no message content or attachment details.  The
recipient must authenticate to view a message in the dashboard.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.core.mail import send_mail
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import UserRole
from orders.models import Order

from .models import AppNotification, Message, OrderPlacementEmailDelivery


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
    """Best-effort transactional delivery that never blocks order creation."""

    try:
        return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=True) == 1
    except Exception:
        logger.warning("Unable to send order placement notification.", exc_info=True)
        return False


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
