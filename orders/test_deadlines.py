"""Deadlines: writer deadline, countdown entries, lateness, reminders, more time, revisions."""

from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification

from .deadlines import deadline_entries, stage_for, suggest_writer_deadline
from .forms import OrderForm
from .models import DeadlineExtensionRequest, Order, OrderSubmission, RevisionRequest


class SuggestionRuleTests(TestCase):
    def test_gap_is_a_fifth_of_the_time_left_within_3_and_24_hours(self):
        now = timezone.now().replace(second=0, microsecond=0)
        self.assertEqual(suggest_writer_deadline(now + timedelta(days=10), now), now + timedelta(days=10) - timedelta(hours=24))
        self.assertEqual(suggest_writer_deadline(now + timedelta(days=2), now), now + timedelta(days=2) - timedelta(hours=9, minutes=36))
        self.assertEqual(suggest_writer_deadline(now + timedelta(hours=10), now), now + timedelta(hours=7))
        # Never more than half the time left.
        self.assertEqual(suggest_writer_deadline(now + timedelta(hours=4), now), now + timedelta(hours=2))

    def test_stages(self):
        self.assertEqual(stage_for(2 * 86400), "ok")
        self.assertEqual(stage_for(20 * 3600), "soon")
        self.assertEqual(stage_for(2 * 3600), "urgent")
        self.assertEqual(stage_for(-1), "overdue")


@override_settings(SECURE_SSL_REDIRECT=False, ADMIN_EMAIL="")
class DeadlineWorkflowTests(TestCase):
    def setUp(self):
        self.admin = self.user("admin@example.test", UserRole.ADMIN)
        self.learner = self.user("learner@example.test", UserRole.CLIENT)
        self.writer = self.user("writer@example.test", UserRole.WRITER)
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Performance")
        self.level = level
        self.client_deadline = (timezone.now() + timedelta(days=5)).replace(second=0, microsecond=0)
        self.order = Order.objects.create(
            client=self.learner, course_level=level, unit=self.unit, assignment_title="Deadline order",
            assignment_description="A detailed brief.", word_count=550, referencing_style="Harvard",
            deadline=self.client_deadline, writer_rate_per_page=7,
            payment_status=Order.PaymentStatus.PAID, status=Order.Status.AVAILABLE,
        )

    def user(self, email, role):
        user = User.objects.create_user(
            email=email, password="Strong!Pass123", first_name="Test", last_name=role.title(),
            phone_number=f"+44770391{User.objects.count():04d}", country=Country.UNITED_KINGDOM,
            role=role, is_email_verified=True, is_staff=role == UserRole.ADMIN,
        )
        if role == UserRole.WRITER:
            user.is_writer_approved = True
            user.save(update_fields=["is_writer_approved"])
        return user

    def assign(self):
        self.order.assign_to(self.writer)
        self.order.refresh_from_db()
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.IN_PROGRESS)
        self.order.refresh_from_db()

    def detail_url(self):
        return reverse("orders:detail", args=[self.order.order_number])

    # --- Two deadlines and who sees what ---------------------------------
    def test_assignment_sets_an_earlier_writer_deadline(self):
        self.assign()
        self.assertEqual(self.order.writer_deadline, self.client_deadline - timedelta(hours=24))

    def test_admin_can_set_the_writer_deadline_when_assigning(self):
        chosen = self.client_deadline - timedelta(hours=10)
        self.client.force_login(self.admin)
        page = self.client.get(reverse("orders:assign", args=[self.order.order_number]))
        self.assertContains(page, 'name="writer_deadline"')
        self.client.post(
            reverse("orders:assign", args=[self.order.order_number]),
            {
                "assigned_writer": self.writer.pk,
                "writer_rate_per_page": "7.00",
                "writer_deadline": timezone.localtime(chosen).strftime("%Y-%m-%dT%H:%M"),
                "admin_notes": "",
            },
        )
        self.order.refresh_from_db()
        self.assertEqual(self.order.writer_deadline, chosen)

    def test_writer_deadline_cannot_pass_the_client_deadline(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("orders:assign", args=[self.order.order_number]),
            {
                "assigned_writer": self.writer.pk,
                "writer_rate_per_page": "7.00",
                "writer_deadline": timezone.localtime(self.client_deadline + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
            },
        )
        self.assertContains(response, "cannot be later than the client deadline")

    def test_each_person_sees_their_own_deadline(self):
        self.assign()
        writer_view = deadline_entries(self.order, self.writer)
        self.assertEqual([entry.label for entry in writer_view], ["Your deadline"])
        self.assertEqual(writer_view[0].due, self.order.writer_deadline)
        self.assertTrue(writer_view[0].ticking)
        client_view = deadline_entries(self.order, self.learner)
        self.assertEqual([(entry.label, entry.due) for entry in client_view], [("Deadline", self.client_deadline)])
        admin_view = deadline_entries(self.order, self.admin)
        self.assertEqual([entry.label for entry in admin_view], ["Client deadline", "Writer deadline"])

        self.client.force_login(self.writer)
        page = self.client.get(self.detail_url())
        self.assertContains(page, "Your deadline")
        self.assertContains(page, "data-deadline-countdown")
        self.assertNotContains(page, self.client_deadline.isoformat())
        self.assertContains(page, "Request more time")

    def test_available_orders_show_writers_the_time_they_would_have(self):
        entries = deadline_entries(self.order, self.writer)
        self.assertEqual(entries[0].label, "Time to deliver")
        self.assertLess(entries[0].due, self.client_deadline)

    def test_submission_timing_is_frozen_and_counts_for_on_time_rate(self):
        self.assign()
        submission = OrderSubmission.objects.create(order=self.order, submitted_by=self.writer, kind=OrderSubmission.SubmissionKind.COMPLETED)
        OrderSubmission.objects.filter(pk=submission.pk).update(submitted_at=self.order.writer_deadline + timedelta(hours=2))
        submission.refresh_from_db()
        self.order.record_work_submission(submission)
        self.order.refresh_from_db()
        submission.refresh_from_db()
        self.assertIs(self.order.submitted_on_time, False)
        self.assertEqual(submission.writer_due_at, self.order.writer_deadline)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.AWAITING_REVIEW)
        self.order.refresh_from_db()
        entry = deadline_entries(self.order, self.writer)[0]
        self.assertFalse(entry.ticking)
        self.assertTrue(entry.late)
        self.assertIn("late", entry.result)

    # --- Late orders -----------------------------------------------------
    def test_late_orders_filter_and_admin_badge(self):
        self.assign()
        Order.objects.filter(pk=self.order.pk).update(writer_deadline=timezone.now() - timedelta(hours=1))
        self.client.force_login(self.admin)
        page = self.client.get(reverse("orders:list"), {"timing": "late"})
        self.assertContains(page, self.order.order_number)
        self.assertContains(page, 'aria-label="Late orders, 1 past the writer deadline"')
        self.assertContains(page, "Overdue")

    # --- Reminders -------------------------------------------------------
    def test_reminders_are_sent_once_per_stage(self):
        self.assign()
        Order.objects.filter(pk=self.order.pk).update(writer_deadline=timezone.now() + timedelta(hours=20))
        call_command("send_order_deadline_warnings", stdout=StringIO())
        call_command("send_order_deadline_warnings", stdout=StringIO())
        reminders = AppNotification.objects.filter(recipient=self.writer, kind=AppNotification.Kind.ORDER_DEADLINE_APPROACHING)
        self.assertEqual(reminders.count(), 1)

        Order.objects.filter(pk=self.order.pk).update(writer_deadline=timezone.now() + timedelta(minutes=40))
        call_command("send_order_deadline_warnings", stdout=StringIO())
        self.assertEqual(reminders.count(), 2)

        Order.objects.filter(pk=self.order.pk).update(writer_deadline=timezone.now() - timedelta(minutes=5))
        call_command("send_order_deadline_warnings", stdout=StringIO())
        call_command("send_order_deadline_warnings", stdout=StringIO())
        self.assertEqual(AppNotification.objects.filter(recipient=self.writer, kind=AppNotification.Kind.ORDER_OVERDUE).count(), 1)
        self.assertEqual(AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.ORDER_OVERDUE).count(), 1)

    def test_admin_is_warned_when_the_client_deadline_is_close(self):
        Order.objects.filter(pk=self.order.pk).update(deadline=timezone.now() + timedelta(hours=8))
        call_command("send_order_deadline_warnings", stdout=StringIO())
        notice = AppNotification.objects.get(recipient=self.admin, kind=AppNotification.Kind.CLIENT_DEADLINE_NEAR)
        self.assertIn("no writer is assigned yet", notice.body)

    # --- More time -------------------------------------------------------
    def ask_for_more_time(self, when):
        self.client.force_login(self.writer)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("orders:request_extension", args=[self.order.order_number]),
                {"requested_deadline": timezone.localtime(when).strftime("%Y-%m-%dT%H:%M"), "reason": "Waiting for sources."},
            )

    def decide(self, request, decision, **extra):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("orders:time_request_decide", args=[request.pk]), {"decision": decision, **extra})

    def test_more_time_within_the_client_deadline_needs_only_the_admin(self):
        self.assign()
        new_time = (self.order.writer_deadline + timedelta(hours=6)).replace(second=0, microsecond=0)
        self.assertRedirects(self.ask_for_more_time(new_time), self.detail_url(), fetch_redirect_response=False)
        request = DeadlineExtensionRequest.objects.get()
        self.assertFalse(request.needs_client)
        self.assertTrue(AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.EXTENSION_REQUESTED).exists())

        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("orders:time_requests")), self.order.order_number)
        self.decide(request, "approve")
        self.order.refresh_from_db()
        self.assertEqual(self.order.writer_deadline, new_time)
        self.assertEqual(self.order.deadline, self.client_deadline)
        notice = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.EXTENSION_DECIDED)
        self.assertIn("approved", notice.title)

    def test_more_time_past_the_client_deadline_needs_the_client(self):
        self.assign()
        new_time = (self.client_deadline + timedelta(days=1)).replace(second=0, microsecond=0)
        self.ask_for_more_time(new_time)
        request = DeadlineExtensionRequest.objects.get()
        self.assertTrue(request.needs_client)
        self.assertEqual(request.proposed_client_deadline, new_time + timedelta(hours=24))

        self.decide(request, "approve", proposed_client_deadline=timezone.localtime(request.proposed_client_deadline).strftime("%Y-%m-%dT%H:%M"))
        request.refresh_from_db()
        self.assertEqual(request.status, DeadlineExtensionRequest.Status.AWAITING_CLIENT)
        self.order.refresh_from_db()
        self.assertEqual(self.order.deadline, self.client_deadline)
        self.assertTrue(AppNotification.objects.filter(recipient=self.learner, kind=AppNotification.Kind.EXTENSION_REQUESTED).exists())

        self.client.force_login(self.learner)
        self.assertContains(self.client.get(self.detail_url()), "The writer needs more time")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:time_request_answer", args=[request.pk]), {"decision": "approve"})
        self.order.refresh_from_db()
        self.assertEqual(self.order.writer_deadline, new_time)
        self.assertEqual(self.order.deadline, new_time + timedelta(hours=24))
        self.assertTrue(AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.EXTENSION_DECIDED).exists())

    def test_client_can_decline_and_nothing_changes(self):
        self.assign()
        previous = self.order.writer_deadline
        self.ask_for_more_time(self.client_deadline + timedelta(days=1))
        request = DeadlineExtensionRequest.objects.get()
        self.decide(request, "approve")
        self.client.force_login(self.learner)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:time_request_answer", args=[request.pk]), {"decision": "decline"})
        self.order.refresh_from_db()
        self.assertEqual((self.order.deadline, self.order.writer_deadline), (self.client_deadline, previous))
        request.refresh_from_db()
        self.assertEqual(request.status, DeadlineExtensionRequest.Status.DECLINED)

    def test_only_the_assigned_writer_can_ask_and_submitting_work_cancels_the_request(self):
        self.client.force_login(self.writer)
        self.assertEqual(self.client.get(reverse("orders:request_extension", args=[self.order.order_number])).status_code, 403)
        self.assign()
        self.ask_for_more_time(self.order.writer_deadline + timedelta(hours=3))
        submission = OrderSubmission.objects.create(order=self.order, submitted_by=self.writer, kind=OrderSubmission.SubmissionKind.COMPLETED)
        self.order.record_work_submission(submission)
        self.assertEqual(DeadlineExtensionRequest.objects.get().status, DeadlineExtensionRequest.Status.CANCELLED)

    # --- Revisions and new orders -----------------------------------------
    def test_revision_gets_its_own_48_hour_deadline(self):
        self.assign()
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.COMPLETED, completed_at=timezone.now())
        self.client.force_login(self.learner)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:revision", args=[self.order.order_number]), {"details": "Please add more sources."})
        revision = RevisionRequest.objects.get()
        self.order.refresh_from_db()
        self.assertAlmostEqual(revision.due_at.timestamp(), (timezone.now() + timedelta(hours=48)).timestamp(), delta=120)
        self.assertEqual(self.order.writer_deadline, revision.due_at)
        self.assertEqual(deadline_entries(self.order, self.learner)[0].label, "Revision due")
        self.assertEqual(deadline_entries(self.order, self.writer)[0].due, revision.due_at)

    def test_clients_must_give_at_least_12_hours(self):
        form = OrderForm(
            data={
                "course_level": self.level.pk,
                "unit": self.unit.pk,
                "assignment_title": "Soon",
                "assignment_description": "Brief",
                "word_count": 500,
                "referencing_style": "Harvard",
                "deadline": timezone.localtime(timezone.now() + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M"),
                "priority": "standard",
            },
            client=self.learner,
        )
        form.is_valid()
        self.assertIn("Choose a deadline at least 12 hours from now.", form.errors.get("deadline", []))
