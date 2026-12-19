"""Writer bids: submit, follow under My bids, admin approves or declines, writer starts work."""

from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification

from .models import Order, OrderBid


@override_settings(SECURE_SSL_REDIRECT=False, ADMIN_EMAIL="")
class BidWorkflowTests(TestCase):
    def setUp(self):
        self.admin = self.user("admin@example.test", UserRole.ADMIN)
        self.learner = self.user("learner@example.test", UserRole.CLIENT)
        self.writer = self.user("writer@example.test", UserRole.WRITER)
        self.rival = self.user("rival@example.test", UserRole.WRITER)
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Performance")
        self.order = Order.objects.create(
            client=self.learner, course_level=level, unit=unit, assignment_title="Bid order",
            assignment_description="A detailed brief.", word_count=550, referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID, status=Order.Status.AVAILABLE,
        )

    def user(self, email, role):
        user = User.objects.create_user(
            email=email, password="Strong!Pass123", first_name="Test", last_name=role.title(),
            phone_number=f"+44770390{User.objects.count():04d}", country=Country.UNITED_KINGDOM,
            role=role, is_email_verified=True, is_staff=role == UserRole.ADMIN,
        )
        if role == UserRole.WRITER:
            user.is_writer_approved = True
            user.save(update_fields=["is_writer_approved"])
        return user

    def bid(self, writer, message="I can deliver this early."):
        self.client.force_login(writer)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("orders:submit_bid", args=[self.order.order_number]), {"message": message})

    def test_bid_pages_are_not_mistaken_for_order_numbers(self):
        self.assertEqual(resolve("/orders/bids/").url_name, "bids")
        self.assertEqual(resolve("/orders/my-bids/").url_name, "my_bids")

    def test_full_journey_from_bid_to_in_progress(self):
        self.assertRedirects(self.bid(self.writer), reverse("orders:my_bids"), fetch_redirect_response=False)
        self.bid(self.rival)

        # Writer sees their own bid awaiting review, with a count badge.
        self.client.force_login(self.writer)
        page = self.client.get(reverse("orders:my_bids"))
        self.assertEqual(page.context["counts"]["pending"], 1)
        self.assertContains(page, self.order.order_number)
        self.assertContains(page, 'aria-label="My bids, 1 awaiting review"')

        # Admin sees both writers' bids and the count.
        self.client.force_login(self.admin)
        admin_page = self.client.get(reverse("orders:bids"))
        self.assertEqual(admin_page.status_code, 200)
        self.assertEqual(admin_page.context["summary"], {"pending": 2, "writers": 2, "orders": 1})
        self.assertContains(admin_page, 'aria-label="Bids, 2 awaiting review"')
        self.assertEqual(self.client.get(reverse("communications:unread_counts")).json()["bids"], 2)

        # Admin approves the first writer's bid.
        bid = OrderBid.objects.get(order=self.order, writer=self.writer)
        assign_page = self.client.get(reverse("orders:assign", args=[self.order.order_number]) + f"?bid={bid.pk}")
        self.assertContains(assign_page, "Approve bid")
        self.assertEqual(assign_page.context["form"].initial["assigned_writer"], self.writer.pk)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("orders:assign", args=[self.order.order_number]),
                {"assigned_writer": self.writer.pk, "writer_rate_per_page": "7.00", "admin_notes": ""},
            )
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.ASSIGNED)
        self.assertEqual(OrderBid.objects.get(writer=self.writer).status, OrderBid.Status.SELECTED)
        self.assertEqual(OrderBid.objects.get(writer=self.rival).status, OrderBid.Status.NOT_SELECTED)
        approved = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.BID_APPROVED)
        self.assertIn("was approved", approved.title)
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.rival, kind=AppNotification.Kind.BID_DECLINED).exists()
        )

        # Writer accepts and the order moves to In progress.
        self.client.force_login(self.writer)
        approved_tab = self.client.get(reverse("orders:my_bids") + "?status=selected")
        self.assertContains(approved_tab, "Start work")
        self.client.post(reverse("orders:accept_assignment", args=[self.order.order_number]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)

    def test_decline_with_reason_is_shown_to_the_writer(self):
        self.bid(self.writer)
        bid = OrderBid.objects.get()
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:bid_decline", args=[bid.pk]), {"reason": "Needs a Level 5 specialist."})
        bid.refresh_from_db()
        self.assertEqual(bid.status, OrderBid.Status.NOT_SELECTED)
        notice = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.BID_DECLINED)
        self.assertIn("Needs a Level 5 specialist.", notice.body)
        self.assertFalse(
            AppNotification.objects.filter(kind=AppNotification.Kind.WRITER_BID, read_at__isnull=True).exists()
        )
        self.client.force_login(self.writer)
        self.assertContains(self.client.get(reverse("orders:my_bids") + "?status=not_selected"), "Needs a Level 5 specialist.")
        # The order stays open for other writers.
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)

    def test_writer_can_withdraw_a_pending_bid(self):
        self.bid(self.writer)
        bid = OrderBid.objects.get()
        self.client.force_login(self.writer)
        self.client.post(reverse("orders:bid_withdraw", args=[bid.pk]))
        bid.refresh_from_db()
        self.assertEqual(bid.status, OrderBid.Status.WITHDRAWN)
        self.client.force_login(self.rival)
        self.assertEqual(self.client.post(reverse("orders:bid_withdraw", args=[bid.pk])).status_code, 404)

    def test_declining_after_approval_reopens_the_order_and_tells_admins(self):
        self.bid(self.writer)
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("orders:assign", args=[self.order.order_number]),
                {"assigned_writer": self.writer.pk, "writer_rate_per_page": "7.00", "admin_notes": ""},
            )
        self.client.force_login(self.writer)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:decline", args=[self.order.order_number]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertEqual(OrderBid.objects.get().status, OrderBid.Status.WITHDRAWN)
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.BID_DECLINED).exists()
        )

    def test_only_admins_see_all_bids_and_only_writers_have_my_bids(self):
        self.client.force_login(self.writer)
        self.assertEqual(self.client.get(reverse("orders:bids")).status_code, 403)
        self.client.force_login(self.learner)
        self.assertEqual(self.client.get(reverse("orders:my_bids")).status_code, 403)

    def test_bid_can_be_approved_when_saved_unit_details_are_incomplete(self):
        # Older orders can hold no unit; approving a bid must not crash on that.
        Order.objects.filter(pk=self.order.pk).update(unit=None, manual_unit_code="", manual_unit_name="")
        self.bid(self.writer)
        bid = OrderBid.objects.get(order=self.order, writer=self.writer)
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("orders:assign", args=[self.order.order_number]) + f"?bid={bid.pk}",
                {"assigned_writer": self.writer.pk, "writer_rate_per_page": "7.00", "admin_notes": ""},
            )
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        bid.refresh_from_db()
        self.assertEqual(self.order.assigned_writer, self.writer)
        self.assertEqual(bid.status, OrderBid.Status.SELECTED)
