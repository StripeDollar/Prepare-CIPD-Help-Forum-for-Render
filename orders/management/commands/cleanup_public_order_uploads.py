from django.core.management.base import BaseCommand
from django.utils import timezone

from orders.models import PublicOrderUploadBatch


class Command(BaseCommand):
    help = "Remove expired anonymous public-order upload batches and their stored files."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report expired batches without deleting records or files.",
        )

    def handle(self, *args, **options):
        expired_batches = PublicOrderUploadBatch.objects.filter(
            expires_at__lte=timezone.now()
        ).order_by("pk")
        batch_count = expired_batches.count()

        if options["dry_run"]:
            self.stdout.write(f"{batch_count} expired public-order upload batch(es) found.")
            return

        deleted_count = 0
        for batch in expired_batches.iterator():
            batch.delete_with_files()
            deleted_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Removed {deleted_count} expired public-order upload batch(es)."
            )
        )
