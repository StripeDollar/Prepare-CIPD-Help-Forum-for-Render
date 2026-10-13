"""Create deadline warnings for active assigned orders in the final 24 hours."""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from django.utils import timezone

from communications.services import notify_order_deadline_approaching
from orders.models import Order


class Command(BaseCommand):
    help = "Notifies assigned writers when an in-progress order is due within 24 hours."

    def add_arguments(self, parser):
        parser.add_argument(
            "--window-hours",
            type=int,
            default=24,
            help="Warn when a deadline is within this many hours (default: 24).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=500,
            help="Maximum number of orders to process in one run (default: 500).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List eligible orders without creating notifications or sending email.",
        )

    def handle(self, *args, **options):
        window_hours = options["window_hours"]
        limit = options["limit"]
        if window_hours < 1:
            raise CommandError("--window-hours must be at least 1.")
        if limit < 1:
            raise CommandError("--limit must be at least 1.")

        now = timezone.now()
        warning_window = timedelta(hours=window_hours)
        orders = Order.objects.filter(
            status=Order.Status.IN_PROGRESS,
            assigned_writer__isnull=False,
            deadline__gt=now,
            deadline__lte=now + warning_window,
        ).order_by("deadline", "pk")
        order_snapshots = list(orders.values_list("pk", "assigned_writer_id", "deadline", "order_number")[:limit])
        if options["dry_run"]:
            self.stdout.write(f"{len(order_snapshots)} in-progress orders are within {window_hours} hours of deadline.")
            return

        created = 0
        emails_sent = 0
        base_url = settings.PUBLIC_SITE_URL.rstrip("/")
        for order_id, writer_id, deadline, order_number in order_snapshots:
            order = Order(pk=order_id)
            result = notify_order_deadline_approaching(
                order,
                order_url=f"{base_url}{reverse('orders:detail', kwargs={'order_number': order_number})}",
                warning_window=warning_window,
                expected_writer_id=writer_id,
                expected_deadline=deadline,
                now=now,
            )
            created += result["notifications_created"]
            emails_sent += result["emails_sent"]

        self.stdout.write(
            self.style.SUCCESS(
                f"Processed {len(order_snapshots)} deadline warnings: {created} notifications created, "
                f"{emails_sent} emails sent."
            )
        )
