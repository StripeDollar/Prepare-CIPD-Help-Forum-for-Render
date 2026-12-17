"""Reliability tests for checkout recovery, late payments and payout holds."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification
from orders.models import Order

from .models import Payment, WriterPayout
from .services import CHECKOUT_CANCELLED, CHECKOUT_PAID, CHECKOUT_STILL_OPEN, release_checkout


def stripe_session(payment, *, status="complete", payment_status="paid", amount=None):
    return {
        "id": payment.checkout_reference,
        "status": status,
        "payment_status": payment_status,
        "metadata": {"payment_id": str(payment.pk)},
        "amount_total": int(payment.amount * 100) if amount is None else amount,
        "currency": payment.currency.lower(),
        "payment_intent": f"pi_{payment.pk}",
    }


@override_settings(
    SECURE_SSL_REDIRECT=False,
    STRIPE_SECRET_KEY="sk_test_example",
    STRIPE_WEBHOOK_SECRET="whsec_test",
    PAYSTACK_SECRET_KEY="sk_test_paystack",
)
class CheckoutRecoveryTests(TestCase):
    def setUp(self):
        self.learner = User.objects.create_user(
            email="learner@example.test",
            password="Strong!Pass123",
            first_name="Lena",
            last_name="Learner",
            phone_number="+447700905001",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.admin = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Ada",
            last_name="Admin",
            phone_number="+447700905002",
            country=Country.UNITED_KINGDOM,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(course_level=level, code="3CO01", name="Business context")
        self.order = Order.objects.create(
            client=self.learner,
            course_level=level,
            unit=unit,
            assignment_title="Assessment",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )
        self.payment = self.open_stripe_checkout("cs_open_1")

    def open_stripe_checkout(self, reference):
        return Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference=reference,
            checkout_url=f"https://checkout.stripe.test/{reference}",
        )

    @patch("payments.views.retrieve_stripe_session")
    def test_return_page_confirms_payment_when_the_webhook_is_late(self, retrieve):
        retrieve.return_value = stripe_session(self.payment)
        self.client.force_login(self.learner)

        response = self.client.get(
            reverse("payments:detail", args=[self.payment.pk]),
            {"provider": "success", "session_id": self.payment.checkout_reference},
        )

        self.assertRedirects(response, reverse("payments:detail", args=[self.payment.pk]), fetch_redirect_response=False)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.learner, kind=AppNotification.Kind.PAYMENT_CONFIRMED).exists()
        )
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.PAYMENT_CONFIRMED).exists()
        )

    @patch("payments.views.retrieve_stripe_session")
    def test_return_page_ignores_a_session_id_for_another_payment(self, retrieve):
        self.client.force_login(self.learner)

        self.client.get(reverse("payments:detail", args=[self.payment.pk]), {"provider": "success", "session_id": "cs_other"})

        retrieve.assert_not_called()
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PROCESSING)

    @patch("stripe.Webhook.construct_event")
    def test_expired_stripe_session_frees_the_order_for_a_new_checkout(self, construct_event):
        construct_event.return_value = {
            "type": "checkout.session.expired",
            "data": {"object": stripe_session(self.payment, status="expired", payment_status="unpaid")},
        }

        response = self.client.post(reverse("payments:stripe_webhook"), data=b"{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="t")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.CANCELLED)

    @patch("stripe.Webhook.construct_event")
    def test_unknown_stripe_session_is_acknowledged_without_changes(self, construct_event):
        construct_event.return_value = {
            "type": "checkout.session.completed",
            "data": {"object": {"id": "cs_elsewhere", "metadata": {}, "payment_status": "paid"}},
        }

        response = self.client.post(reverse("payments:stripe_webhook"), data=b"{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="t")

        self.assertEqual(response.status_code, 200)

    @patch("stripe.checkout.Session.expire")
    @patch("payments.services.retrieve_stripe_session")
    def test_open_session_is_expired_with_stripe_and_closed(self, retrieve, expire):
        retrieve.return_value = stripe_session(self.payment, status="open", payment_status="unpaid")

        outcome = release_checkout(self.payment, reason="test")

        self.assertEqual(outcome, CHECKOUT_CANCELLED)
        expire.assert_called_once_with("cs_open_1")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.CANCELLED)

    @patch("payments.services.retrieve_stripe_session")
    def test_closing_a_checkout_that_was_actually_paid_settles_it_instead(self, retrieve):
        retrieve.return_value = stripe_session(self.payment)

        outcome = release_checkout(self.payment, reason="test")

        self.assertEqual(outcome, CHECKOUT_PAID)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)

    @patch("payments.views.create_provider_checkout", return_value="https://checkout.paystack.com/new")
    @patch("stripe.checkout.Session.expire")
    @patch("payments.services.retrieve_stripe_session")
    def test_learner_can_switch_method_while_a_checkout_is_open(self, retrieve, expire, create_checkout):
        retrieve.return_value = stripe_session(self.payment, status="open", payment_status="unpaid")
        self.client.force_login(self.learner)

        response = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.PAYSTACK, "currency": Payment.Currency.USD},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "https://checkout.paystack.com/new")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.CANCELLED)
        self.assertTrue(Payment.objects.filter(order=self.order, provider=Payment.Provider.PAYSTACK).exists())

    @patch("payments.views.create_provider_checkout", return_value="https://checkout.stripe.test/fresh")
    @patch("payments.services.retrieve_stripe_session")
    def test_stale_stripe_link_is_replaced_instead_of_reused(self, retrieve, create_checkout):
        retrieve.return_value = stripe_session(self.payment, status="expired", payment_status="unpaid")
        Payment.objects.filter(pk=self.payment.pk).update(updated_at=timezone.now() - timedelta(hours=25))
        self.client.force_login(self.learner)

        response = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.STRIPE, "currency": Payment.Currency.GBP},
        )

        self.assertEqual(response["Location"], "https://checkout.stripe.test/fresh")
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.CANCELLED)

    @patch("stripe.checkout.Session.expire")
    @patch("payments.services.retrieve_stripe_session")
    def test_learner_can_cancel_an_open_checkout(self, retrieve, expire):
        retrieve.return_value = stripe_session(self.payment, status="open", payment_status="unpaid")
        self.client.force_login(self.learner)

        response = self.client.post(reverse("payments:cancel_checkout", args=[self.payment.pk]))

        self.assertRedirects(response, reverse("payments:checkout", args=[self.order.order_number]), fetch_redirect_response=False)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.CANCELLED)

    @patch("payments.services.retrieve_stripe_session", side_effect=__import__("payments.services", fromlist=["x"]).PaymentProviderUnavailable("down"))
    def test_checkout_stays_open_when_the_provider_cannot_be_reached(self, retrieve):
        self.client.force_login(self.learner)

        self.client.post(reverse("payments:cancel_checkout", args=[self.payment.pk]))

        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PROCESSING)

    @patch("payments.services._paystack_api_request")
    def test_abandoned_paystack_checkout_is_closed(self, api_request):
        self.order.reprice_for_currency(Payment.Currency.USD)
        self.payment.mark_cancelled("switch")
        paystack = Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.PAYSTACK,
            amount=self.order.total_price,
            currency=Payment.Currency.USD,
            status=Payment.Status.PROCESSING,
            checkout_reference="payment-x",
        )
        api_request.return_value = {"status": "abandoned", "reference": "payment-x"}

        self.assertEqual(release_checkout(paystack, reason="test"), CHECKOUT_CANCELLED)

        api_request.return_value = {"status": "ongoing", "reference": "payment-x"}
        paystack.status = Payment.Status.PROCESSING
        paystack.save(update_fields=["status"])
        self.assertEqual(release_checkout(paystack, reason="test"), CHECKOUT_STILL_OPEN)

    def test_late_payment_on_an_already_paid_order_is_flagged_not_applied_twice(self):
        first = self.payment
        first.mark_succeeded("pi_first", {})
        late = Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.CANCELLED,
            checkout_reference="cs_late",
        )

        with self.captureOnCommitCallbacks(execute=True):
            late.mark_succeeded("pi_late", {})

        late.refresh_from_db()
        self.assertEqual(late.status, Payment.Status.SUCCEEDED)
        self.assertIn("already paid", late.attention_reason)
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.PAYMENT_NEEDS_REVIEW).exists()
        )

    def test_payment_after_cancellation_is_flagged_and_order_stays_cancelled(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.CANCELLED)

        self.payment.mark_succeeded("pi_after_cancel", {})

        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CANCELLED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.assertIn("cancelled", self.payment.attention_reason)

    def test_settling_one_checkout_closes_any_other_open_checkout(self):
        other = self.open_stripe_checkout("cs_open_2")

        self.payment.mark_succeeded("pi_ok", {})

        other.refresh_from_db()
        self.assertEqual(other.status, Payment.Status.CANCELLED)

    @override_settings(STRIPE_SECRET_KEY="", PAYSTACK_SECRET_KEY="")
    def test_checkout_explains_when_no_online_method_is_configured(self):
        self.payment.mark_cancelled("reset")
        self.client.force_login(self.learner)

        page = self.client.get(reverse("payments:checkout", args=[self.order.order_number]))
        post = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.STRIPE, "currency": Payment.Currency.GBP},
        )

        self.assertContains(page, "Online payment is not available right now")
        self.assertEqual(post.status_code, 302)
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)

    def test_admin_payment_list_shows_setup_health(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse("payments:list"))

        self.assertContains(response, "Stripe webhook")
        self.assertNotContains(response, "sk_test_example")


@override_settings(SECURE_SSL_REDIRECT=False)
class PayoutSafeguardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Ada",
            last_name="Admin",
            phone_number="+447700906001",
            country=Country.UNITED_KINGDOM,
        )
        self.learner = User.objects.create_user(
            email="learner@example.test", password="Strong!Pass123", first_name="L", last_name="L",
            phone_number="+447700906002", country=Country.UNITED_KINGDOM, role=UserRole.CLIENT, is_email_verified=True,
        )
        self.writer = User.objects.create_user(
            email="writer@example.test", password="Strong!Pass123", first_name="W", last_name="W",
            phone_number="+447700906003", country=Country.UNITED_KINGDOM, role=UserRole.WRITER, is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Organisational performance")
        self.order = Order.objects.create(
            client=self.learner, course_level=level, unit=unit, assignment_title="Report",
            assignment_description="Brief.", word_count=275, referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )
        payment = Payment.objects.create(order=self.order, client=self.learner, provider=Payment.Provider.STRIPE, amount=self.order.total_price)
        self.payment = payment.mark_succeeded("pi_payout", {})
        Order.objects.filter(pk=self.order.pk).update(
            status=Order.Status.COMPLETED, assigned_writer=self.writer, writer_total=Decimal("6.00"), completed_at=timezone.now()
        )
        self.order.refresh_from_db()
        self.payout = WriterPayout.ensure_for_order(self.order)

    def test_refund_puts_a_pending_writer_payout_on_hold(self):
        self.payment.record_refund(amount=Decimal("5.00"), provider_reference="re_1", reason="Partial", recorded_by=self.admin)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.status, WriterPayout.Status.ON_HOLD)
        self.assertIn("refund", self.payout.hold_reason.lower())

    def test_refund_after_writer_was_paid_alerts_administrators(self):
        self.payout.transition_to(status=WriterPayout.Status.PAID, actor=self.admin, payout_reference="BANK-1")

        with self.captureOnCommitCallbacks(execute=True):
            self.payment.record_refund(amount=Decimal("5.00"), provider_reference="re_2", reason="Partial", recorded_by=self.admin)

        self.payout.refresh_from_db()
        self.assertEqual(self.payout.status, WriterPayout.Status.PAID)
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.admin, kind=AppNotification.Kind.PAYMENT_NEEDS_REVIEW).exists()
        )

    def test_writer_is_notified_when_payout_is_paid(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("payments:writer_payout_manage", args=[self.payout.pk]),
            {"status": WriterPayout.Status.PAID, "payout_reference": "BANK-2", "hold_reason": "", "confirmation": "on"},
        )

        self.assertEqual(response.status_code, 302)
        notice = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.PAYOUT_UPDATED)
        self.assertIn("BANK-2", notice.body)
