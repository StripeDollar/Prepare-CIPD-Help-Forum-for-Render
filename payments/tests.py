from datetime import timedelta
from decimal import Decimal
import hashlib
import hmac
import json
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from orders.models import Order

from .models import Payment, PaymentRefund, WriterPayout
from .services import (
    PaymentProviderError,
    PaymentVerificationError,
    create_payment,
    create_provider_checkout,
    verify_paystack_transaction,
)


@override_settings(SECURE_SSL_REDIRECT=False, STRIPE_SECRET_KEY="sk_test_example", PAYSTACK_SECRET_KEY="sk_test_paystack")
class PaymentWorkflowTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="payer@example.test",
            password="Strong!Pass123",
            first_name="Paying",
            last_name="Client",
            phone_number="+447700900010",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(course_level=level, code="3CO01", name="Business context")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Assessment",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )
        self.payment = Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
        )

    def test_verified_payment_marks_order_paid_and_available(self):
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        payment = self.payment.mark_succeeded("pi_test_123", {"source": "test"})

        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(payment.receipt_number, f"RCT-{payment.pk:06d}")
        self.assertEqual(payment.invoice_number, f"INV-{payment.pk:06d}")
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)

    @override_settings(STRIPE_SECRET_KEY="sk_test_example")
    @patch("stripe.checkout.Session.create")
    def test_stripe_checkout_records_provider_session(self, create_session):
        create_session.return_value = type("Session", (), {"id": "cs_test_123", "url": "https://checkout.stripe.test/session"})()

        checkout_url = create_provider_checkout(self.payment, "https://app.test/success", "https://app.test/cancel")

        self.payment.refresh_from_db()
        self.assertEqual(checkout_url, "https://checkout.stripe.test/session")
        self.assertEqual(self.payment.checkout_reference, "cs_test_123")
        self.assertEqual(self.payment.status, Payment.Status.PROCESSING)
        kwargs = create_session.call_args.kwargs
        self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], 1200)
        self.assertEqual(kwargs["line_items"][0]["price_data"]["currency"], "gbp")
        self.assertEqual(kwargs["metadata"]["payment_id"], str(self.payment.pk))

    @override_settings(STRIPE_SECRET_KEY="sk_test_example")
    @patch("stripe.checkout.Session.create")
    def test_stripe_checkout_supports_eur_and_usd_quotes(self, create_session):
        for currency, expected_minor_units in (
            (Payment.Currency.EUR, 1400),
            (Payment.Currency.USD, 1600),
        ):
            with self.subTest(currency=currency):
                self.order.reprice_for_currency(currency)
                self.order.refresh_from_db()
                payment = Payment.objects.create(
                    order=self.order,
                    client=self.client_user,
                    provider=Payment.Provider.STRIPE,
                    amount=self.order.total_price,
                    currency=currency,
                )
                create_session.return_value = type(
                    "Session",
                    (),
                    {
                        "id": f"cs_test_{currency.lower()}",
                        "url": f"https://checkout.stripe.test/{currency.lower()}",
                    },
                )()

                create_provider_checkout(payment, "https://app.test/success", "https://app.test/cancel")

                kwargs = create_session.call_args.kwargs
                self.assertEqual(kwargs["line_items"][0]["price_data"]["currency"], currency.lower())
                self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], expected_minor_units)

    @override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
    @patch("payments.notifications.send_payment_confirmation_once")
    @patch("stripe.Webhook.construct_event")
    def test_stripe_webhook_verifies_total_before_fulfillment(self, construct_event, notify):
        self.payment.checkout_reference = "cs_test_123"
        self.payment.status = Payment.Status.PROCESSING
        self.payment.save(update_fields=["checkout_reference", "status", "updated_at"])
        construct_event.return_value = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_123",
                    "metadata": {"payment_id": str(self.payment.pk)},
                    "amount_total": 1200,
                    "currency": "gbp",
                    "payment_status": "paid",
                    "payment_intent": "pi_test_123",
                }
            },
        }

        response = self.client.post(reverse("payments:stripe_webhook"), data=b"{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="test")

        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        notify.assert_called_once()

    @override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
    @patch("stripe.Webhook.construct_event")
    def test_stripe_webhook_rejects_mismatched_total(self, construct_event):
        self.payment.checkout_reference = "cs_test_123"
        self.payment.status = Payment.Status.PROCESSING
        self.payment.save(update_fields=["checkout_reference", "status", "updated_at"])
        construct_event.return_value = {
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_123",
                    "metadata": {"payment_id": str(self.payment.pk)},
                    "amount_total": 1,
                    "currency": "gbp",
                    "payment_status": "paid",
                }
            },
        }

        response = self.client.post(reverse("payments:stripe_webhook"), data=b"{}", content_type="application/json", HTTP_STRIPE_SIGNATURE="test")

        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PROCESSING)

    def test_cancelled_order_cannot_start_checkout_or_create_payment(self):
        self.order.status = Order.Status.CANCELLED
        self.order.save(update_fields=["status", "updated_at"])
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.STRIPE, "currency": Payment.Currency.GBP},
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PENDING)
        with self.assertRaises(PaymentProviderError):
            create_payment(self.order, Payment.Provider.STRIPE)

    @patch("payments.views.create_provider_checkout")
    @patch("payments.views.create_payment")
    def test_processing_stripe_checkout_is_reused_without_creating_a_second_session(self, create_payment_mock, create_checkout):
        self.payment.status = Payment.Status.PROCESSING
        self.payment.checkout_reference = "cs_existing"
        self.payment.checkout_url = "https://checkout.stripe.test/existing"
        self.payment.save(update_fields=["status", "checkout_reference", "checkout_url", "updated_at"])
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.STRIPE, "currency": Payment.Currency.GBP},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.payment.checkout_url)
        create_payment_mock.assert_not_called()
        create_checkout.assert_not_called()
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.checkout_reference, "cs_existing")

    def make_paystack_payment(self):
        self.order.reprice_for_currency(Payment.Currency.USD)
        self.order.refresh_from_db()
        return Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.PAYSTACK,
            amount=self.order.total_price,
            currency=Payment.Currency.USD,
        )

    def test_checkout_accepts_stripe_and_paystack_with_server_side_currency_rules(self):
        self.client.force_login(self.client_user)
        checkout_url = reverse("payments:checkout", args=[self.order.order_number])

        response = self.client.get(checkout_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["form"].fields["provider"].choices,
            [
                (Payment.Provider.STRIPE, "Stripe"),
                (Payment.Provider.PAYSTACK, "Paystack"),
            ],
        )

        for provider in ("payoneer", Payment.Provider.MANUAL):
            with self.subTest(provider=provider):
                rejected = self.client.post(checkout_url, {"provider": provider, "currency": Payment.Currency.GBP})
                self.assertEqual(rejected.status_code, 200)
                self.assertContains(rejected, "Select a valid choice")
                with self.assertRaisesRegex(PaymentProviderError, "Stripe or Paystack"):
                    create_payment(self.order, provider, Payment.Currency.GBP)

        rejected_currency = self.client.post(
            checkout_url,
            {"provider": Payment.Provider.PAYSTACK, "currency": Payment.Currency.GBP},
        )
        self.assertEqual(rejected_currency.status_code, 200)
        self.assertContains(rejected_currency, "Choose a currency supported by the selected payment method")
        with self.assertRaisesRegex(PaymentProviderError, "Paystack supports USD"):
            create_payment(self.order, Payment.Provider.PAYSTACK, Payment.Currency.GBP)
        with self.assertRaisesRegex(PaymentProviderError, "must match the order currency"):
            create_payment(self.order, Payment.Provider.STRIPE, Payment.Currency.USD)

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_paystack")
    @patch("payments.services._paystack_api_request")
    def test_paystack_checkout_initializes_a_usd_hosted_session(self, api_request):
        payment = self.make_paystack_payment()
        reference = f"payment-{payment.pk}"
        api_request.return_value = {
            "authorization_url": "https://checkout.paystack.com/test-session",
            "reference": reference,
        }

        checkout_url = create_provider_checkout(payment, "https://app.test/paystack/return", "https://app.test/cancel")

        payment.refresh_from_db()
        self.assertEqual(checkout_url, "https://checkout.paystack.com/test-session")
        self.assertEqual(payment.checkout_reference, reference)
        self.assertEqual(payment.status, Payment.Status.PROCESSING)
        method, path, payload = api_request.call_args.args
        self.assertEqual((method, path), ("POST", "/transaction/initialize"))
        self.assertEqual(payload["amount"], "1600")
        self.assertEqual(payload["currency"], "USD")
        self.assertEqual(payload["reference"], reference)
        self.assertEqual(json.loads(payload["metadata"])["payment_id"], str(payment.pk))

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_paystack")
    @patch("payments.services._paystack_api_request")
    def test_paystack_transaction_verification_requires_matching_usd_amount_and_reference(self, api_request):
        payment = self.make_paystack_payment()
        payment.checkout_reference = f"payment-{payment.pk}"
        payment.status = Payment.Status.PROCESSING
        payment.save(update_fields=["checkout_reference", "status", "updated_at"])
        api_request.return_value = {
            "id": 123456,
            "status": "success",
            "reference": payment.checkout_reference,
            "amount": 1600,
            "currency": "USD",
            "channel": "card",
        }

        verified = verify_paystack_transaction(payment, payment.checkout_reference)

        self.assertEqual(verified["provider_reference"], "paystack:123456")
        self.assertEqual(verified["provider_payload"]["reference"], payment.checkout_reference)
        self.assertEqual(api_request.call_args.args, ("GET", f"/transaction/verify/{payment.checkout_reference}"))

        api_request.return_value["amount"] = 1
        with self.assertRaises(PaymentVerificationError):
            verify_paystack_transaction(payment, payment.checkout_reference)

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_paystack")
    @patch("payments.views.send_payment_confirmation_once")
    @patch("payments.views.verify_paystack_transaction")
    def test_paystack_webhook_requires_valid_signature_and_authoritative_verification(self, verify_transaction, notify):
        payment = self.make_paystack_payment()
        payment.checkout_reference = f"payment-{payment.pk}"
        payment.status = Payment.Status.PROCESSING
        payment.save(update_fields=["checkout_reference", "status", "updated_at"])
        verify_transaction.return_value = {
            "provider_reference": "paystack:123456",
            "provider_payload": {"transaction_id": "123456", "reference": payment.checkout_reference},
        }
        body = json.dumps({"event": "charge.success", "data": {"reference": payment.checkout_reference}}).encode("utf-8")
        signature = hmac.new(b"sk_test_paystack", body, hashlib.sha512).hexdigest()

        response = self.client.post(
            reverse("payments:paystack_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE=signature,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(verify_transaction.call_args.args, (payment, payment.checkout_reference))
        payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(payment.provider_reference, "paystack:123456")
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        notify.assert_called_once()

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_paystack")
    @patch("payments.views.verify_paystack_transaction")
    def test_paystack_webhook_rejects_an_invalid_signature_before_verification(self, verify_transaction):
        payment = self.make_paystack_payment()
        payment.checkout_reference = f"payment-{payment.pk}"
        payment.status = Payment.Status.PROCESSING
        payment.save(update_fields=["checkout_reference", "status", "updated_at"])
        body = json.dumps({"event": "charge.success", "data": {"reference": payment.checkout_reference}}).encode("utf-8")

        response = self.client.post(
            reverse("payments:paystack_webhook"),
            data=body,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE="not-valid",
        )

        self.assertEqual(response.status_code, 400)
        verify_transaction.assert_not_called()

    def test_legacy_payoneer_records_remain_readable_but_cannot_resume_checkout(self):
        legacy_payment = Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider="payoneer",
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference="legacy-checkout",
            checkout_url="https://legacy.example.test/checkout",
        )
        self.assertEqual(legacy_payment.provider_label, "Legacy provider")
        with self.assertRaisesRegex(PaymentProviderError, "Stripe or Paystack"):
            create_provider_checkout(legacy_payment, "https://app.test/success", "https://app.test/cancel")

        self.client.force_login(self.client_user)
        response = self.client.post(
            reverse("payments:checkout", args=[self.order.order_number]),
            {"provider": Payment.Provider.STRIPE, "currency": Payment.Currency.GBP},
        )
        self.assertRedirects(response, reverse("payments:detail", args=[legacy_payment.pk]), fetch_redirect_response=False)
        self.assertNotEqual(response["Location"], legacy_payment.checkout_url)

    def test_payoneer_webhook_route_is_removed(self):
        with self.assertRaises(NoReverseMatch):
            reverse("payments:payoneer_webhook")


@override_settings(SECURE_SSL_REDIRECT=False)
class PaymentAdministrationTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Admin",
            last_name="User",
            phone_number="+447700900101",
            country=Country.UNITED_KINGDOM,
        )
        self.client_user = User.objects.create_user(
            email="client@example.test",
            password="Strong!Pass123",
            first_name="Client",
            last_name="User",
            phone_number="+447700900102",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.other_client = User.objects.create_user(
            email="other@example.test",
            password="Strong!Pass123",
            first_name="Other",
            last_name="Client",
            phone_number="+447700900103",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Organisational performance")
        self.order = self.make_order(self.client_user, "Client order")
        self.other_order = self.make_order(self.other_client, "Other client order")
        self.payment = self.make_settled_payment(self.order, "pi_admin_1")
        self.other_payment = self.make_settled_payment(self.other_order, "pi_admin_2")

    def make_order(self, client, title):
        return Order.objects.create(
            client=client,
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )

    def make_settled_payment(self, order, reference):
        payment = Payment.objects.create(
            order=order,
            client=order.client,
            provider=Payment.Provider.STRIPE,
            amount=order.total_price,
        )
        return payment.mark_succeeded(reference, {"source": "test"})

    def test_administrator_can_filter_payment_list_by_client_and_order(self):
        self.client.force_login(self.admin_user)

        response = self.client.get(
            reverse("payments:list"),
            {"client_email": self.client_user.email, "order_number": self.order.order_number},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["payments"]), [self.payment])

    def test_client_payment_list_is_limited_to_their_own_payments(self):
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("payments:list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["payments"]), [self.payment])
        self.assertIsNone(response.context["payment_filter_form"])

    def test_client_payment_list_includes_orders_without_a_started_checkout(self):
        unpaid_order = self.make_order(self.client_user, "Unpaid client order")
        processing_order = self.make_order(self.client_user, "Processing client order")
        other_unpaid_order = self.make_order(self.other_client, "Other unpaid client order")
        Payment.objects.create(
            order=processing_order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=processing_order.total_price,
            status=Payment.Status.PROCESSING,
        )
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("payments:list"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["unpaid_orders"]), [unpaid_order])
        self.assertNotIn(other_unpaid_order, response.context["unpaid_orders"])
        self.assertNotIn(processing_order, response.context["unpaid_orders"])

    def test_non_administrator_cannot_open_report_or_refund_another_payment(self):
        self.client.force_login(self.client_user)

        report_response = self.client.get(reverse("payments:report"))
        refund_response = self.client.get(reverse("payments:refund", args=[self.payment.pk]))
        other_payment_response = self.client.get(reverse("payments:detail", args=[self.other_payment.pk]))

        self.assertEqual(report_response.status_code, 403)
        self.assertEqual(refund_response.status_code, 403)
        self.assertEqual(other_payment_response.status_code, 404)

    def test_admin_records_partial_and_final_refunds_without_exceeding_balance(self):
        self.client.force_login(self.admin_user)
        refund_url = reverse("payments:refund", args=[self.payment.pk])

        overpayment = self.client.post(
            refund_url,
            {
                "amount": "14.01",
                "provider_reference": "re_over_limit",
                "reason": "Test reconciliation",
                "confirmation": "on",
            },
        )
        self.assertEqual(overpayment.status_code, 200)
        self.assertContains(overpayment, "exceeds the remaining refundable amount")
        self.assertFalse(PaymentRefund.objects.exists())

        partial = self.client.post(
            refund_url,
            {
                "amount": "4.00",
                "provider_reference": "re_partial",
                "reason": "Client cancellation adjustment",
                "confirmation": "on",
            },
        )
        self.assertRedirects(partial, reverse("payments:detail", args=[self.payment.pk]), fetch_redirect_response=False)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.PARTIALLY_REFUNDED)
        self.assertEqual(self.payment.refunded_amount, Decimal("4.00"))
        self.assertEqual(self.payment.refundable_amount, Decimal("8.00"))
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PARTIALLY_REFUNDED)

        final = self.client.post(
            refund_url,
            {
                "amount": "8.00",
                "provider_reference": "re_final",
                "reason": "Remaining balance refunded",
                "confirmation": "on",
            },
        )
        self.assertRedirects(final, reverse("payments:detail", args=[self.payment.pk]), fetch_redirect_response=False)
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.REFUNDED)
        self.assertEqual(self.payment.refunded_amount, Decimal("12.00"))
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.REFUNDED)

    def test_duplicate_provider_refund_reference_is_rejected(self):
        self.payment.record_refund(
            amount="2.00",
            provider_reference="re_duplicate",
            reason="First reconciliation",
            recorded_by=self.admin_user,
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("payments:refund", args=[self.other_payment.pk]),
            {
                "amount": "2.00",
                "provider_reference": "re_duplicate",
                "reason": "Duplicate reference",
                "confirmation": "on",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already been recorded")
        self.assertEqual(PaymentRefund.objects.filter(provider_reference="re_duplicate").count(), 1)

    def test_report_aggregates_refunds_and_can_export_csv(self):
        self.payment.record_refund(
            amount="4.00",
            provider_reference="re_report",
            reason="Report fixture",
            recorded_by=self.admin_user,
        )
        self.client.force_login(self.admin_user)
        report_url = reverse("payments:report")

        response = self.client.get(report_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["metrics"]["settled_count"], 2)
        self.assertEqual(response.context["metrics"]["gross_revenue"], Decimal("24.00"))
        self.assertEqual(response.context["metrics"]["refund_total"], Decimal("4.00"))
        self.assertEqual(response.context["metrics"]["net_revenue"], Decimal("20.00"))

        export = self.client.get(report_url, {"export": "csv"})
        self.assertEqual(export.status_code, 200)
        self.assertEqual(export["Content-Type"], "text/csv")
        self.assertIn(self.payment.receipt_number, export.content.decode())
        self.assertIn("20.00", export.content.decode())

    def test_report_keeps_mixed_currency_revenue_in_separate_totals(self):
        usd_order = self.make_order(self.client_user, "USD client order")
        usd_order.reprice_for_currency(Payment.Currency.USD)
        usd_order.refresh_from_db()
        usd_payment = Payment.objects.create(
            order=usd_order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=usd_order.total_price,
            currency=Payment.Currency.USD,
        ).mark_succeeded("pi_usd_1", {"source": "test"})
        self.client.force_login(self.admin_user)

        response = self.client.get(reverse("payments:report"))

        self.assertEqual(response.status_code, 200)
        totals = {entry["currency"]: entry for entry in response.context["metrics"]["currency_totals"]}
        self.assertEqual(totals[Payment.Currency.GBP]["gross"], Decimal("24.00"))
        self.assertEqual(totals[Payment.Currency.USD]["gross"], Decimal("16.00"))
        self.assertEqual(response.context["metrics"]["gross_revenue"], Decimal("24.00"))
        self.assertEqual(usd_payment.status, Payment.Status.SUCCEEDED)

    def test_invoice_and_receipt_are_printable_and_access_limited_to_payment_client_or_admin(self):
        self.client.force_login(self.client_user)

        invoice_response = self.client.get(reverse("payments:invoice", args=[self.payment.pk]))
        receipt_response = self.client.get(reverse("payments:receipt", args=[self.payment.pk]))
        self.assertEqual(invoice_response.status_code, 200)
        self.assertContains(invoice_response, self.payment.invoice_number)
        self.assertContains(
            invoice_response,
            'rel="icon" type="image/png" sizes="512x512" href="/static/images/brand/cipd-help-forum-favicon.png"',
        )
        self.assertEqual(receipt_response.status_code, 200)
        self.assertContains(receipt_response, self.payment.receipt_number)

        self.client.force_login(self.other_client)
        denied = self.client.get(reverse("payments:receipt", args=[self.payment.pk]))
        self.assertEqual(denied.status_code, 404)


@override_settings(SECURE_SSL_REDIRECT=False)
class WriterPayoutTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="payout-admin@example.test",
            password="Strong!Pass123",
            first_name="Payout",
            last_name="Admin",
            phone_number="+447700900201",
            country=Country.UNITED_KINGDOM,
        )
        self.client_user = User.objects.create_user(
            email="payout-client@example.test",
            password="Strong!Pass123",
            first_name="Payout",
            last_name="Client",
            phone_number="+447700900202",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.writer = User.objects.create_user(
            email="payout-writer@example.test",
            password="Strong!Pass123",
            first_name="Payout",
            last_name="Writer",
            phone_number="+447700900203",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
            is_writer_approved=True,
        )
        self.other_writer = User.objects.create_user(
            email="other-payout-writer@example.test",
            password="Strong!Pass123",
            first_name="Other",
            last_name="Writer",
            phone_number="+447700900204",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
            is_writer_approved=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=7)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="7CO01", name="Work and working lives")
        self.completed_order = self.make_order("Completed assignment", completed=True)

    def make_order(self, title, *, completed=False, writer_rate=Decimal("8.00")):
        order = Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            writer_rate_per_page=writer_rate,
        )
        order.payment_status = Order.PaymentStatus.PAID
        order.status = Order.Status.AVAILABLE
        order.save(update_fields=["payment_status", "status", "updated_at"])
        order.assign_to(self.writer)
        if completed:
            order.status = Order.Status.COMPLETED
            order.completed_at = timezone.now()
            order.save(update_fields=["status", "completed_at", "updated_at"])
        return order

    def test_ensure_for_order_creates_one_pending_payout_for_eligible_completed_order(self):
        # PostgreSQL rejects ``FOR UPDATE`` queries that include the nullable
        # assigned-writer outer join. Capture the first order lookup so this
        # stays an order-only lock on every supported database backend.
        with CaptureQueriesContext(connection) as queries:
            payout = WriterPayout.ensure_for_order(self.completed_order)
        second_call = WriterPayout.ensure_for_order(self.completed_order)

        self.assertIsNotNone(payout)
        self.assertEqual(payout.pk, second_call.pk)
        self.assertEqual(payout.writer, self.writer)
        self.assertEqual(payout.amount, self.completed_order.writer_total)
        self.assertEqual(payout.currency, "GBP")
        self.assertEqual(payout.status, WriterPayout.Status.PENDING)
        self.assertEqual(WriterPayout.objects.count(), 1)
        order_lock_queries = [
            query["sql"]
            for query in queries.captured_queries
            if "SELECT" in query["sql"].upper() and "orders_order" in query["sql"]
        ]
        self.assertTrue(order_lock_queries)
        self.assertNotIn(" JOIN ", order_lock_queries[0].upper())

    def test_ensure_for_order_rejects_incomplete_or_unpriced_orders(self):
        incomplete = self.make_order("In progress assignment")
        no_writer_total = self.make_order("No writer total", completed=True, writer_rate=None)

        self.assertIsNone(WriterPayout.ensure_for_order(incomplete))
        self.assertIsNone(WriterPayout.ensure_for_order(no_writer_total))
        self.assertFalse(WriterPayout.objects.exists())

    def test_model_rejects_wrong_writer_and_non_completed_order(self):
        with self.assertRaises(ValidationError):
            WriterPayout.objects.create(
                order=self.completed_order,
                writer=self.other_writer,
                amount=self.completed_order.writer_total,
            )

        incomplete = self.make_order("Not complete")
        with self.assertRaises(ValidationError):
            WriterPayout.objects.create(
                order=incomplete,
                writer=self.writer,
                amount=incomplete.writer_total,
            )

    def test_manual_reconciliation_requires_admin_reference_and_becomes_immutable_when_paid(self):
        payout = WriterPayout.ensure_for_order(self.completed_order)

        with self.assertRaises(ValueError):
            payout.transition_to(
                status=WriterPayout.Status.PAID,
                actor=self.writer,
                payout_reference="manual-transfer-1",
            )

        payout.transition_to(
            status=WriterPayout.Status.ON_HOLD,
            actor=self.admin_user,
            hold_reason="Awaiting confirmed bank details.",
        )
        payout.refresh_from_db()
        self.assertEqual(payout.status, WriterPayout.Status.ON_HOLD)
        self.assertEqual(payout.hold_reason, "Awaiting confirmed bank details.")
        self.assertIsNone(payout.paid_at)

        payout.transition_to(
            status=WriterPayout.Status.PAID,
            actor=self.admin_user,
            payout_reference="manual-transfer-1",
        )
        payout.refresh_from_db()
        self.assertEqual(payout.status, WriterPayout.Status.PAID)
        self.assertEqual(payout.payout_reference, "manual-transfer-1")
        self.assertEqual(payout.recorded_by, self.admin_user)
        self.assertIsNotNone(payout.paid_at)

        with self.assertRaises(ValueError):
            payout.transition_to(status=WriterPayout.Status.PENDING, actor=self.admin_user)

    def test_writer_history_is_scoped_and_admin_can_reconcile_from_custom_view(self):
        payout = WriterPayout.ensure_for_order(self.completed_order)
        other_order = self.make_order("Other writer completed", completed=True)
        other_order.assigned_writer = self.other_writer
        other_order.save(update_fields=["assigned_writer", "updated_at"])
        other_payout = WriterPayout.ensure_for_order(other_order)

        self.client.force_login(self.writer)
        history = self.client.get(reverse("payments:writer_payout_history"))
        self.assertEqual(history.status_code, 200)
        self.assertEqual(list(history.context["payouts"]), [payout])

        self.client.force_login(self.admin_user)
        writer_only_denied = self.client.get(reverse("payments:writer_payout_history"))
        self.assertEqual(writer_only_denied.status_code, 403)

        listing = self.client.get(reverse("payments:writer_payout_admin_list"), {"writer_email": self.writer.email})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(list(listing.context["payouts"]), [payout])

        response = self.client.post(
            reverse("payments:writer_payout_manage", args=[payout.pk]),
            {
                "status": WriterPayout.Status.PAID,
                "hold_reason": "",
                "payout_reference": "manual-transfer-view",
                "confirmation": "on",
            },
        )
        self.assertRedirects(response, reverse("payments:writer_payout_admin_list"), fetch_redirect_response=False)
        payout.refresh_from_db()
        self.assertEqual(payout.status, WriterPayout.Status.PAID)
        self.assertEqual(payout.recorded_by, self.admin_user)
        self.assertNotEqual(other_payout.writer, self.writer)
