from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Invoice, InvoiceBusinessProfile


@receiver(post_delete, sender=Invoice)
def delete_invoice_logo(sender, instance, **kwargs):
    if instance.business_logo:
        storage = instance.business_logo.storage
        name = instance.business_logo.name
        transaction.on_commit(lambda: storage.delete(name))


@receiver(post_delete, sender=InvoiceBusinessProfile)
def delete_business_profile_logo(sender, instance, **kwargs):
    if instance.logo:
        storage = instance.logo.storage
        name = instance.logo.name
        transaction.on_commit(lambda: storage.delete(name))
