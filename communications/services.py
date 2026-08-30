"""Side effects for in-app communications.

Email notices deliberately contain no message content or attachment details.  The
recipient must authenticate to view a message in the dashboard.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.core.mail import send_mail

from .models import Message


logger = logging.getLogger(__name__)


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
