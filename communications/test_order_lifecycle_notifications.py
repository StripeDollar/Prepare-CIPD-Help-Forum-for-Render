from datetime import timedelta
from decimal import Decimal
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from orders.models import Order, OrderAttachment, OrderBid

from .models import AppNotification, OrderLifecycleEmailDelivery
from .services import (
    _deliver_lifecycle_email,
    _lifecycle_order,
    notify_order_assigned,
    notify_order_bid_submitted,
    notify_order_cancelled,
    notify_client_files_added,
    notify_order_delivered,
)


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OrderLifecycleNotificationServiceTests(TestCase):
    def setUp(self):
        mail.outbox.clear()
        self.admin = self.create_user(
            "lifecycle-admin@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.client_user = self.create_user("lifecycle-client@example.test", UserRole.CLIENT)
        self.writer = self.create_user(
            "lifecycle-writer@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        self.replacement_writer = self.create_user(
            "lifecycle-replacement@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Evidence-based practice")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Lifecycle notification assessment",
            assignment_description="A detailed assessment brief for lifecycle notification testing.",
            word_count=3575,
            referencing_style="Harvard",
            priority=Order.Priority.URGENT,
            deadline=timezone.now() + timedelta(days=3),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
            writer_rate_per_page=Decimal("8.00"),
        )

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Lifecycle",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 870000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def order_url(self):
        return f"https://example.test{reverse('orders:detail', args=[self.order.order_number])}"

    def test_lifecycle_lock_targets_only_the_order_with_optional_relations(self):
        """PostgreSQL permits the lock even when the order has no writer."""

        with transaction.atomic():
            with CaptureQueriesContext(connection) as captured_queries:
                locked_order = _lifecycle_order(self.order, lock=True)

        self.assertEqual(locked_order.pk, self.order.pk)
        if connection.features.has_select_for_update_of:
            lock_queries = [
                query["sql"]
                for query in captured_queries.captured_queries
                if "FOR UPDATE" in query["sql"].upper()
            ]
            self.assertEqual(len(lock_queries), 1)
            self.assertIn('FOR UPDATE OF "orders_order"', lock_queries[0])

    def test_assignment_notifies_writer_and_client_with_detailed_writer_email(self):
        self.order.assign_to(self.writer)

        result = notify_order_assigned(self.order, order_url=self.order_url())

        self.assertEqual(result, {"notifications_created": 2, "emails_sent": 2})
        writer_notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.ORDER_ASSIGNED,
        )
        self.assertIn("New order assignment", writer_notice.title)
        client_notice = AppNotification.objects.get(
            recipient=self.client_user,
            order=self.order,
            kind=AppNotification.Kind.ORDER_ASSIGNED,
        )
        self.assertIn("writer", client_notice.body.lower())
        self.assertEqual(len(mail.outbox), 2)
        writer_email = next(email for email in mail.outbox if email.to == [self.writer.email])
        self.assertIn("From: Support Department", writer_email.body)
        self.assertIn("Subject: New Order Assignment", writer_email.body)
        self.assertIn(f"Order ID: {self.order.order_number}", writer_email.body)
        self.assertIn("Priority: Urgent", writer_email.body)
        self.assertIn("Word count: 3575", writer_email.body)
        self.assertIn("Writer payout: £104.00 (writer payout)", writer_email.body)
        self.assertNotIn(f"Total amount: {self.order.display_total}", writer_email.body)

        repeated = notify_order_assigned(self.order, order_url=self.order_url())
        self.assertEqual(repeated, {"notifications_created": 0, "emails_sent": 0})
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order).count(), 2)

    def test_reassignment_notifies_displaced_writer_new_writer_and_client(self):
        self.order.assign_to(self.writer)
        notify_order_assigned(self.order, order_url=self.order_url())
        self.order.assign_to(self.replacement_writer)

        result = notify_order_assigned(
            self.order,
            order_url=self.order_url(),
            previous_writer_id=self.writer.pk,
            notification_url="https://example.test" + reverse("communications:notifications"),
        )

        self.assertEqual(result, {"notifications_created": 3, "emails_sent": 3})
        former_writer_notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.ORDER_REASSIGNED,
        )
        self.assertEqual(former_writer_notice.link, reverse("communications:notifications"))
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.replacement_writer,
                order=self.order,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
            ).exists()
        )
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_REASSIGNED,
            ).exists()
        )
        former_writer_email = next(email for email in mail.outbox if email.to == [self.writer.email] and "reassigned" in email.subject)
        self.assertIn(reverse("communications:notifications"), former_writer_email.body)
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order, sent_at__isnull=False).count(), 5)

    def test_delayed_assignment_callback_is_ignored_after_a_reassignment(self):
        self.order.assign_to(self.writer)
        original_assigned_at = self.order.assigned_at
        self.order.assign_to(self.replacement_writer)

        result = notify_order_assigned(
            self.order,
            order_url=self.order_url(),
            expected_writer_id=self.writer.pk,
            expected_assigned_at=original_assigned_at,
        )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(order=self.order).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_delayed_assignment_callback_is_ignored_after_cancellation(self):
        self.order.assign_to(self.writer)
        assigned_at = self.order.assigned_at
        self.order.status = Order.Status.CANCELLED
        self.order.cancelled_at = timezone.now()
        self.order.save(update_fields=["status", "cancelled_at", "updated_at"])

        result = notify_order_assigned(
            self.order,
            order_url=self.order_url(),
            expected_writer_id=self.writer.pk,
            expected_assigned_at=assigned_at,
            expected_status=Order.Status.ASSIGNED,
        )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(order=self.order).exists())

    def test_assignment_event_key_guard_rejects_a_stale_callback(self):
        self.order.assign_to(self.writer)

        result = notify_order_assigned(
            self.order,
            order_url=self.order_url(),
            expected_writer_id=self.writer.pk,
            expected_assigned_at=self.order.assigned_at,
            expected_event_key="assignment-from-an-earlier-event",
        )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(order=self.order).exists())

    def test_admin_cancellation_notifies_assigned_writer_and_client(self):
        self.order.assign_to(self.writer)
        self.order.status = Order.Status.CANCELLED
        self.order.cancellation_reason = "The client asked support to cancel before work began."
        self.order.cancelled_at = timezone.now()
        self.order.save(update_fields=["status", "cancellation_reason", "cancelled_at", "updated_at"])

        result = notify_order_cancelled(self.order, order_url=self.order_url())

        self.assertEqual(result, {"notifications_created": 2, "emails_sent": 2})
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.writer,
                order=self.order,
                kind=AppNotification.Kind.ORDER_CANCELLED,
            ).exists()
        )
        client_email = next(email for email in mail.outbox if email.to == [self.client_user.email])
        self.assertIn("The client asked support", client_email.body)

    def test_client_cancellation_creates_a_confirming_notice(self):
        self.order.status = Order.Status.CANCELLED
        self.order.cancellation_reason = "I no longer need this draft."
        self.order.cancelled_at = timezone.now()
        self.order.save(update_fields=["status", "cancellation_reason", "cancelled_at", "updated_at"])

        result = notify_order_cancelled(self.order, order_url=self.order_url(), cancelled_by_client=True)

        self.assertEqual(result, {"notifications_created": 1, "emails_sent": 1})
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_CLIENT_CANCELLED,
            ).exists()
        )

    def test_delayed_cancellation_callback_is_ignored_when_timestamp_changes(self):
        cancelled_at = timezone.now()
        self.order.status = Order.Status.CANCELLED
        self.order.cancelled_at = cancelled_at
        self.order.save(update_fields=["status", "cancelled_at", "updated_at"])
        Order.objects.filter(pk=self.order.pk).update(cancelled_at=cancelled_at + timedelta(seconds=1))

        result = notify_order_cancelled(
            self.order,
            order_url=self.order_url(),
            expected_cancelled_at=cancelled_at,
        )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(order=self.order).exists())

    def test_completed_delivery_notifies_the_client(self):
        self.order.status = Order.Status.COMPLETED
        self.order.completed_at = timezone.now()
        self.order.save(update_fields=["status", "completed_at", "updated_at"])

        result = notify_order_delivered(self.order, order_url=self.order_url(), submission_id=23)

        self.assertEqual(result, {"notifications_created": 1, "emails_sent": 1})
        notice = AppNotification.objects.get(
            recipient=self.client_user,
            order=self.order,
            kind=AppNotification.Kind.ORDER_DELIVERED,
        )
        self.assertIn("preview or download", notice.body)
        self.assertIn("Completed work", mail.outbox[0].subject)

    def test_in_progress_client_file_batch_notifies_the_assigned_writer_once(self):
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.IN_PROGRESS
        self.order.save(update_fields=["assigned_writer", "status", "updated_at"])

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachments = [
                OrderAttachment.objects.create(
                    order=self.order,
                    uploaded_by=self.client_user,
                    kind=OrderAttachment.AttachmentKind.SUPPORTING_FILE,
                    file=SimpleUploadedFile("updated-brief.pdf", b"updated brief", content_type="application/pdf"),
                ),
                OrderAttachment.objects.create(
                    order=self.order,
                    uploaded_by=self.client_user,
                    kind=OrderAttachment.AttachmentKind.SUPPORTING_FILE,
                    file=SimpleUploadedFile("sources.xlsx", b"sources", content_type="application/vnd.ms-excel"),
                ),
            ]

            result = notify_client_files_added(
                self.order,
                attachment_ids=[attachment.pk for attachment in attachments],
                order_url=self.order_url(),
            )
            repeated = notify_client_files_added(
                self.order,
                attachment_ids=[attachment.pk for attachment in attachments],
                order_url=self.order_url(),
            )

        self.assertEqual(result, {"notifications_created": 1, "emails_sent": 1})
        self.assertEqual(repeated, {"notifications_created": 0, "emails_sent": 0})
        notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.CLIENT_FILES_ADDED,
        )
        self.assertIsNone(notice.read_at)
        self.assertIn("2 new files", notice.body)
        self.assertEqual(notice.link, reverse("orders:detail", args=[self.order.order_number]))
        self.assertEqual(len(mail.outbox), 1)
        writer_email = mail.outbox[0]
        self.assertEqual(writer_email.to, [self.writer.email])
        self.assertIn("2 new files", writer_email.body)
        self.assertIn(self.order.order_number, writer_email.subject)
        self.assertNotIn("updated-brief.pdf", writer_email.body)
        self.assertEqual(
            OrderLifecycleEmailDelivery.objects.filter(
                order=self.order,
                recipient=self.writer.email,
                kind=AppNotification.Kind.CLIENT_FILES_ADDED,
            ).count(),
            1,
        )

    def test_completed_order_client_file_notifies_the_assigned_writer(self):
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.COMPLETED
        self.order.completed_at = timezone.now()
        self.order.save(update_fields=["assigned_writer", "status", "completed_at", "updated_at"])

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = OrderAttachment.objects.create(
                order=self.order,
                uploaded_by=self.client_user,
                kind=OrderAttachment.AttachmentKind.CLIENT_BRIEF,
                file=SimpleUploadedFile("late-brief.txt", b"late brief", content_type="text/plain"),
            )
            result = notify_client_files_added(
                self.order,
                attachment_ids=[attachment.pk],
                order_url=self.order_url(),
            )

        self.assertEqual(result, {"notifications_created": 1, "emails_sent": 1})
        notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.CLIENT_FILES_ADDED,
        )
        self.assertIn("1 new file", notice.body)
        self.assertEqual(len(mail.outbox), 1)

    def test_client_file_notice_requires_an_assigned_writer_on_an_active_or_completed_order(self):
        self.order.status = Order.Status.AWAITING_REVIEW
        self.order.save(update_fields=["status", "updated_at"])

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = OrderAttachment.objects.create(
                order=self.order,
                uploaded_by=self.client_user,
                kind=OrderAttachment.AttachmentKind.SUPPORTING_FILE,
                file=SimpleUploadedFile("notes.txt", b"notes", content_type="text/plain"),
            )
            result = notify_client_files_added(
                self.order,
                attachment_ids=[attachment.pk],
                order_url=self.order_url(),
            )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(kind=AppNotification.Kind.CLIENT_FILES_ADDED).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_delayed_delivery_callback_is_ignored_when_completion_changes(self):
        completed_at = timezone.now()
        self.order.status = Order.Status.COMPLETED
        self.order.completed_at = completed_at
        self.order.save(update_fields=["status", "completed_at", "updated_at"])
        Order.objects.filter(pk=self.order.pk).update(completed_at=completed_at + timedelta(seconds=1))

        result = notify_order_delivered(
            self.order,
            order_url=self.order_url(),
            submission_id=23,
            expected_completed_at=completed_at,
        )

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(order=self.order).exists())

    def test_settled_bid_does_not_create_a_late_admin_alert(self):
        bid = OrderBid.objects.create(
            order=self.order,
            writer=self.writer,
            status=OrderBid.Status.SELECTED,
        )

        result = notify_order_bid_submitted(self.order, bid)

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(kind=AppNotification.Kind.WRITER_BID).exists())

    def test_bid_alert_requires_a_paid_unassigned_available_order(self):
        bid = OrderBid.objects.create(
            order=self.order,
            writer=self.writer,
            status=OrderBid.Status.PENDING,
        )
        self.order.status = Order.Status.ASSIGNED
        self.order.assigned_writer = self.replacement_writer
        self.order.save(update_fields=["status", "assigned_writer", "updated_at"])

        result = notify_order_bid_submitted(self.order, bid)

        self.assertEqual(result, {"notifications_created": 0, "emails_sent": 0})
        self.assertFalse(AppNotification.objects.filter(kind=AppNotification.Kind.WRITER_BID).exists())

    def test_active_lifecycle_email_claim_prevents_a_duplicate_send(self):
        claimed_at = timezone.now()
        delivery = OrderLifecycleEmailDelivery.objects.create(
            order=self.order,
            recipient=self.writer.email,
            kind=AppNotification.Kind.ORDER_ASSIGNED,
            event_key="active-claim",
            subject="Assignment",
            body="An order was assigned.",
            attempts=1,
            last_attempt_at=claimed_at,
            send_claimed_at=claimed_at,
            send_claim_token="another-worker",
        )

        with patch("communications.services._send_order_email", return_value=True) as send_email:
            result = _deliver_lifecycle_email(
                order=self.order,
                recipient=self.writer.email,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
                event_key="active-claim",
                subject="Assignment",
                body="An order was assigned.",
            )

        self.assertFalse(result)
        send_email.assert_not_called()
        delivery.refresh_from_db()
        self.assertEqual(delivery.attempts, 1)
        self.assertIsNone(delivery.sent_at)

    @override_settings(ORDER_LIFECYCLE_EMAIL_CLAIM_TTL_SECONDS=60)
    def test_stale_lifecycle_email_claim_can_be_retried(self):
        claimed_at = timezone.now() - timedelta(seconds=61)
        delivery = OrderLifecycleEmailDelivery.objects.create(
            order=self.order,
            recipient=self.writer.email,
            kind=AppNotification.Kind.ORDER_ASSIGNED,
            event_key="stale-claim",
            subject="Assignment",
            body="An order was assigned.",
            attempts=1,
            last_attempt_at=claimed_at,
            send_claimed_at=claimed_at,
            send_claim_token="stopped-worker",
        )

        with patch("communications.services._send_order_email", return_value=True) as send_email:
            result = _deliver_lifecycle_email(
                order=self.order,
                recipient=self.writer.email,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
                event_key="stale-claim",
                subject="Assignment",
                body="An order was assigned.",
            )

        self.assertTrue(result)
        send_email.assert_called_once()
        delivery.refresh_from_db()
        self.assertEqual(delivery.attempts, 2)
        self.assertIsNotNone(delivery.sent_at)
        self.assertIsNone(delivery.send_claimed_at)
        self.assertEqual(delivery.send_claim_token, "")

    def test_retry_command_retries_failed_lifecycle_deliveries(self):
        self.order.assign_to(self.writer)
        with patch("communications.services._send_order_email", return_value=False):
            first_attempt = notify_order_assigned(self.order, order_url=self.order_url())

        self.assertEqual(first_attempt, {"notifications_created": 2, "emails_sent": 0})
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order, sent_at__isnull=True).count(), 2)
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order, attempts=1).count(), 2)

        output = StringIO()
        with patch("communications.services._send_order_email", return_value=True) as send_email:
            call_command("retry_order_lifecycle_emails", stdout=output)

        self.assertEqual(send_email.call_count, 2)
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order, sent_at__isnull=False).count(), 2)
        self.assertEqual(OrderLifecycleEmailDelivery.objects.filter(order=self.order, attempts=2).count(), 2)
        self.assertIn("2 sent", output.getvalue())

    def test_retry_command_dry_run_does_not_send(self):
        OrderLifecycleEmailDelivery.objects.create(
            order=self.order,
            recipient=self.writer.email,
            kind=AppNotification.Kind.ORDER_ASSIGNED,
            event_key="dry-run",
            subject="Assignment",
            body="An order was assigned.",
        )

        output = StringIO()
        with patch("communications.management.commands.retry_order_lifecycle_emails.retry_order_lifecycle_email_delivery") as retry:
            call_command("retry_order_lifecycle_emails", "--dry-run", stdout=output)

        retry.assert_not_called()
        self.assertIn("1 lifecycle email deliveries are eligible", output.getvalue())
