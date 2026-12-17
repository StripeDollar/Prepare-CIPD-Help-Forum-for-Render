"""Learners who pay outside the website: notices, verification and confirmation."""

import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification
from orders.models import Order

from .models import ExternalPaymentClaim, Payment

MEDIA_ROOT = tempfile.mkdtemp(prefix="payment-notices-")


def receipt(name="receipt.png", content=b"\x89PNG\r\n\x1a\nreceipt"):
    return SimpleUploadedFile(name, content, content_type="image/png")


@override_settings(
    SECURE_SSL_REDIRECT=False,
    MEDIA_ROOT=MEDIA_ROOT,
    STRIPE_SECRET_KEY="sk_test_example",
    ADMIN_EMAIL="",
)
class PaymentNoticeTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)

    def setUp(self):
        self.learner = self.make_user("learner@example.test", "+447700906001", UserRole.CLIENT)
        self.other_learner = self.make_user("other@example.test", "+447700906002", UserRole.CLIENT)
        self.writer = self.make_user("writer@example.test", "+447700906003", UserRole.WRITER)
        self.admin = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Ada",
            last_name="Admin",
            phone_number="+447700906004",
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

    def notice_data(self, **overrides):
        data = {
            "method": ExternalPaymentClaim.Method.BANK_TRANSFER,
            "amount": str(self.order.total_price),
            "currency": self.order.currency,
            "paid_on": timezone.localdate().isoformat(),
            "payer_name": "Lena Learner",
            "transaction_reference": "FT24350ABC123",
            "paid_to": "Account ending 4821",
            "note": "Order number added to the transfer reference.",
            "proof": receipt(),
        }
        data.update(overrides)
        return data

    def submit_notice(self, **overrides):
        self.client.force_login(self.learner)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("payments:payment_notice_create", args=[self.order.order_number]),
                self.notice_data(**overrides),
            )

    def make_notice(self, **overrides):
        values = {
            "order": self.order,
            "client": self.learner,
            "method": ExternalPaymentClaim.Method.BANK_TRANSFER,
            "amount": self.order.total_price,
            "currency": self.order.currency,
            "paid_on": timezone.localdate(),
            "payer_name": "Lena Learner",
            "transaction_reference": "FT24350ABC123",
        }
        values.update(overrides)
        return ExternalPaymentClaim.objects.create(**values)

    def confirm_data(self, claim, **overrides):
        data = {
            "currency": claim.currency,
            "amount_received": str(claim.amount),
            "reference": claim.transaction_reference,
            "note": "Found in the business account statement, sender name matches.",
            "found_in_account": "on",
        }
        data.update(overrides)
        return data

    # --- learner side ------------------------------------------------------

    def test_learner_reports_an_outside_payment_and_admins_are_asked_to_verify(self):
        response = self.submit_notice()

        claim = ExternalPaymentClaim.objects.get()
        self.assertRedirects(response, reverse("payments:payment_notice_detail", args=[claim.pk]), fetch_redirect_response=False)
        self.assertEqual(claim.status, ExternalPaymentClaim.Status.SUBMITTED)
        self.assertEqual(claim.client, self.learner)
        self.assertTrue(claim.proof.name.startswith("payment-proofs/"))
        self.assertEqual(claim.proof_filename, "receipt.png")
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertFalse(Order.objects.available_to_writers().filter(pk=self.order.pk).exists())
        notice = AppNotification.objects.get(recipient=self.admin, kind=AppNotification.Kind.PAYMENT_NOTICE)
        self.assertIn("FT24350ABC123", notice.body)

        detail = self.client.get(reverse("payments:payment_notice_detail", args=[claim.pk]))
        self.assertContains(detail, "We are checking your payment.")
        self.assertNotContains(detail, "Confirm and mark paid")

    def test_receipt_is_required_and_must_be_a_receipt_file(self):
        self.client.force_login(self.learner)
        url = reverse("payments:payment_notice_create", args=[self.order.order_number])
        missing = self.notice_data()
        missing.pop("proof")
        self.assertEqual(self.client.post(url, missing).status_code, 200)
        page = self.client.post(url, self.notice_data(proof=receipt("receipt.html", b"<script>alert(1)</script>")))
        self.assertContains(page, "Upload the receipt as a PDF")
        future = self.client.post(url, self.notice_data(paid_on=(timezone.localdate() + timedelta(days=2)).isoformat()))
        self.assertContains(future, "cannot be in the future")
        self.assertFalse(ExternalPaymentClaim.objects.exists())

    def test_only_one_notice_can_wait_for_verification(self):
        first = self.make_notice()
        self.client.force_login(self.learner)
        response = self.client.get(reverse("payments:payment_notice_create", args=[self.order.order_number]))
        self.assertRedirects(response, reverse("payments:payment_notice_detail", args=[first.pk]), fetch_redirect_response=False)

    def test_no_second_payment_or_price_change_while_a_notice_is_checked(self):
        claim = self.make_notice()
        self.client.force_login(self.learner)

        checkout = self.client.get(reverse("payments:checkout", args=[self.order.order_number]))
        self.assertRedirects(checkout, reverse("payments:payment_notice_detail", args=[claim.pk]), fetch_redirect_response=False)
        edit = self.client.get(reverse("orders:client_edit", args=[self.order.order_number]))
        self.assertEqual(edit.status_code, 403)
        detail = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        self.assertContains(detail, "We are checking the")
        self.assertNotContains(detail, "Pay now")

    @patch("payments.views.release_checkout", return_value="cancelled")
    def test_reporting_an_outside_payment_closes_an_abandoned_online_checkout(self, release):
        Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference="cs_abandoned",
        )
        self.submit_notice()
        release.assert_called_once()
        self.assertTrue(ExternalPaymentClaim.objects.filter(status="submitted").exists())

    @patch("payments.views.release_checkout", return_value="paid")
    def test_online_checkout_that_was_actually_paid_wins(self, release):
        payment = Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference="cs_paid",
        )
        response = self.submit_notice()
        self.assertRedirects(response, reverse("payments:detail", args=[payment.pk]), fetch_redirect_response=False)
        self.assertFalse(ExternalPaymentClaim.objects.exists())

    def test_provider_unreachable_keeps_the_learners_details_and_records_nothing(self):
        from .services import PaymentProviderUnavailable

        Payment.objects.create(
            order=self.order,
            client=self.learner,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference="cs_unreachable",
        )
        with patch("payments.views.release_checkout", side_effect=PaymentProviderUnavailable("down")):
            response = self.submit_notice()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "could not reach the payment provider")
        self.assertContains(response, "FT24350ABC123")
        self.assertFalse(ExternalPaymentClaim.objects.exists())

    def test_learner_can_withdraw_a_notice_and_pay_online(self):
        claim = self.make_notice()
        self.client.force_login(self.learner)
        response = self.client.post(reverse("payments:payment_notice_withdraw", args=[claim.pk]))
        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        claim.refresh_from_db()
        self.assertEqual(claim.status, ExternalPaymentClaim.Status.WITHDRAWN)
        self.assertEqual(self.client.get(reverse("payments:checkout", args=[self.order.order_number])).status_code, 200)

    def test_receipts_are_private(self):
        self.submit_notice()
        claim = ExternalPaymentClaim.objects.get()
        url = reverse("payments:payment_notice_proof", args=[claim.pk])

        self.client.force_login(self.other_learner)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(reverse("payments:payment_notice_detail", args=[claim.pk])).status_code, 403)
        self.client.force_login(self.writer)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        response.close()

    # --- administrator side -------------------------------------------------

    @patch("payments.views.send_payment_confirmation_once")
    def test_admin_confirms_a_verified_payment_and_the_order_reaches_available_orders(self, send_confirmation):
        claim = self.make_notice()
        self.client.force_login(self.admin)

        response = self.client.post(reverse("payments:payment_notice_confirm", args=[claim.pk]), self.confirm_data(claim))

        payment = Payment.objects.get(order=self.order)
        self.assertRedirects(response, reverse("payments:detail", args=[payment.pk]), fetch_redirect_response=False)
        self.assertEqual(payment.provider, Payment.Provider.MANUAL)
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(payment.amount, self.order.total_price)
        self.assertTrue(payment.receipt_number)
        self.assertEqual(payment.provider_label, "Bank transfer (paid outside website)")
        self.assertEqual(payment.provider_payload["payer_name"], "Lena Learner")
        claim.refresh_from_db()
        self.assertEqual(claim.status, ExternalPaymentClaim.Status.CONFIRMED)
        self.assertEqual(claim.payment, payment)
        self.assertEqual(claim.reviewed_by, self.admin)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertTrue(Order.objects.available_to_writers().filter(pk=self.order.pk).exists())
        send_confirmation.assert_called_once()

    def test_admin_must_state_they_found_the_money(self):
        claim = self.make_notice()
        self.client.force_login(self.admin)
        data = self.confirm_data(claim)
        data.pop("found_in_account")
        response = self.client.post(reverse("payments:payment_notice_confirm", args=[claim.pk]), data)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.exists())

    @patch("payments.views.send_payment_confirmation_once")
    def test_short_payment_needs_an_explicit_decision(self, send_confirmation):
        claim = self.make_notice(amount=self.order.total_price - Decimal("2.50"))
        self.client.force_login(self.admin)
        url = reverse("payments:payment_notice_confirm", args=[claim.pk])

        refused = self.client.post(url, self.confirm_data(claim))
        self.assertEqual(refused.status_code, 400)
        self.assertContains(refused, "Ask the learner to pay the balance", status_code=400)
        self.assertFalse(Payment.objects.exists())

        accepted = self.client.post(url, self.confirm_data(claim, accept_difference="on"))
        self.assertEqual(accepted.status_code, 302)
        payment = Payment.objects.get()
        self.assertTrue(payment.provider_payload["difference_accepted"])
        self.assertEqual(payment.provider_payload["amount_received"], str(claim.amount))

    def test_a_reference_already_recorded_cannot_be_used_again(self):
        Payment.objects.create(
            order=Order.objects.create(
                client=self.other_learner,
                course_level=self.order.course_level,
                unit=self.order.unit,
                assignment_title="Other",
                assignment_description="Another brief.",
                word_count=275,
                referencing_style="Harvard",
                deadline=timezone.now() + timedelta(days=7),
            ),
            client=self.other_learner,
            provider=Payment.Provider.MANUAL,
            amount=Decimal("12.00"),
            status=Payment.Status.SUCCEEDED,
            provider_reference="FT24350ABC123",
        )
        claim = self.make_notice()
        self.client.force_login(self.admin)
        page = self.client.get(reverse("payments:payment_notice_detail", args=[claim.pk]))
        self.assertContains(page, "This reference has been used before.")

        response = self.client.post(reverse("payments:payment_notice_confirm", args=[claim.pk]), self.confirm_data(claim), follow=True)
        self.assertContains(response, "already been recorded")
        self.assertFalse(Payment.objects.filter(order=self.order).exists())
        claim.refresh_from_db()
        self.assertEqual(claim.status, ExternalPaymentClaim.Status.SUBMITTED)

    def test_admin_declines_with_a_reason_and_the_learner_can_try_again(self):
        claim = self.make_notice()
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("payments:payment_notice_reject", args=[claim.pk]),
                {"reason": "No payment with this reference has reached our account."},
            )
        self.assertRedirects(response, reverse("payments:payment_notice_list"), fetch_redirect_response=False)
        claim.refresh_from_db()
        self.assertEqual(claim.status, ExternalPaymentClaim.Status.REJECTED)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        notice = AppNotification.objects.get(recipient=self.learner, kind=AppNotification.Kind.PAYMENT_NOTICE)
        self.assertIn("No payment with this reference", notice.body)

        self.client.force_login(self.learner)
        self.assertEqual(self.client.get(reverse("payments:payment_notice_create", args=[self.order.order_number])).status_code, 200)

    def test_the_order_page_shortcut_cannot_skip_the_learners_notice(self):
        self.make_notice()
        with self.assertRaisesMessage(ValueError, "Confirm it from the payment notice"):
            Payment.confirm_external_payment(
                order_id=self.order.pk,
                actor=self.admin,
                provider_reference="DIRECT-1",
                confirmation_note="Found it.",
            )
        self.client.force_login(self.admin)
        detail = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        self.assertContains(detail, "Verify outside payment")
        self.assertNotContains(detail, 'id="external-payment-confirmation"')

    def test_learners_and_writers_cannot_review_notices(self):
        claim = self.make_notice()
        for user in (self.learner, self.writer):
            self.client.force_login(user)
            self.assertEqual(
                self.client.post(reverse("payments:payment_notice_confirm", args=[claim.pk]), self.confirm_data(claim)).status_code,
                403,
            )
            self.assertEqual(self.client.get(reverse("payments:payment_notice_list")).status_code, 403)
        self.assertFalse(Payment.objects.exists())

    def test_admin_queue_lists_notices_waiting_for_verification(self):
        self.make_notice()
        self.client.force_login(self.admin)
        response = self.client.get(reverse("payments:payment_notice_list"))
        self.assertContains(response, self.order.order_number)
        self.assertContains(response, "Verify")
        self.assertEqual(response.context["admin_nav"]["counts"]["payment_notices"], 1)


class DateInputFormatTests(TestCase):
    """Browsers only accept ISO dates in <input type="date">; the en-GB locale must not leak into them."""

    def test_date_inputs_render_iso_values(self):
        import datetime

        from .forms import InvoiceForm, PaymentListFilterForm, PaymentNoticeForm

        day = datetime.date(2026, 12, 17)
        self.assertIn('value="2026-12-17"', str(PaymentListFilterForm(initial={"date_from": day})["date_from"]))
        self.assertIn('value="2026-12-17"', str(InvoiceForm(initial={"issue_date": day})["issue_date"]))
        self.assertIn('value="2026-12-17"', str(PaymentNoticeForm(initial={"paid_on": day})["paid_on"]))
