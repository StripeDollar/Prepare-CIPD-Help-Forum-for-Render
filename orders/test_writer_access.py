"""Who may see and work on open orders, and the alerts that tell writers about it."""

from datetime import timedelta
from decimal import Decimal

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.forms import AdminUserProfileForm
from accounts.models import Country, Profile, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification
from payments.models import Payment

from .models import Order, OrderBid


@override_settings(SECURE_SSL_REDIRECT=False, ADMIN_EMAIL="")
class WriterAccessTests(TestCase):
    def setUp(self):
        self.admin = self.user("admin@example.test", UserRole.ADMIN)
        self.learner = self.user("learner@example.test", UserRole.CLIENT)
        self.writer = self.user("writer@example.test", UserRole.WRITER, approved=True)
        self.pending_writer = self.user("pending@example.test", UserRole.WRITER, approved=False)
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Performance")

    def user(self, email, role, approved=False):
        return User.objects.create_user(
            email=email, password="Strong!Pass123", first_name="Test", last_name=role.title(),
            phone_number=f"+44770391{User.objects.count():04d}", country=Country.UNITED_KINGDOM,
            role=role, is_email_verified=True, is_staff=role == UserRole.ADMIN,
            is_writer_approved=approved, writer_approved_at=timezone.now() if approved else None,
        )

    def order(self, **extra):
        values = dict(
            client=self.learner, course_level=self.level, unit=self.unit, assignment_title="Open brief",
            assignment_description="A detailed brief.", word_count=550, referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID, status=Order.Status.AVAILABLE,
        )
        values.update(extra)
        return Order.objects.create(**values)

    def edit_writer(self, writer, **changes):
        """Post the admin edit form for a writer, changing only the given fields."""

        form = AdminUserProfileForm(instance=Profile.objects.get_or_create(user=writer)[0], user=writer)
        data = {}
        for name, field in form.fields.items():
            value = form[name].value()
            if isinstance(value, bool):
                if value:
                    data[name] = "on"
            elif value is not None:
                data[name] = value
        for name, value in changes.items():
            if value is False:
                data.pop(name, None)
            else:
                data[name] = "on" if value is True else value
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("accounts:user_edit", args=[writer.pk]), data)

    # Who can see available orders -------------------------------------------------

    def test_only_an_approved_verified_writer_sees_available_orders(self):
        order = self.order()
        self.client.force_login(self.pending_writer)
        self.assertNotContains(self.client.get(reverse("orders:list")), order.order_number)
        self.assertEqual(self.client.get(reverse("orders:detail", args=[order.order_number])).status_code, 403)

        self.client.force_login(self.writer)
        self.assertContains(self.client.get(reverse("orders:list")), order.order_number)

    def test_changing_a_writers_email_blocks_order_pages_and_closes_open_bids(self):
        order = self.order()
        OrderBid.submit(order_id=order.pk, writer=self.writer)

        response = self.edit_writer(self.writer, email="writer-new@example.com")
        self.assertEqual(response.status_code, 302)

        self.writer.refresh_from_db()
        self.assertFalse(self.writer.is_email_verified)
        self.assertEqual(OrderBid.objects.get(order=order, writer=self.writer).status, OrderBid.Status.NOT_SELECTED)
        # Every writer page is refused until the replacement address is verified.
        self.client.force_login(self.writer)
        self.assertEqual(self.client.get(reverse("orders:list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("orders:detail", args=[order.order_number])).status_code, 403)

    def test_unapproved_writer_cannot_be_assigned_or_bid(self):
        order = self.order(writer_rate_per_page=Decimal("8.00"))
        with self.assertRaises(ValueError):
            order.assign_to(self.pending_writer)
        with self.assertRaises(ValueError):
            OrderBid.submit(order_id=order.pk, writer=self.pending_writer)

    # Approval alert ----------------------------------------------------------------

    def test_writer_is_told_when_approved(self):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("accounts:approve_writer", args=[self.pending_writer.pk]))

        notice = AppNotification.objects.get(recipient=self.pending_writer, kind=AppNotification.Kind.WRITER_APPROVED)
        self.assertEqual(notice.link, reverse("orders:list") + "?status=available")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.pending_writer.email])
        self.assertIn("approved", mail.outbox[0].subject)

    def test_approval_through_the_edit_form_also_alerts_the_writer(self):
        self.edit_writer(self.pending_writer, is_writer_approved=True)

        self.assertTrue(
            AppNotification.objects.filter(recipient=self.pending_writer, kind=AppNotification.Kind.WRITER_APPROVED).exists()
        )

    # New order alert ----------------------------------------------------------------

    def test_paid_order_alerts_approved_writers_only_once_and_hides_the_price(self):
        order = self.order(payment_status=Order.PaymentStatus.PENDING, status=Order.Status.PAYMENT_PENDING)
        payment = Payment.objects.create(
            order=order, client=self.learner, provider=Payment.Provider.MANUAL,
            amount=order.total_price, currency=order.currency,
        )
        with self.captureOnCommitCallbacks(execute=True):
            payment.mark_succeeded("bank-ref-1")

        alerts = AppNotification.objects.filter(kind=AppNotification.Kind.ORDER_AVAILABLE, order=order)
        self.assertEqual(list(alerts.values_list("recipient", flat=True)), [self.writer.pk])
        writer_mail = [message for message in mail.outbox if message.to == [self.writer.email]]
        self.assertEqual(len(writer_mail), 1)
        self.assertIn(order.order_number, writer_mail[0].subject)
        self.assertNotIn(str(order.total_price), writer_mail[0].body)
        self.assertFalse(any(message.to == [self.pending_writer.email] for message in mail.outbox))

        # Declining an assignment reopens the order without a second round of alerts.
        order.refresh_from_db()
        order.assign_to(self.writer)
        self.client.force_login(self.writer)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("orders:decline", args=[order.order_number]))
        self.assertEqual(alerts.count(), 1)

    def test_admin_created_order_with_offline_payment_is_clean_and_alerts_writers(self):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse("orders:admin_create"),
                {
                    "client": self.learner.pk, "course_level": self.level.pk, "unit": self.unit.pk,
                    "assignment_title": "Offline paid order", "assignment_description": "Paid by bank transfer.",
                    "word_count": 550, "referencing_style": "Harvard",
                    "deadline": (timezone.now() + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M"),
                    "priority": Order.Priority.STANDARD, "writer_rate_per_page": "8.00",
                    "delivery_workflow": Order.DeliveryWorkflow.ADMIN_REVIEW, "make_available": "on",
                },
            )

        order = Order.objects.get(assignment_title="Offline paid order")
        self.assertEqual((order.status, order.payment_status), (Order.Status.AVAILABLE, Order.PaymentStatus.PAID))
        payment = order.payments.get()
        # The manual payment used to be flagged as a duplicate because the
        # order was saved as paid before the payment was recorded.
        self.assertEqual(payment.attention_reason, "")
        self.assertFalse(AppNotification.objects.filter(kind=AppNotification.Kind.PAYMENT_NEEDS_REVIEW).exists())
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.writer, order=order, kind=AppNotification.Kind.ORDER_AVAILABLE).exists()
        )

    # Open bids when access ends -----------------------------------------------------

    def test_removing_approval_closes_open_bids(self):
        order = self.order()
        OrderBid.submit(order_id=order.pk, writer=self.writer)

        response = self.edit_writer(self.writer, is_writer_approved=False)

        self.assertRedirects(response, reverse("accounts:user_detail", args=[self.writer.pk]), fetch_redirect_response=False)
        bid = OrderBid.objects.get(order=order, writer=self.writer)
        self.assertEqual(bid.status, OrderBid.Status.NOT_SELECTED)
        self.assertEqual(bid.review_note, OrderBid.INELIGIBLE_NOTE)
        self.assertFalse(
            AppNotification.objects.filter(kind=AppNotification.Kind.WRITER_BID, order=order, read_at__isnull=True).exists()
        )

    def test_suspending_a_writer_closes_open_bids(self):
        order = self.order()
        OrderBid.submit(order_id=order.pk, writer=self.writer)

        self.edit_writer(self.writer, status="suspended")

        self.assertEqual(OrderBid.objects.get(order=order, writer=self.writer).status, OrderBid.Status.NOT_SELECTED)

    def test_an_unrelated_edit_keeps_open_bids(self):
        order = self.order()
        OrderBid.submit(order_id=order.pk, writer=self.writer)

        self.edit_writer(self.writer, first_name="Renamed")

        self.assertEqual(OrderBid.objects.get(order=order, writer=self.writer).status, OrderBid.Status.PENDING)
        self.assertFalse(AppNotification.objects.filter(kind=AppNotification.Kind.WRITER_APPROVED).exists())
