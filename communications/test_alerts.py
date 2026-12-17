"""Alerts and badges: every event that needs someone's attention shows up."""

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
from orders.models import Order

from .models import AppNotification, Complaint


@override_settings(SECURE_SSL_REDIRECT=False, ADMIN_EMAIL="")
class AlertTests(TestCase):
    def setUp(self):
        self.learner = self.make_user("learner@example.test", "+447700907001", UserRole.CLIENT)
        self.writer = self.make_user("writer@example.test", "+447700907002", UserRole.WRITER)
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.admin = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Ada",
            last_name="Admin",
            phone_number="+447700907003",
            country=Country.UNITED_KINGDOM,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Organisational performance")
        self.order = Order.objects.create(
            client=self.learner,
            course_level=level,
            unit=unit,
            assignment_title="Assessment",
            assignment_description="A detailed assessment brief.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=7),
        )

    def make_user(self, email, phone, role):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Test",
            last_name=role.title(),
            phone_number=phone,
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
        )

    def admin_notices(self, kind):
        return AppNotification.objects.filter(recipient=self.admin, kind=kind)

    def start_work(self):
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save()

    def test_work_sent_for_review_alerts_administrators(self):
        self.start_work()
        self.client.force_login(self.writer)
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    reverse("orders:upload_submission", args=[self.order.order_number]),
                    {
                        "kind": "completed_work",
                        "files": [SimpleUploadedFile("main.pdf", b"work", content_type="application/pdf")],
                        "note": "Finished.",
                    },
                )
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
        notice = self.admin_notices(AppNotification.Kind.WORK_SUBMITTED).get()
        self.assertIn(self.order.order_number, notice.title)
        self.assertEqual(notice.link, reverse("orders:detail", args=[self.order.order_number]))
        self.assertIsNone(notice.read_at)

    def test_revision_request_alerts_administrators_and_writer(self):
        self.start_work()
        self.order.status = Order.Status.COMPLETED
        self.order.save(update_fields=["status"])
        self.client.force_login(self.learner)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:request_revision", args=[self.order.order_number]), {"details": "Add more examples."})
        self.assertEqual(self.admin_notices(AppNotification.Kind.REVISION_REQUESTED).count(), 1)
        writer_notice = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.REVISION_REQUESTED)
        self.assertIn("Add more examples.", writer_notice.body)

    def test_complaint_alerts_admin_and_reply_alerts_client(self):
        self.client.force_login(self.learner)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("communications:complaint_create"), {"subject": "Late reply", "details": "Nobody answered me."})
        complaint = Complaint.objects.get()
        self.assertTrue(self.admin_notices(AppNotification.Kind.COMPLAINT_SUBMITTED).exists())

        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("communications:complaint_manage", args=[complaint.pk]),
                {"status": Complaint.Status.RESOLVED, "admin_response": "Sorry, we have replied now."},
            )
        update = AppNotification.objects.get(recipient=self.learner, kind=AppNotification.Kind.COMPLAINT_UPDATED)
        self.assertIn("Sorry, we have replied now.", update.body)

        # Saving again without changes does not send a second update.
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("communications:complaint_manage", args=[complaint.pk]),
                {"status": Complaint.Status.RESOLVED, "admin_response": "Sorry, we have replied now."},
            )
        self.assertEqual(AppNotification.objects.filter(kind=AppNotification.Kind.COMPLAINT_UPDATED).count(), 1)

        # The client sees a badge on Complaints until they open their complaints.
        self.client.force_login(self.learner)
        dashboard = self.client.get(reverse("dashboard:client"))
        self.assertEqual(dashboard.context["area_alerts"]["complaints"], 1)
        self.assertContains(dashboard, 'aria-label="Complaints, 1 new replies"')
        self.client.get(reverse("communications:complaint_list"))
        self.assertEqual(self.client.get(reverse("dashboard:client")).context["area_alerts"]["complaints"], 0)

    def test_writer_sign_up_alerts_administrators(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("accounts:register_writer"),
                {
                    "first_name": "New",
                    "last_name": "Writer",
                    "email": "new.writer@gmail.com",
                    "phone_number": "+447700907010",
                    "country": Country.UNITED_KINGDOM,
                    "password1": "Another!Strong987",
                    "password2": "Another!Strong987",
                },
            )
        self.assertEqual(response.status_code, 302, getattr(response, "context", {}) and response.context["form"].errors)
        notice = self.admin_notices(AppNotification.Kind.WRITER_APPLICATION).get()
        new_writer = User.objects.get(email="new.writer@gmail.com")
        self.assertEqual(notice.link, reverse("accounts:user_detail", args=[new_writer.pk]))
        self.assertGreaterEqual(len(mail.outbox), 1)

    def test_opening_the_linked_page_marks_the_notification_read(self):
        link = reverse("orders:detail", args=[self.order.order_number])
        notice = AppNotification.objects.create(
            recipient=self.learner, order=self.order, kind=AppNotification.Kind.ORDER_PLACED, title="Placed", body="Placed", link=link
        )
        inbox = AppNotification.objects.create(
            recipient=self.learner, kind=AppNotification.Kind.ORDER_PLACED, title="Inbox", body="Inbox",
            link=reverse("communications:notifications"),
        )
        self.client.force_login(self.learner)
        self.client.get(reverse("communications:notifications"))
        inbox.refresh_from_db()
        self.assertIsNone(inbox.read_at, "The notifications list itself must not read everything")
        response = self.client.get(link)
        notice.refresh_from_db()
        self.assertIsNotNone(notice.read_at)
        self.assertEqual(response.context["unread_notifications_count"], 1)

    def test_admin_people_badges_and_live_counts(self):
        self.make_user("waiting@example.test", "+447700907020", UserRole.WRITER)
        Complaint.objects.create(client=self.learner, subject="Help", details="Details")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard:admin"))
        counts = response.context["admin_nav"]["counts"]
        self.assertEqual((counts["clients"], counts["writers"], counts["writers_pending"]), (1, 2, 1))
        self.assertContains(response, 'aria-label="Clients, 1 in the system"')
        self.assertContains(response, 'aria-label="Writers, 2 in the system"')
        self.assertContains(response, 'aria-label="Writers to approve, 1 waiting for approval"')
        self.assertContains(response, 'data-live-count="complaints"')
        live = self.client.get(reverse("communications:unread_counts")).json()
        self.assertEqual(live["complaints"], 1)

    def test_sidebar_footer_has_profile_security_and_log_out_only(self):
        for user, page in ((self.admin, "dashboard:admin"), (self.writer, "dashboard:writer"), (self.learner, "dashboard:client")):
            self.client.force_login(user)
            response = self.client.get(reverse(page))
            self.assertNotContains(response, 'data-nav-label="View website"')
            self.assertContains(response, ">Log out<")
            self.assertContains(response, ">Profile<")
            self.assertContains(response, ">Security<")

    def test_payment_update_badge_on_client_payments(self):
        AppNotification.objects.create(
            recipient=self.learner, order=self.order, kind=AppNotification.Kind.PAYMENT_CONFIRMED,
            title="Payment received", body="Paid", link="/payments/999/",
        )
        self.client.force_login(self.learner)
        response = self.client.get(reverse("dashboard:client"))
        self.assertContains(response, 'aria-label="Payments and receipts, 1 new updates"')
        self.assertEqual(self.client.get(reverse("communications:unread_counts")).json()["payments"], 1)
        self.client.get(reverse("payments:list"))
        self.assertEqual(self.client.get(reverse("communications:unread_counts")).json()["payments"], 0)
