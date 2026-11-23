from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Invoice, InvoiceBusinessProfile


def _schedule_asset_cleanup(instance, field_names):
    for field_name in field_names:
        upload = getattr(instance, field_name)
        if upload:
            storage = upload.storage
            name = upload.name
            transaction.on_commit(lambda storage=storage, name=name: storage.delete(name))


@receiver(post_delete, sender=Invoice)
def delete_invoice_uploads(sender, instance, **kwargs):
    _schedule_asset_cleanup(instance, ("business_logo", "business_signature"))


@receiver(post_delete, sender=InvoiceBusinessProfile)
def delete_business_profile_uploads(sender, instance, **kwargs):
    _schedule_asset_cleanup(instance, ("logo", "signature"))
