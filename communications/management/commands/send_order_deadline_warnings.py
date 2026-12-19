"""Send deadline reminders and late alerts.

Run every 15 minutes (see deploy/systemd).  Every notice is sent once per
deadline, so running more often never repeats a reminder.

* Writer: 24 hours and 1 hour before their deadline, and once it passes.
* Administrators: when a writer misses their deadline, and when the client
  deadline is under 12 hours away and the work has not reached the client.
"""

from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from django.utils import timezone

from communications.services import (
    CLIENT_WAITING_STATUSES,
    WRITER_WORKING_STATUSES,
    notify_client_deadline_near,
    notify_writer_deadline_reminder,
    notify_writer_overdue,
)
from orders.deadlines import ADMIN_CLIENT_DEADLINE_WARNING, WRITER_REMINDERS, client_facing_due, writer_due
from orders.models import Order


class Command(BaseCommand):
    help = "Sends deadline reminders to writers and late or near-deadline alerts to administrators."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=500,
            help="Maximum number of orders to check in each group (default: 500).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Count the orders that would be checked without sending anything.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit < 1:
            raise CommandError("--limit must be at least 1.")
        now = timezone.now()
        base_url = settings.PUBLIC_SITE_URL.rstrip("/")
        widest = max(WRITER_REMINDERS)

        working = list(
            Order.objects.filter(status__in=WRITER_WORKING_STATUSES, assigned_writer__isnull=False)
            .filter(writer_deadline__lte=now + widest)
            .order_by("writer_deadline", "pk")[:limit]
        )
        waiting = list(
            Order.objects.filter(status__in=CLIENT_WAITING_STATUSES)
            .exclude(payment_status=Order.PaymentStatus.PENDING)
            .filter(deadline__lte=now + ADMIN_CLIENT_DEADLINE_WARNING + widest)
            .order_by("deadline", "pk")[:limit]
        )
        if options["dry_run"]:
            self.stdout.write(f"{len(working)} writer deadlines and {len(waiting)} client deadlines to check.")
            return

        created = emails = 0

        def add(result):
            nonlocal created, emails
            created += result.get("notifications_created", 0)
            emails += result.get("emails_sent", 0)

        reminders = sorted(WRITER_REMINDERS, reverse=True)
        for order in working:
            url = f"{base_url}{reverse('orders:detail', kwargs={'order_number': order.order_number})}"
            due = writer_due(order)
            if due < now:
                add(notify_writer_overdue(order, order_url=url, expected_writer_id=order.assigned_writer_id, expected_due=due, now=now))
                continue
            for index, window in enumerate(reminders):
                next_window = reminders[index + 1] if index + 1 < len(reminders) else None
                add(
                    notify_writer_deadline_reminder(
                        order,
                        order_url=url,
                        window=window,
                        next_window=next_window,
                        expected_writer_id=order.assigned_writer_id,
                        expected_due=due,
                        now=now,
                    )
                )
        for order in waiting:
            if now < client_facing_due(order) <= now + ADMIN_CLIENT_DEADLINE_WARNING:
                url = f"{base_url}{reverse('orders:detail', kwargs={'order_number': order.order_number})}"
                add(notify_client_deadline_near(order, order_url=url, window=ADMIN_CLIENT_DEADLINE_WARNING, now=now))

        self.stdout.write(
            self.style.SUCCESS(
                f"Checked {len(working)} writer and {len(waiting)} client deadlines: "
                f"{created} notifications created, {emails} emails sent."
            )
        )
