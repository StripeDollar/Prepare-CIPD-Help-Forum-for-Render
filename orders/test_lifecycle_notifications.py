from datetime import timedelta
from decimal import Decimal
from tempfile import TemporaryDirectory

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification

from .models import Order, OrderAttachment


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OrderLifecycleNotificationViewTests(TestCase):
    def setUp(self):
        mail.outbox.clear()
        self.admin = self.create_user(
            "lifecycle-admin-view@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.client_user = self.create_user("lifecycle-client-view@example.test", UserRole.CLIENT)
        self.writer = self.create_user(
            "lifecycle-writer-view@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        self.replacement_writer = self.create_user(
            "lifecycle-replacement-view@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Evidence-based practice")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Lifecycle view notification order",
            assignment_description="A detailed assessment brief for lifecycle view notification testing.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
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
            phone_number=f"+447700{User.objects.count() + 860000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def post_assignment(self, writer):
        return self.client.post(
            reverse("orders:assign", args=[self.order.order_number]),
            {
                "assigned_writer": writer.pk,
                "writer_rate_per_page": "8.00",
                "admin_notes": "Lifecycle test assignment.",
            },
        )

    def test_admin_assignment_reassignment_and_cancellation_emit_notifications(self):
        self.client.force_login(self.admin)

        with self.captureOnCommitCallbacks(execute=True):
            initial_assignment = self.post_assignment(self.writer)
        self.assertRedirects(
            initial_assignment,
            reverse("orders:detail", args=[self.order.order_number]),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.writer,
                order=self.order,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
            ).exists()
        )
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
            ).exists()
        )

        with self.captureOnCommitCallbacks(execute=True):
            reassignment = self.post_assignment(self.replacement_writer)
        self.assertEqual(reassignment.status_code, 302)
        former_writer_notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.ORDER_REASSIGNED,
        )
        self.assertEqual(former_writer_notice.link, reverse("communications:notifications"))
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_REASSIGNED,
            ).exists()
        )

        with self.captureOnCommitCallbacks(execute=True):
            cancellation = self.client.post(
                reverse("orders:cancel", args=[self.order.order_number]),
                {"reason": "Lifecycle cancellation test."},
            )
        self.assertEqual(cancellation.status_code, 302)
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.replacement_writer,
                order=self.order,
                kind=AppNotification.Kind.ORDER_CANCELLED,
            ).exists()
        )
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_CANCELLED,
            ).exists()
        )
        self.assertEqual(len(mail.outbox), 7)

    def test_client_cancellation_creates_a_client_confirmation(self):
        self.order.status = Order.Status.DRAFT
        self.order.payment_status = Order.PaymentStatus.PENDING
        self.order.save(update_fields=["status", "payment_status", "updated_at"])
        self.client.force_login(self.client_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("orders:client_cancel", args=[self.order.order_number]),
                {"reason": "I no longer need this draft."},
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_CLIENT_CANCELLED,
            ).exists()
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_writer_taking_an_available_order_notifies_the_client(self):
        self.client.force_login(self.writer)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.assigned_writer, self.writer)
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.writer,
                order=self.order,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
            ).exists()
        )
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_ASSIGNED,
            ).exists()
        )

    def test_direct_submission_notifies_the_client_that_completed_work_is_available(self):
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.IN_PROGRESS
        self.order.delivery_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.order.save(update_fields=["assigned_writer", "status", "delivery_workflow", "updated_at"])
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("orders:upload_submission", args=[self.order.order_number]),
                    {
                        "kind": "completed_work",
                        "files": [SimpleUploadedFile("completed.pdf", b"completed work", content_type="application/pdf")],
                        "note": "Completed lifecycle test work.",
                    },
                )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.client_user,
                order=self.order,
                kind=AppNotification.Kind.ORDER_DELIVERED,
            ).exists()
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_client_file_batch_notifies_the_assigned_writer(self):
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.IN_PROGRESS
        self.order.save(update_fields=["assigned_writer", "status", "updated_at"])
        self.client.force_login(self.client_user)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("orders:upload_client_attachment", args=[self.order.order_number]),
                    {
                        "kind": OrderAttachment.AttachmentKind.SUPPORTING_FILE,
                        "files": [
                            SimpleUploadedFile("new-brief.pdf", b"brief", content_type="application/pdf"),
                            SimpleUploadedFile("evidence.xlsx", b"evidence", content_type="application/vnd.ms-excel"),
                        ],
                    },
                )

        self.assertRedirects(
            response,
            reverse("orders:detail", args=[self.order.order_number]),
            fetch_redirect_response=False,
        )
        uploaded_files = OrderAttachment.objects.filter(order=self.order, uploaded_by=self.client_user)
        self.assertEqual(uploaded_files.count(), 2)
        self.assertEqual(
            set(uploaded_files.values_list("original_filename", flat=True)),
            {"new-brief.pdf", "evidence.xlsx"},
        )
        notice = AppNotification.objects.get(
            recipient=self.writer,
            order=self.order,
            kind=AppNotification.Kind.CLIENT_FILES_ADDED,
        )
        self.assertIsNone(notice.read_at)
        self.assertIn("2 new files", notice.body)
        self.assertEqual(notice.link, reverse("orders:detail", args=[self.order.order_number]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.writer.email])
        self.assertIn("2 new files", mail.outbox[0].body)

    def test_writer_bid_creates_an_in_app_admin_alert_without_an_email(self):
        self.client.force_login(self.writer)

        response = self.client.post(
            reverse("orders:submit_bid", args=[self.order.order_number]),
            {"message": "I am available to complete this order before its deadline."},
        )

        self.assertEqual(response.status_code, 302)
        notice = AppNotification.objects.get(
            recipient=self.admin,
            order=self.order,
            kind=AppNotification.Kind.WRITER_BID,
        )
        self.assertEqual(notice.link, reverse("orders:assign", args=[self.order.order_number]))
        self.assertEqual(len(mail.outbox), 0)
