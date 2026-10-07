"""Retry durable lifecycle emails that did not reach the email backend."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from communications.models import OrderLifecycleEmailDelivery
from communications.services import lifecycle_email_claim_timeout, retry_order_lifecycle_email_delivery


class Command(BaseCommand):
    help = "Retries unsent operational order lifecycle emails."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Maximum number of eligible deliveries to process (default: 100).",
        )
        parser.add_argument(
            "--retry-after",
            type=int,
            default=0,
            metavar="SECONDS",
            help="Only retry deliveries last attempted at least this many seconds ago.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List the number of eligible deliveries without sending email.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        retry_after = options["retry_after"]
        if limit < 1:
            raise CommandError("--limit must be at least 1.")
        if retry_after < 0:
            raise CommandError("--retry-after cannot be negative.")

        now = timezone.now()
        stale_claim_before = now - lifecycle_email_claim_timeout()
        pending = OrderLifecycleEmailDelivery.objects.filter(sent_at__isnull=True).filter(
            Q(send_claimed_at__isnull=True) | Q(send_claimed_at__lte=stale_claim_before)
        )
        if retry_after:
            retry_before = now - timedelta(seconds=retry_after)
            pending = pending.filter(Q(last_attempt_at__isnull=True) | Q(last_attempt_at__lte=retry_before))

        delivery_ids = list(pending.order_by("last_attempt_at", "created_at", "pk").values_list("pk", flat=True)[:limit])
        if options["dry_run"]:
            self.stdout.write(f"{len(delivery_ids)} lifecycle email deliveries are eligible for retry.")
            return

        sent = 0
        for delivery_id in delivery_ids:
            sent += int(retry_order_lifecycle_email_delivery(delivery_id))

        self.stdout.write(
            self.style.SUCCESS(
                f"Retried {len(delivery_ids)} lifecycle email deliveries: {sent} sent, "
                f"{len(delivery_ids) - sent} still pending."
            )
        )
