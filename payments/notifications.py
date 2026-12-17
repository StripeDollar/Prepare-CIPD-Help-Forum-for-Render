from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import Payment


def send_payment_confirmation_once(payment):
    """Send the receipt email and in-app notices once per verified payment."""

    with transaction.atomic():
        payment = Payment.objects.select_for_update().select_related("order", "client").get(pk=payment.pk)
        if payment.confirmation_sent_at or not payment.is_settled:
            return False
        payment.confirmation_sent_at = timezone.now()
        payment.save(update_fields=["confirmation_sent_at", "updated_at"])
    recipients = [payment.client.email]
    if settings.ADMIN_EMAIL and settings.ADMIN_EMAIL not in recipients:
        recipients.append(settings.ADMIN_EMAIL)
    send_mail(
        f"Payment confirmed for {payment.order.order_number}",
        (
            f"Payment {payment.receipt_number} for {payment.display_amount} has been confirmed "
            f"for order {payment.order.order_number}.\n\n"
            "Your order is now with our team and will be matched with a writer. "
            "You can download your receipt from Payments and receipts in your account."
        ),
        settings.DEFAULT_FROM_EMAIL,
        recipients,
        fail_silently=True,
    )
    try:
        from communications.services import notify_payment_confirmed

        notify_payment_confirmed(payment)
    except Exception:  # pragma: no cover - notices must never undo a settlement
        import logging

        logging.getLogger(__name__).exception("Could not create payment notices for payment %s", payment.pk)
    return True
