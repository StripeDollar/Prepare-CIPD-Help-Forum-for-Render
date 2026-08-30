from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import Payment


def send_payment_confirmation_once(payment):
    """Send receipts once after a verified payment state change."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().select_related("order", "client").get(pk=payment.pk)
        if payment.confirmation_sent_at:
            return False
        payment.confirmation_sent_at = timezone.now()
        payment.save(update_fields=["confirmation_sent_at", "updated_at"])
    recipients = [payment.client.email]
    if settings.ADMIN_EMAIL and settings.ADMIN_EMAIL not in recipients:
        recipients.append(settings.ADMIN_EMAIL)
    send_mail(
        f"Payment confirmed for {payment.order.order_number}",
        f"Payment {payment.receipt_number} for {payment.display_amount} has been confirmed.",
        settings.DEFAULT_FROM_EMAIL,
        recipients,
        fail_silently=True,
    )
    return True
