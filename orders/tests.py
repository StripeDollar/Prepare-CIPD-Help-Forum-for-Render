from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from audit.models import AuditLog
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification, OrderPlacementEmailDelivery

from payments.models import Payment, WriterPayout

from .models import (
    PUBLIC_ORDER_UPLOAD_SESSION_KEY,
    Order,
    OrderAttachment,
    OrderBid,
    OrderSubmission,
    PricingConfiguration,
    PublicOrderUploadBatch,
    RevisionRequest,
)
from .forms import OrderAssignmentForm, OrderForm, OrderStatusForm


def release_streaming_response(response):
    """Release a FileResponse file handle without sending ``request_finished``.

    ``HttpResponseBase.close()`` emits ``request_finished`` after closing its
    resources. In a ``TestCase``, that signal may close PostgreSQL's shared
    transactional connection before the test finishes. These assertions only
    need to release the file handle, so mirror Django's resource cleanup here
    without calling ``response.close()``.
    """

    for closer in response._resource_closers:
        try:
            closer()
        except Exception:
            pass
    response._resource_closers.clear()


class OrderPricingTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="client@example.test",
            password="Strong!Pass123",
            first_name="Client",
            last_name="User",
            phone_number="+447700900001",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="3CO01", name="Business context")

    def make_order(self, word_count=400):
        return Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Assessment",
            assignment_description="A detailed assessment brief.",
            word_count=word_count,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )

    def test_pricing_rounds_pages_to_one_decimal_and_stores_snapshot(self):
        order = self.make_order(word_count=400)

        self.assertEqual(order.page_count, Decimal("1.5"))
        self.assertEqual(order.total_price, Decimal("18.00"))
        self.assertEqual(order.words_per_page_snapshot, 275)
        self.assertEqual(order.price_per_page_snapshot, Decimal("12.00"))
        self.assertEqual(order.order_number, f"#{order.pk:06d}")

    def test_existing_order_keeps_price_after_configuration_changes(self):
        order = self.make_order(word_count=400)
        configuration = PricingConfiguration.current()
        configuration.words_per_page = 500
        configuration.gbp_price_per_page = Decimal("20.00")
        configuration.save()

        order.refresh_from_db()
        self.assertEqual(order.page_count, Decimal("1.5"))
        self.assertEqual(order.total_price, Decimal("18.00"))

    def test_draft_quote_reprices_when_word_count_changes_before_payment(self):
        order = self.make_order(word_count=275)
        configuration = PricingConfiguration.current()
        configuration.gbp_price_per_page = Decimal("16.00")
        configuration.save()

        order.word_count = 550
        order.save()

        self.assertEqual(order.page_count, Decimal("2.0"))
        self.assertEqual(order.total_price, Decimal("32.00"))

    def test_unpaid_order_can_snapshot_euro_and_us_dollar_checkout_prices(self):
        order = self.make_order(word_count=275)

        order.reprice_for_currency(Order.Currency.EUR)
        order.refresh_from_db()
        self.assertEqual(order.currency, Order.Currency.EUR)
        self.assertEqual(order.price_per_page_snapshot, Decimal("14.00"))
        self.assertEqual(order.total_price, Decimal("14.00"))

        order.reprice_for_currency(Order.Currency.USD)
        order.refresh_from_db()
        self.assertEqual(order.currency, Order.Currency.USD)
        self.assertEqual(order.price_per_page_snapshot, Decimal("16.00"))
        self.assertEqual(order.total_price, Decimal("16.00"))

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_pricing_settings_display_currency_signs(self):
        administrator = User.objects.create_superuser(
            email="pricing-admin@example.test",
            password="Strong!Pass123",
            first_name="Pricing",
            last_name="Admin",
            phone_number="+447700900099",
            country=Country.UNITED_KINGDOM,
        )
        self.client.force_login(administrator)

        response = self.client.get(reverse("orders:pricing_settings"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode("utf-8")
        self.assertIn(f"GBP ({chr(0xA3)}) price per page", html)
        self.assertIn(f"EUR ({chr(0x20AC)}) price per page", html)
        self.assertIn("&pound;12.00", html)
        self.assertIn("&euro;14.00", html)
        self.assertNotIn("\\u00a3", html)
        self.assertNotIn("\\u20ac", html)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_order_form_requires_terms_and_persists_validated_client_attachment(self):
        self.client_user.profile.submission_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.client_user.profile.save(update_fields=["submission_workflow"])
        self.client.force_login(self.client_user)
        session = self.client.session
        session["pending_order_draft"] = {
            "delivery_workflow": Order.DeliveryWorkflow.DIRECT_CLIENT,
        }
        session.save()
        deadline = (timezone.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("orders:create"),
                {
                    "course_level": self.level.pk,
                    "unit": self.unit.pk,
                    "assignment_title": "Submitted assessment",
                    "assignment_description": "A detailed submitted brief.",
                    "word_count": 400,
                    "referencing_style": "Harvard",
                    "deadline": deadline,
                    "priority": Order.Priority.STANDARD,
                    # A forged client choice must not override the fixed
                    # initial admin-review workflow.
                    "delivery_workflow": Order.DeliveryWorkflow.DIRECT_CLIENT,
                    "terms_accepted": "1",
                    "attachments": SimpleUploadedFile("brief.txt", b"brief content", content_type="text/plain"),
                },
            )

            self.assertEqual(response.status_code, 302)
            order = Order.objects.get(assignment_title="Submitted assessment")
            self.assertEqual(order.total_price, Decimal("18.00"))
            self.assertEqual(order.attachments.count(), 1)
            self.assertEqual(order.attachments.first().original_filename, "brief.txt")
            self.assertEqual(order.delivery_workflow, Order.DeliveryWorkflow.ADMIN_REVIEW)
            self.assertEqual(order.status, Order.Status.DRAFT)
            self.assertEqual(order.payment_status, Order.PaymentStatus.PENDING)

            client_orders = self.client.get(reverse("orders:list"))
            self.assertContains(client_orders, order.order_number)

            administrator = User.objects.create_superuser(
                email="order-visibility-admin@example.test",
                password="Strong!Pass123",
                first_name="Order",
                last_name="Administrator",
                phone_number="+447700900099",
                country=Country.UNITED_KINGDOM,
            )
            self.client.force_login(administrator)
            admin_orders = self.client.get(reverse("orders:list"), {"status": Order.Status.DRAFT})
            self.assertContains(admin_orders, order.order_number)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_staged_public_files_transfer_to_the_authenticated_order(self):
        self.client.force_login(self.client_user)
        deadline = (timezone.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            batch = PublicOrderUploadBatch.create_with_uploads(
                [
                    SimpleUploadedFile("public-brief.pages", b"public pages file", content_type="application/octet-stream"),
                    SimpleUploadedFile("public-evidence.pdf", b"%PDF-1.4 public evidence", content_type="application/pdf"),
                ]
            )
            session = self.client.session
            session["pending_order_draft"] = {
                "course_level": str(self.level.pk),
                "unit": str(self.unit.pk),
                "assignment_title": "Saved public brief",
                "assignment_description": "A brief and its files should continue after sign-in.",
                "word_count": "400",
                "deadline": deadline,
                "referencing_style": "Harvard",
                "priority": Order.Priority.STANDARD,
            }
            session[PUBLIC_ORDER_UPLOAD_SESSION_KEY] = str(batch.token)
            session.save()

            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("orders:create"),
                    {
                        "course_level": self.level.pk,
                        "unit": self.unit.pk,
                        "assignment_title": "Saved public brief",
                        "assignment_description": "A brief and its files should continue after sign-in.",
                        "word_count": 400,
                        "referencing_style": "Harvard",
                        "deadline": deadline,
                        "priority": Order.Priority.STANDARD,
                        "terms_accepted": "1",
                        "attachments": [
                            SimpleUploadedFile("added-after-login.txt", b"additional context", content_type="text/plain"),
                        ],
                    },
                )

            self.assertEqual(response.status_code, 302)
            order = Order.objects.get(assignment_title="Saved public brief")
            self.assertEqual(order.attachments.count(), 3)
            self.assertEqual(
                set(order.attachments.values_list("original_filename", flat=True)),
                {"public-brief.pages", "public-evidence.pdf", "added-after-login.txt"},
            )
            self.assertFalse(PublicOrderUploadBatch.objects.filter(pk=batch.pk).exists())
            staged_files = [path for path in (Path(media_root) / "order-staging").rglob("*") if path.is_file()]
            self.assertEqual(staged_files, [])
            self.assertNotIn("pending_order_draft", self.client.session)
            self.assertNotIn(PUBLIC_ORDER_UPLOAD_SESSION_KEY, self.client.session)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ADMIN_EMAIL="",
)
class OrderPlacementNotificationIntegrationTests(TestCase):
    def setUp(self):
        mail.outbox.clear()
        self.client_user = User.objects.create_user(
            email="order-flow-client@example.test",
            password="Strong!Pass123",
            first_name="Order",
            last_name="Client",
            phone_number="+447700900071",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.administrator = User.objects.create_superuser(
            email="order-flow-admin@example.test",
            password="Strong!Pass123",
            first_name="Order",
            last_name="Admin",
            phone_number="+447700900072",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="3CO01", name="Business context")

    def test_client_order_create_queues_client_and_admin_notifications(self):
        self.client.force_login(self.client_user)
        response = self.client.post(
            reverse("orders:create"),
            {
                "course_level": self.level.pk,
                "unit": self.unit.pk,
                "assignment_title": "Integrated notification order",
                "assignment_description": "A detailed brief that verifies the order-notification integration.",
                "word_count": 400,
                "referencing_style": "Harvard",
                "deadline": (timezone.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M"),
                "priority": Order.Priority.STANDARD,
                "terms_accepted": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(assignment_title="Integrated notification order")
        self.assertEqual(order.status, Order.Status.DRAFT)
        self.assertEqual(AppNotification.objects.filter(order=order, recipient=self.client_user).count(), 1)
        self.assertEqual(AppNotification.objects.filter(order=order, recipient=self.administrator).count(), 1)
        self.assertEqual(OrderPlacementEmailDelivery.objects.filter(order=order, sent_at__isnull=False).count(), 2)
        self.assertEqual(len(mail.outbox), 2)
        self.assertTrue(any(order.order_number in message.subject for message in mail.outbox))


@override_settings(SECURE_SSL_REDIRECT=False)
class CourseUnitSelectionTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="course-picker-client@example.test",
            password="Strong!Pass123",
            first_name="Course",
            last_name="Picker",
            phone_number="+447700900009",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.cipd_level_3 = CourseLevel.objects.create(provider="CIPD", level=3)
        self.cipd_level_5 = CourseLevel.objects.create(provider="CIPD", level=5)
        self.cmi_level = CourseLevel.objects.create(provider="CMI", level=5)
        self.cips_level = CourseLevel.objects.create(provider="CIPS", level=4)
        self.cipd_unit_3 = CourseUnit.objects.create(
            course_level=self.cipd_level_3,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )
        self.cipd_unit_5 = CourseUnit.objects.create(
            course_level=self.cipd_level_5,
            code="5CO01",
            name="Organisational performance and culture in practice",
        )
        self.cmi_unit = CourseUnit.objects.create(
            course_level=self.cmi_level,
            code="CMI-LEGACY",
            name="Legacy CMI catalogue entry",
        )

    def order_data(self, **overrides):
        data = {
            "course_level": self.cipd_level_3.pk,
            "unit": self.cipd_unit_3.pk,
            "manual_unit_code": "",
            "manual_unit_name": "",
            "assignment_title": "Course-unit picker assessment",
            "assignment_description": "A detailed assessment brief used to validate course-unit entry.",
            "word_count": 550,
            "referencing_style": "Harvard",
            "deadline": (timezone.now() + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"),
            "priority": Order.Priority.STANDARD,
            "terms_accepted": "1",
        }
        data.update(overrides)
        return data

    def test_curated_cipd_unit_is_saved_as_a_catalogue_reference(self):
        form = OrderForm(data=self.order_data(), client=self.client_user)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("delivery_workflow", form.fields)
        order = form.save()
        self.assertEqual(order.unit, self.cipd_unit_3)
        self.assertEqual(order.manual_unit_code, "")
        self.assertEqual(order.manual_unit_name, "")
        self.assertEqual(order.unit_display, "3CO01 - Business, Culture and Change in Context")
        self.assertEqual(order.delivery_workflow, Order.DeliveryWorkflow.ADMIN_REVIEW)

    def test_client_referencing_styles_are_limited_to_the_four_supported_options(self):
        form = OrderForm(data=self.order_data(referencing_style=Order.ReferencingStyle.MLA), client=self.client_user)

        self.assertEqual(
            [value for value, _ in form.fields["referencing_style"].choices],
            ["Harvard", "APA", "MLA", "Other"],
        )
        self.assertTrue(form.is_valid(), form.errors)

        invalid = OrderForm(data=self.order_data(referencing_style="MHRA"), client=self.client_user)
        self.assertFalse(invalid.is_valid())
        self.assertTrue(
            any("Select a valid choice" in message for message in invalid.errors["referencing_style"]),
            invalid.errors,
        )

    def test_cipd_other_and_cmi_or_cips_units_are_saved_manually(self):
        examples = (
            (self.cipd_level_3, "3CO99", "Local people-practice extension"),
            (self.cmi_level, "CMI-501", "Managing organisational performance"),
            (self.cips_level, "L4-01", "Commercial procurement practice"),
        )
        for course_level, code, name in examples:
            with self.subTest(course_level=course_level):
                form = OrderForm(
                    data=self.order_data(
                        course_level=course_level.pk,
                        unit="",
                        manual_unit_code=code,
                        manual_unit_name=name,
                    ),
                    client=self.client_user,
                )

                self.assertTrue(form.is_valid(), form.errors)
                order = form.save()
                self.assertIsNone(order.unit)
                self.assertEqual(order.manual_unit_code, code)
                self.assertEqual(order.manual_unit_name, name)
                self.assertEqual(order.unit_display, f"{code} - {name}")

    def test_form_exposes_only_curated_cipd_units_and_rejects_cross_level_choice(self):
        form = OrderForm(data=self.order_data(), client=self.client_user)
        self.assertNotIn(self.cmi_unit, form.fields["unit"].queryset)

        forged = OrderForm(
            data=self.order_data(unit=self.cipd_unit_5.pk),
            client=self.client_user,
        )
        self.assertFalse(forged.is_valid())
        self.assertIn("Choose a unit from the selected course level.", forged.errors["unit"])

    def test_manual_entry_requires_a_name(self):
        form = OrderForm(
            data=self.order_data(
                course_level=self.cmi_level.pk,
                unit="",
                manual_unit_code="CMI-501",
                manual_unit_name="",
            ),
            client=self.client_user,
        )

        self.assertFalse(form.is_valid())
        self.assertTrue(
            any("Enter the unit name" in message for message in form.errors["manual_unit_name"]),
            form.errors,
        )

    def test_public_manual_brief_prefills_the_authenticated_order_form(self):
        response = self.client.post(
            reverse("place_order"),
            {
                "course_type": "CMI",
                "course_level": self.cmi_level.pk,
                "unit": "",
                "manual_unit_code": "CMI-501",
                "manual_unit_name": "Managing organisational performance",
                "assignment_title": "Saved manual unit brief",
                "assignment_description": "A detailed assignment brief retained while the client registers.",
                "word_count": "1200",
                "deadline": "2030-01-10T12:00",
                "referencing_style": "Harvard",
                "priority": "standard",
                "terms_accepted": "on",
            },
        )
        self.assertEqual(response.status_code, 302)

        self.client.force_login(self.client_user)
        response = self.client.get(reverse("orders:create"))

        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(form.initial["course_level"], self.cmi_level.pk)
        self.assertEqual(form.initial["manual_unit_code"], "CMI-501")
        self.assertEqual(form.initial["manual_unit_name"], "Managing organisational performance")


@override_settings(SECURE_SSL_REDIRECT=False)
class OrderPermissionTests(TestCase):
    def setUp(self):
        self.client_user = self.create_user("client@example.test", UserRole.CLIENT, verified=True)
        self.other_client = self.create_user("other@example.test", UserRole.CLIENT, verified=True)
        self.writer = self.create_user("writer@example.test", UserRole.WRITER, verified=True)
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Performance")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Assessment",
            assignment_description="A detailed assessment brief.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )

    def create_user(self, email, role, verified):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Test",
            last_name="User",
            phone_number=f"+447700{User.objects.count() + 900000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=verified,
        )

    def test_anonymous_user_is_redirected_from_order_creation(self):
        response = self.client.get(reverse("orders:create"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_writer_cannot_create_client_order(self):
        self.client.force_login(self.writer)
        response = self.client.get(reverse("orders:create"))
        self.assertEqual(response.status_code, 403)

    def test_client_cannot_view_another_clients_order(self):
        self.client.force_login(self.other_client)
        response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        self.assertEqual(response.status_code, 403)

    def test_unverified_client_cannot_access_order_list(self):
        unverified = self.create_user("unverified@example.test", UserRole.CLIENT, verified=False)
        self.client.force_login(unverified)
        response = self.client.get(reverse("orders:list"))
        self.assertEqual(response.status_code, 403)

    def test_unapproved_writer_cannot_take_an_order(self):
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertEqual(response.status_code, 403)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.assigned_writer)

    def test_unapproved_writer_cannot_browse_marketplace_orders(self):
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.save(update_fields=["payment_status", "status", "writer_rate_per_page", "writer_total", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.get(reverse("orders:list"), {"status": Order.Status.AVAILABLE})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.order.order_number)

    def test_writer_cannot_take_an_unpaid_order_even_if_its_status_is_available(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.status = Order.Status.AVAILABLE
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.save(update_fields=["status", "writer_rate_per_page", "writer_total", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.assertIsNone(self.order.assigned_writer)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        with self.assertRaisesMessage(ValueError, "Only paid orders"):
            self.order.assign_to(self.writer)

    def test_direct_delivery_marks_assigned_order_completed(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved", "updated_at"])
        self.order.assigned_writer = self.writer
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.order.save(
            update_fields=["assigned_writer", "payment_status", "status", "writer_rate_per_page", "writer_total", "delivery_workflow", "updated_at"]
        )
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": "completed_work",
                    "files": [
                        SimpleUploadedFile("completed.pdf", b"completed work", content_type="application/pdf"),
                        SimpleUploadedFile(
                            "appendix.docx",
                            b"supporting appendix",
                            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        ),
                        SimpleUploadedFile(
                            "calculations.xlsx",
                            b"spreadsheet data",
                            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        ),
                        SimpleUploadedFile("evidence.png", b"image data", content_type="image/png"),
                    ],
                    "note": "Completed delivery.",
                },
            )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)
        self.assertIsNotNone(self.order.completed_at)
        self.assertEqual(self.order.attachments.count(), 4)
        submission = self.order.submissions.get()
        self.assertEqual(submission.kind, OrderSubmission.SubmissionKind.COMPLETED)
        self.assertEqual(submission.attachments.count(), 4)
        self.assertEqual(
            set(submission.attachments.values_list("original_filename", flat=True)),
            {"completed.pdf", "appendix.docx", "calculations.xlsx", "evidence.png"},
        )
        self.assertEqual(
            self.order.attachments.filter(submission=submission, kind=OrderAttachment.AttachmentKind.COMPLETED_WORK).count(),
            4,
        )
        payout = WriterPayout.objects.get(order=self.order)
        self.assertEqual(payout.writer, self.writer)
        self.assertEqual(payout.amount, self.order.writer_total)

    def test_completed_file_batch_awaits_admin_review_as_one_submission(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save(
            update_fields=["payment_status", "status", "assigned_writer", "writer_rate_per_page", "writer_total", "delivery_workflow", "updated_at"]
        )
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": "completed_work",
                    "files": [
                        SimpleUploadedFile("main.pdf", b"main work", content_type="application/pdf"),
                        SimpleUploadedFile("sources.csv", b"source,data", content_type="text/csv"),
                    ],
                    "note": "Both files form one completed submission.",
                },
            )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
        self.assertEqual(self.order.submissions.count(), 1)
        submission = self.order.submissions.get()
        self.assertEqual(submission.kind, OrderSubmission.SubmissionKind.COMPLETED)
        self.assertEqual(submission.attachments.count(), 2)
        self.assertEqual(self.order.attachments.count(), 2)

    def test_storage_failure_returns_to_submission_form_without_creating_work(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "updated_at"])
        self.client.force_login(self.writer)

        with self.assertLogs("orders.views", level="ERROR") as logged:
            with patch("orders.views.OrderAttachment.save", side_effect=OSError("media storage unavailable")):
                response = self.client.post(
                    reverse("orders:upload_submission", args=[self.order.order_number]),
                    {
                        "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                        "files": [SimpleUploadedFile("completed.pdf", b"completed work")],
                    },
                )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "We could not save these work files")
        self.assertIn("Unable to save writer submission", "\n".join(logged.output))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)
        self.assertFalse(self.order.submissions.exists())
        self.assertFalse(self.order.attachments.exists())

    def test_audit_failure_does_not_fail_a_persisted_writer_submission(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "updated_at"])
        self.client.force_login(self.writer)

        with self.assertLogs("orders.views", level="ERROR") as logged:
            with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
                with patch("orders.views.log_event", side_effect=RuntimeError("audit service unavailable")):
                    response = self.client.post(
                        reverse("orders:upload_submission", args=[self.order.order_number]),
                        {
                            "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                            "files": [SimpleUploadedFile("completed.pdf", b"completed work")],
                        },
                    )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.assertIn("Unable to record writer-submission audit event", "\n".join(logged.output))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
        self.assertEqual(self.order.submissions.count(), 1)

    def test_writer_can_submit_a_replacement_before_admin_review(self):
        """A correction keeps the first batch for operations but replaces approval target."""

        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save(
            update_fields=[
                "payment_status",
                "status",
                "assigned_writer",
                "writer_rate_per_page",
                "writer_total",
                "delivery_workflow",
                "updated_at",
            ]
        )
        administrator = self.create_user("resubmission-admin@example.test", UserRole.ADMIN, verified=True)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.writer)
            first_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("original.pdf", b"original work")],
                    "note": "Initial file batch.",
                },
            )
            self.assertRedirects(first_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            first_submission = self.order.submissions.get()

            replacement_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("corrected.pdf", b"corrected work")],
                    "note": "Corrected file batch.",
                },
            )
            self.assertRedirects(
                replacement_response,
                reverse("orders:detail", args=[self.order.order_number]),
                fetch_redirect_response=False,
            )
            self.order.refresh_from_db()
            latest_submission = self.order.submissions.order_by("-submitted_at", "-pk").first()
            self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
            self.assertEqual(self.order.submissions.count(), 2)
            self.assertEqual(latest_submission.note, "Corrected file batch.")
            self.assertIsNone(first_submission.delivered_at)

            self.client.force_login(administrator)
            approval_response = self.client.post(reverse("orders:approve_submission", args=[self.order.order_number]))
            self.assertRedirects(approval_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            first_submission.refresh_from_db()
            latest_submission.refresh_from_db()
            self.assertIsNone(first_submission.delivered_at)
            self.assertIsNotNone(latest_submission.delivered_at)

            self.client.force_login(self.client_user)
            old_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, first_submission.attachments.get().pk])
            )
            corrected_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, latest_submission.attachments.get().pk])
            )
            release_streaming_response(corrected_download)

        self.assertEqual(old_download.status_code, 403)
        self.assertEqual(corrected_download.status_code, 200)

    def test_writer_can_resubmit_after_admin_delivery_without_exposing_unreviewed_replacement(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.COMPLETED
        self.order.assigned_writer = self.writer
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save(
            update_fields=[
                "payment_status",
                "status",
                "assigned_writer",
                "writer_rate_per_page",
                "writer_total",
                "delivery_workflow",
                "updated_at",
            ]
        )
        administrator = self.create_user("delivered-resubmission-admin@example.test", UserRole.ADMIN, verified=True)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            delivered_submission = OrderSubmission.objects.create(
                order=self.order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.COMPLETED,
                delivered_at=timezone.now(),
                reviewed_at=timezone.now(),
                reviewed_by=administrator,
            )
            delivered_attachment = OrderAttachment.objects.create(
                order=self.order,
                submission=delivered_submission,
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
                file=SimpleUploadedFile("delivered.pdf", b"delivered work"),
            )
            self.client.force_login(self.writer)
            response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("replacement.pdf", b"replacement work")],
                    "note": "Correcting a delivered file.",
                },
            )
            self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            self.order.refresh_from_db()
            replacement_submission = self.order.submissions.order_by("-submitted_at", "-pk").first()
            replacement_attachment = replacement_submission.attachments.get()
            self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
            self.assertIsNone(replacement_submission.delivered_at)

            self.client.force_login(self.client_user)
            delivered_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, delivered_attachment.pk])
            )
            replacement_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, replacement_attachment.pk])
            )
            release_streaming_response(delivered_download)

        self.assertEqual(delivered_download.status_code, 200)
        self.assertEqual(replacement_download.status_code, 403)

    def test_direct_client_resubmission_is_delivered_immediately_and_keeps_history(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.writer_rate_per_page = Decimal("8.00")
        self.order.delivery_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.order.save(
            update_fields=[
                "payment_status",
                "status",
                "assigned_writer",
                "writer_rate_per_page",
                "writer_total",
                "delivery_workflow",
                "updated_at",
            ]
        )

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.writer)
            first_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("direct-original.pdf", b"original direct work")],
                },
            )
            self.assertRedirects(first_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            first_submission = self.order.submissions.get()

            correction_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("direct-correction.pdf", b"corrected direct work")],
                },
            )
            self.assertRedirects(correction_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            self.order.refresh_from_db()
            latest_submission = self.order.submissions.order_by("-submitted_at", "-pk").first()
            self.assertEqual(self.order.status, Order.Status.COMPLETED)
            self.assertEqual(self.order.submissions.count(), 2)
            self.assertIsNotNone(first_submission.delivered_at)
            self.assertIsNotNone(latest_submission.delivered_at)

            self.client.force_login(self.client_user)
            original_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, first_submission.attachments.get().pk])
            )
            correction_download = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, latest_submission.attachments.get().pk])
            )
            release_streaming_response(original_download)
            release_streaming_response(correction_download)

        self.assertEqual(original_download.status_code, 200)
        self.assertEqual(correction_download.status_code, 200)

    def test_writer_can_resubmit_revised_work_while_it_awaits_review(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.REVISION
        self.order.assigned_writer = self.writer
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "delivery_workflow", "updated_at"])
        RevisionRequest.objects.create(
            order=self.order,
            requested_by=self.client_user,
            details="Please correct the conclusion.",
            status=RevisionRequest.Status.IN_PROGRESS,
        )

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.writer)
            first_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.REVISION,
                    "files": [SimpleUploadedFile("revision-one.pdf", b"first revision")],
                },
            )
            self.assertRedirects(first_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            second_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.REVISION,
                    "files": [SimpleUploadedFile("revision-two.pdf", b"corrected revision")],
                },
            )
            self.assertRedirects(second_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
            self.order.refresh_from_db()
            self.assertEqual(self.order.status, Order.Status.AWAITING_REVIEW)
            self.assertEqual(self.order.submissions.count(), 2)
            self.assertEqual(
                self.order.submissions.order_by("-submitted_at", "-pk").first().kind,
                OrderSubmission.SubmissionKind.REVISED,
            )

            form_response = self.client.get(reverse("orders:upload_submission", args=[self.order.order_number]))
            invalid_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("wrong-kind.pdf", b"wrong kind")],
                },
            )

        self.assertEqual(form_response.status_code, 200)
        self.assertEqual(
            list(form_response.context["form"].fields["kind"].choices),
            [(OrderAttachment.AttachmentKind.REVISION, "Revised work")],
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertIn("kind", invalid_response.context["form"].errors)
        self.assertEqual(self.order.submissions.count(), 2)

    def test_writer_cannot_submit_again_when_order_is_cancelled_or_unassigned(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.CANCELLED
        self.order.save(update_fields=["assigned_writer", "status", "updated_at"])
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            cancelled_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("cancelled.pdf", b"not accepted")],
                },
            )
            self.order.status = Order.Status.AVAILABLE
            self.order.payment_status = Order.PaymentStatus.PAID
            self.order.assigned_writer = None
            self.order.writer_rate_per_page = Decimal("8.00")
            self.order.save(
                update_fields=["status", "payment_status", "assigned_writer", "writer_rate_per_page", "writer_total", "updated_at"]
            )
            unassigned_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("unassigned.pdf", b"not accepted")],
                },
            )

        self.assertEqual(cancelled_response.status_code, 403)
        self.assertEqual(unassigned_response.status_code, 403)
        self.assertFalse(self.order.submissions.exists())

    def test_writer_repeat_submission_controls_render_for_existing_work(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.assigned_writer = self.writer
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.COMPLETED
        self.order.save(update_fields=["assigned_writer", "payment_status", "status", "updated_at"])
        OrderSubmission.objects.create(
            order=self.order,
            submitted_by=self.writer,
            kind=OrderSubmission.SubmissionKind.COMPLETED,
        )
        self.client.force_login(self.writer)

        detail_response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        upload_response = self.client.get(reverse("orders:upload_submission", args=[self.order.order_number]))

        self.assertEqual(detail_response.status_code, 200)
        self.assertTrue(detail_response.context["writer_can_submit_work"])
        self.assertTrue(detail_response.context["writer_has_prior_submission"])
        self.assertContains(detail_response, "Submit again")
        self.assertEqual(upload_response.status_code, 200)
        self.assertTrue(upload_response.context["is_resubmission"])
        self.assertContains(upload_response, "Submit corrected work")
        self.assertContains(upload_response, "Corrected files ready to submit")
        self.assertContains(upload_response, "data-multi-file-picker")
        self.assertContains(upload_response, 'id="submission-file-list"')
        self.assertContains(upload_response, "No work files attached yet")
        self.assertContains(upload_response, "Files selected above appear below as attachments")
        self.assertContains(upload_response, "does not remove earlier files")

    def test_invalid_file_in_batch_creates_no_partial_submission_or_attachments(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "updated_at"])
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": "completed_work",
                    "files": [
                        SimpleUploadedFile("valid.pdf", b"valid work", content_type="application/pdf"),
                        SimpleUploadedFile("unsafe.exe", b"not allowed", content_type="application/octet-stream"),
                    ],
                    "note": "This batch must be rejected.",
                },
            )
            stored_files = [path for path in Path(media_root).rglob("*") if path.is_file()]

        self.assertEqual(response.status_code, 200)
        self.assertIn("files", response.context["form"].errors)
        self.assertEqual(stored_files, [])
        self.assertEqual(self.order.attachments.count(), 0)
        self.assertEqual(self.order.submissions.count(), 0)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)

    def test_assigned_writer_can_decline_before_starting_work(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        self.order.assign_to(self.writer)
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:decline", args=[self.order.order_number]))

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertIsNone(self.order.assigned_writer)

    def test_writer_taking_available_order_starts_work_immediately(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.writer_rate_per_page = Decimal("7.50")
        self.order.save(update_fields=["payment_status", "status", "writer_rate_per_page", "writer_total", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.assigned_writer, self.writer)
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)
        self.assertEqual(self.order.writer_total, Decimal("15.00"))

    def test_writer_delivery_preference_is_snapshotted_when_accepting_work(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.writer.profile.submission_workflow = "direct_client"
        self.writer.profile.save(update_fields=["submission_workflow"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.writer_rate_per_page = Decimal("7.50")
        self.order.delivery_workflow = Order.DeliveryWorkflow.ADMIN_REVIEW
        self.order.save(
            update_fields=["payment_status", "status", "writer_rate_per_page", "writer_total", "delivery_workflow", "updated_at"]
        )
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.delivery_workflow, Order.DeliveryWorkflow.DIRECT_CLIENT)

    def test_writer_cannot_take_available_order_without_a_rate(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:take", args=[self.order.order_number]))

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertIsNone(self.order.assigned_writer)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)

    def test_writer_can_accept_admin_assignment_and_take_active_revision(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        self.order.assign_to(self.writer)
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:accept_assignment", args=[self.order.order_number]))
        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)

        self.order.status = Order.Status.REVISION
        self.order.save(update_fields=["status", "updated_at"])
        revision = RevisionRequest.objects.create(
            order=self.order,
            requested_by=self.client_user,
            details="Please update the evidence section.",
            status=RevisionRequest.Status.IN_PROGRESS,
        )
        response = self.client.post(reverse("orders:take_revision", args=[self.order.order_number]))
        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        revision.refresh_from_db()
        self.assertEqual(revision.status, RevisionRequest.Status.IN_PROGRESS)

    def test_writer_draft_upload_keeps_order_in_progress(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.IN_PROGRESS
        self.order.assigned_writer = self.writer
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "updated_at"])
        self.client.force_login(self.writer)

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": "draft",
                    "files": [SimpleUploadedFile("draft.txt", b"draft work", content_type="text/plain")],
                    "note": "First draft.",
                },
            )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.IN_PROGRESS)
        submission = self.order.submissions.get()
        self.assertEqual(submission.kind, OrderSubmission.SubmissionKind.DRAFT)
        self.assertEqual(submission.attachments.count(), 1)
        self.assertEqual(self.order.attachments.get().kind, OrderAttachment.AttachmentKind.DRAFT)

    def test_client_cannot_download_unapproved_writer_work_or_request_early_revision(self):
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AWAITING_REVIEW
        self.order.assigned_writer = self.writer
        self.order.save(update_fields=["payment_status", "status", "assigned_writer", "updated_at"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = OrderAttachment.objects.create(
                order=self.order,
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
                file=SimpleUploadedFile("unapproved.txt", b"unapproved", content_type="text/plain"),
            )
            self.client.force_login(self.client_user)
            response = self.client.get(
                reverse("orders:download_attachment", args=[self.order.order_number, attachment.pk])
            )
            self.assertEqual(response.status_code, 403)
            response = self.client.post(
                reverse("orders:request_revision", args=[self.order.order_number]),
                {"details": "This must not be accepted yet."},
            )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(RevisionRequest.objects.filter(order=self.order).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class AttachmentPreviewAccessTests(TestCase):
    def setUp(self):
        self.admin_user = self.create_user("attachment-admin@example.test", UserRole.ADMIN)
        self.client_user = self.create_user("attachment-client@example.test", UserRole.CLIENT)
        self.writer = self.create_user("attachment-writer@example.test", UserRole.WRITER)
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Performance")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Attachment access assessment",
            assignment_description="A detailed assignment brief for attachment access testing.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AWAITING_REVIEW,
            assigned_writer=self.writer,
        )

    def create_user(self, email, role):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Attachment",
            last_name=role.title(),
            phone_number=f"+447702{User.objects.count() + 100000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            is_staff=role == UserRole.ADMIN,
        )

    def add_attachment(self, filename, content, *, uploaded_by, kind):
        return OrderAttachment.objects.create(
            order=self.order,
            uploaded_by=uploaded_by,
            kind=kind,
            file=SimpleUploadedFile(filename, content),
        )

    def preview_url(self, attachment):
        return reverse("orders:preview_attachment", args=[self.order.order_number, attachment.pk])

    def download_url(self, attachment):
        return reverse("orders:download_attachment", args=[self.order.order_number, attachment.pk])

    def test_admin_can_preview_a_pdf_inline_with_safe_headers(self):
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = self.add_attachment(
                "completed.pdf",
                b"%PDF-1.4 previewable work",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            self.client.force_login(self.admin_user)

            response = self.client.get(self.preview_url(attachment))
            response_body = b"".join(response.streaming_content)
            release_streaming_response(response)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("private", response["Cache-Control"])
        self.assertEqual(response_body, b"%PDF-1.4 previewable work")

    def test_assigned_writer_can_preview_client_brief_files(self):
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = self.add_attachment(
                "brief.txt",
                b"Client brief",
                uploaded_by=self.client_user,
                kind=OrderAttachment.AttachmentKind.CLIENT_BRIEF,
            )
            self.client.force_login(self.writer)

            response = self.client.get(self.preview_url(attachment))
            response_body = b"".join(response.streaming_content)
            release_streaming_response(response)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))
        self.assertEqual(response_body, b"Client brief")

    def test_client_can_preview_own_and_delivered_files_and_gets_preview_metadata(self):
        self.order.status = Order.Status.COMPLETED
        self.order.save(update_fields=["status", "updated_at"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            own_attachment = self.add_attachment(
                "brief.txt",
                b"Client brief",
                uploaded_by=self.client_user,
                kind=OrderAttachment.AttachmentKind.CLIENT_BRIEF,
            )
            submission = OrderSubmission.objects.create(
                order=self.order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.COMPLETED,
                delivered_at=timezone.now(),
            )
            delivered_attachment = self.add_attachment(
                "completed.pdf",
                b"%PDF-1.4 delivered work",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            delivered_attachment.submission = submission
            delivered_attachment.save(update_fields=["submission"])
            self.client.force_login(self.client_user)

            own_response = self.client.get(self.preview_url(own_attachment))
            delivered_response = self.client.get(self.preview_url(delivered_attachment))
            detail_response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
            release_streaming_response(own_response)
            release_streaming_response(delivered_response)

        self.assertEqual(own_response.status_code, 200)
        self.assertEqual(delivered_response.status_code, 200)
        self.assertEqual(detail_response.status_code, 200)
        visible_by_id = {attachment.pk: attachment for attachment in detail_response.context["visible_attachments"]}
        self.assertTrue(visible_by_id[delivered_attachment.pk].is_previewable)
        self.assertEqual(visible_by_id[delivered_attachment.pk].file_type_label, "PDF document (.PDF)")

    def test_client_cannot_preview_unapproved_writer_work(self):
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            attachment = self.add_attachment(
                "unapproved.pdf",
                b"%PDF-1.4 not delivered",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            self.client.force_login(self.client_user)

            response = self.client.get(self.preview_url(attachment))

        self.assertEqual(response.status_code, 403)

    def test_client_keeps_admin_delivered_files_when_order_reenters_revision(self):
        delivered_at = timezone.now()
        self.order.status = Order.Status.REVISION
        self.order.save(update_fields=["status", "updated_at"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            submission = OrderSubmission.objects.create(
                order=self.order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.COMPLETED,
                delivered_at=delivered_at,
                reviewed_at=delivered_at,
                reviewed_by=self.admin_user,
            )
            previewable_attachment = self.add_attachment(
                "delivered.pdf",
                b"%PDF-1.4 delivered work",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            downloadable_attachment = self.add_attachment(
                "delivered.docx",
                b"Word document bytes",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            OrderAttachment.objects.filter(pk__in=[previewable_attachment.pk, downloadable_attachment.pk]).update(
                submission=submission
            )
            self.client.force_login(self.client_user)

            detail_response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
            preview_response = self.client.get(self.preview_url(previewable_attachment))
            download_response = self.client.get(self.download_url(downloadable_attachment))
            release_streaming_response(preview_response)
            release_streaming_response(download_response)

        self.assertEqual(detail_response.status_code, 200)
        visible_ids = {attachment.pk for attachment in detail_response.context["visible_attachments"]}
        self.assertTrue({previewable_attachment.pk, downloadable_attachment.pk}.issubset(visible_ids))
        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(download_response.status_code, 200)

    def test_direct_client_delivery_remains_available_after_a_revision_request(self):
        self.order.status = Order.Status.IN_PROGRESS
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.delivery_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.order.save(update_fields=["status", "payment_status", "delivery_workflow", "updated_at"])

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.writer)
            submission_response = self.client.post(
                reverse("orders:upload_submission", args=[self.order.order_number]),
                {
                    "kind": OrderAttachment.AttachmentKind.COMPLETED_WORK,
                    "files": [SimpleUploadedFile("direct.pdf", b"%PDF-1.4 direct delivery")],
                    "note": "Direct client delivery.",
                },
            )
            self.assertRedirects(
                submission_response,
                reverse("orders:detail", args=[self.order.order_number]),
                fetch_redirect_response=False,
            )
            self.order.refresh_from_db()
            submission = self.order.submissions.get()
            attachment = submission.attachments.get()
            self.assertEqual(self.order.status, Order.Status.COMPLETED)
            self.assertIsNotNone(submission.delivered_at)

            self.client.force_login(self.client_user)
            revision_response = self.client.post(
                reverse("orders:request_revision", args=[self.order.order_number]),
                {"details": "Please make a revision."},
            )
            self.assertRedirects(
                revision_response,
                reverse("orders:detail", args=[self.order.order_number]),
                fetch_redirect_response=False,
            )
            self.order.refresh_from_db()
            preview_response = self.client.get(self.preview_url(attachment))
            download_response = self.client.get(self.download_url(attachment))
            release_streaming_response(preview_response)
            release_streaming_response(download_response)

        self.assertEqual(self.order.status, Order.Status.REVISION)
        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(download_response.status_code, 200)

    def test_non_previewable_file_uses_download_fallback_and_download_endpoint_still_works(self):
        self.order.status = Order.Status.COMPLETED
        self.order.save(update_fields=["status", "updated_at"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            submission = OrderSubmission.objects.create(
                order=self.order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.COMPLETED,
                delivered_at=timezone.now(),
            )
            attachment = self.add_attachment(
                "appendix.docx",
                b"Word document bytes",
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
            )
            attachment.submission = submission
            attachment.save(update_fields=["submission"])
            self.client.force_login(self.client_user)

            preview_response = self.client.get(self.preview_url(attachment))
            download_response = self.client.get(self.download_url(attachment))
            download_body = b"".join(download_response.streaming_content)
            release_streaming_response(preview_response)
            release_streaming_response(download_response)

        self.assertEqual(preview_response.status_code, 200)
        self.assertTrue(preview_response["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(preview_response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(download_response.status_code, 200)
        self.assertTrue(download_response["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(download_body, b"Word document bytes")


@override_settings(SECURE_SSL_REDIRECT=False)
class AdminOrderWorkflowTests(TestCase):
    def setUp(self):
        self.admin_user = self.create_user("admin-ops@example.test", UserRole.ADMIN)
        self.client_user = self.create_user("client-ops@example.test", UserRole.CLIENT)
        self.writer = self.create_user("writer-ops@example.test", UserRole.WRITER)
        self.writer.is_writer_approved = True
        self.writer.save(update_fields=["is_writer_approved"])
        self.level = CourseLevel.objects.create(provider="CIPD", level=7)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="7C001", name="Work and working lives")
        self.deadline = timezone.now() + timedelta(days=7)

    def create_user(self, email, role):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Operations",
            last_name=role.title(),
            phone_number=f"+447701{User.objects.count() + 100000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            is_staff=role == UserRole.ADMIN,
        )

    def make_order(self, *, status=Order.Status.AVAILABLE, paid=True):
        return Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Administrator workflow assessment",
            assignment_description="A detailed assignment brief for operations testing.",
            word_count=550,
            referencing_style="Harvard",
            deadline=self.deadline,
            status=status,
            payment_status=Order.PaymentStatus.PAID if paid else Order.PaymentStatus.PENDING,
        )

    def test_admin_can_create_paid_available_order_for_selected_client(self):
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:admin_create"),
            {
                "client": self.client_user.pk,
                "course_level": self.level.pk,
                "unit": self.unit.pk,
                "assignment_title": "Offline paid client order",
                "assignment_description": "Created by an administrator for a verified client.",
                "word_count": 550,
                "referencing_style": "Harvard",
                "deadline": self.deadline.strftime("%Y-%m-%dT%H:%M"),
                "priority": Order.Priority.STANDARD,
                "writer_rate_per_page": "8.00",
                "delivery_workflow": Order.DeliveryWorkflow.ADMIN_REVIEW,
                "admin_notes": "Manual settlement verified.",
                "make_available": "on",
            },
        )

        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(assignment_title="Offline paid client order")
        self.assertEqual(order.client, self.client_user)
        self.assertEqual(order.status, Order.Status.AVAILABLE)
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(order.writer_rate_per_page, Decimal("8.00"))
        self.assertEqual(order.writer_total, Decimal("16.00"))
        self.assertEqual(order.payments.count(), 1)
        self.assertEqual(order.payments.first().provider, "manual")

    def test_admin_cannot_assign_an_unpaid_order(self):
        order = self.make_order(status=Order.Status.PAYMENT_PENDING, paid=False)
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:assign", args=[order.order_number]),
            {"assigned_writer": self.writer.pk, "writer_rate_per_page": "8.00", "admin_notes": ""},
        )

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertIsNone(order.assigned_writer)

    def test_admin_can_update_an_assigned_order_to_in_progress(self):
        order = self.make_order(status=Order.Status.ASSIGNED)
        order.assigned_writer = self.writer
        order.save(update_fields=["assigned_writer", "updated_at"])
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:update_status", args=[order.order_number]),
            {"status": Order.Status.IN_PROGRESS},
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.IN_PROGRESS)

    def test_status_form_rechecks_the_locked_order_before_saving(self):
        order = self.make_order(status=Order.Status.ASSIGNED)
        order.assigned_writer = self.writer
        order.save(update_fields=["assigned_writer", "updated_at"])
        stale_order = Order.objects.get(pk=order.pk)
        form = OrderStatusForm(
            {"status": Order.Status.IN_PROGRESS},
            order=stale_order,
            actor=self.admin_user,
        )
        self.assertTrue(form.is_valid())

        # Simulate a competing cancellation after the status choices were
        # rendered.  The stale form must not bring the order back to life.
        Order.objects.filter(pk=order.pk).update(status=Order.Status.CANCELLED, cancelled_at=timezone.now())

        with self.assertRaisesMessage(ValueError, "no longer permitted"):
            form.save()

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_admin_approval_records_reviewer_and_delivers_writer_submission(self):
        order = self.make_order(status=Order.Status.AWAITING_REVIEW)
        order.assigned_writer = self.writer
        order.writer_rate_per_page = Decimal("8.00")
        order.save(update_fields=["assigned_writer", "writer_rate_per_page", "writer_total", "updated_at"])
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            submission = OrderSubmission.objects.create(
                order=order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.COMPLETED,
            )
            OrderAttachment.objects.create(
                order=order,
                submission=submission,
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.COMPLETED_WORK,
                file=SimpleUploadedFile("deliverable.txt", b"completed work", content_type="text/plain"),
            )
            self.client.force_login(self.admin_user)

            response = self.client.post(reverse("orders:approve_submission", args=[order.order_number]))

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        submission.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(submission.reviewed_by, self.admin_user)
        self.assertIsNotNone(submission.reviewed_at)
        self.assertIsNotNone(submission.delivered_at)
        self.assertEqual(WriterPayout.objects.get(order=order).amount, order.writer_total)

    def test_admin_can_approve_a_multi_file_completed_submission(self):
        order = self.make_order(status=Order.Status.IN_PROGRESS)
        order.assigned_writer = self.writer
        order.writer_rate_per_page = Decimal("8.00")
        order.save(update_fields=["assigned_writer", "writer_rate_per_page", "writer_total", "updated_at"])

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            self.client.force_login(self.writer)
            submission_response = self.client.post(
                reverse("orders:upload_submission", args=[order.order_number]),
                {
                    "kind": "completed_work",
                    "files": [
                        SimpleUploadedFile("deliverable.pdf", b"completed work", content_type="application/pdf"),
                        SimpleUploadedFile("appendix.xlsx", b"evidence", content_type="application/vnd.ms-excel"),
                    ],
                    "note": "Completed work and supporting evidence.",
                },
            )
            self.assertRedirects(
                submission_response,
                reverse("orders:detail", args=[order.order_number]),
                fetch_redirect_response=False,
            )
            order.refresh_from_db()
            submission = order.submissions.get()
            self.assertEqual(order.status, Order.Status.AWAITING_REVIEW)
            self.assertEqual(submission.attachments.count(), 2)

            self.client.force_login(self.admin_user)
            approval_response = self.client.post(reverse("orders:approve_submission", args=[order.order_number]))

        self.assertRedirects(approval_response, reverse("orders:detail", args=[order.order_number]), fetch_redirect_response=False)
        order.refresh_from_db()
        submission.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(submission.reviewed_by, self.admin_user)
        self.assertIsNotNone(submission.reviewed_at)
        self.assertIsNotNone(submission.delivered_at)

    def test_admin_can_cancel_with_a_recorded_reason(self):
        order = self.make_order(status=Order.Status.ASSIGNED)
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:cancel", args=[order.order_number]),
            {"reason": "The client requested cancellation before work commenced."},
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertIn("client requested", order.cancellation_reason)
        self.assertIsNotNone(order.cancelled_at)

    def test_admin_cancellation_settles_pending_bids_and_clears_their_unread_alerts(self):
        order = self.make_order(status=Order.Status.AVAILABLE)
        bid = OrderBid.objects.create(order=order, writer=self.writer)
        alert = AppNotification.objects.create(
            recipient=self.admin_user,
            order=order,
            kind=AppNotification.Kind.WRITER_BID,
            event_key="bid-alert-before-cancellation",
            title="Pending writer bid",
            body="A writer requested this order.",
        )
        self.client.force_login(self.admin_user)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("orders:cancel", args=[order.order_number]),
                {"reason": "The client withdrew the brief before work began."},
            )

        self.assertEqual(response.status_code, 302)
        bid.refresh_from_db()
        alert.refresh_from_db()
        self.assertEqual(bid.status, OrderBid.Status.NOT_SELECTED)
        self.assertIsNotNone(bid.reviewed_at)
        self.assertIsNotNone(alert.read_at)
        self.assertFalse(
            AppNotification.objects.filter(
                recipient=self.admin_user,
                kind=AppNotification.Kind.WRITER_BID,
                read_at__isnull=True,
            ).exists()
        )

    def test_revision_delivery_requires_a_revised_file(self):
        order = self.make_order(status=Order.Status.REVISION)
        revision = RevisionRequest.objects.create(
            order=order,
            requested_by=self.client_user,
            details="Please revise the evidence section.",
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:process_revision", args=[order.order_number]),
            {"action": "deliver", "note": "Reviewed by operations."},
        )

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        revision.refresh_from_db()
        self.assertEqual(order.status, Order.Status.REVISION)
        self.assertEqual(revision.status, RevisionRequest.Status.OPEN)

    def test_admin_revision_delivery_records_the_submission_for_client_access(self):
        order = self.make_order(status=Order.Status.REVISION)
        order.assigned_writer = self.writer
        order.writer_rate_per_page = Decimal("8.00")
        order.save(update_fields=["assigned_writer", "writer_rate_per_page", "writer_total", "updated_at"])
        revision = RevisionRequest.objects.create(
            order=order,
            requested_by=self.client_user,
            details="Please revise the evidence section.",
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            submission = OrderSubmission.objects.create(
                order=order,
                submitted_by=self.writer,
                kind=OrderSubmission.SubmissionKind.REVISED,
            )
            attachment = OrderAttachment.objects.create(
                order=order,
                submission=submission,
                uploaded_by=self.writer,
                kind=OrderAttachment.AttachmentKind.REVISION,
                file=SimpleUploadedFile("revision.pdf", b"%PDF-1.4 revision"),
            )
            self.client.force_login(self.admin_user)
            captured_sql = []

            def capture_sql(execute, sql, params, many, context):
                captured_sql.append(sql)
                return execute(sql, params, many, context)

            # Query wrappers capture requests even when Django's test runner
            # disables its normal DEBUG query log.
            with connection.execute_wrapper(capture_sql):
                response = self.client.post(
                    reverse("orders:process_revision", args=[order.order_number]),
                    {"action": "deliver", "note": "Reviewed by operations."},
                )
            self.assertRedirects(
                response,
                reverse("orders:detail", args=[order.order_number]),
                fetch_redirect_response=False,
            )
            submission.refresh_from_db()
            self.assertIsNotNone(submission.delivered_at)
            self.assertEqual(submission.reviewed_by, self.admin_user)

            self.client.force_login(self.client_user)
            download_response = self.client.get(
                reverse("orders:download_attachment", args=[order.order_number, attachment.pk])
            )
            release_streaming_response(download_response)

        if connection.features.has_select_for_update:
            locked_queries = [sql for sql in captured_sql if "FOR UPDATE" in sql.upper()]
            self.assertTrue(locked_queries, captured_sql)
            self.assertTrue(all(" DISTINCT " not in sql.upper() for sql in locked_queries), locked_queries)

        order.refresh_from_db()
        revision.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(revision.status, RevisionRequest.Status.RESOLVED)
        self.assertEqual(download_response.status_code, 200)


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientOrderLifecycleTests(TestCase):
    def setUp(self):
        self.client_user = self.create_user("client-lifecycle@example.test", "+447700901001")
        self.other_client = self.create_user("other-lifecycle@example.test", "+447700901002")
        self.level = CourseLevel.objects.create(provider="CIPD", level=7)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="7C001", name="Work and working lives")
        self.order = self.make_order(self.client_user, "Initial brief")

    def create_user(self, email, phone_number):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Client",
            last_name="User",
            phone_number=phone_number,
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )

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

    def edit_data(self, **overrides):
        data = {
            "course_level": self.level.pk,
            "unit": self.unit.pk,
            "assignment_title": "Updated brief",
            "assignment_description": "An updated assessment brief.",
            "word_count": 550,
            "referencing_style": "APA",
            "deadline": (timezone.now() + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M"),
            "priority": Order.Priority.HIGH,
        }
        data.update(overrides)
        return data

    def test_client_can_edit_an_unpaid_order_and_reprice_it(self):
        self.order.delivery_workflow = Order.DeliveryWorkflow.DIRECT_CLIENT
        self.order.save(update_fields=["delivery_workflow", "updated_at"])
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("orders:client_edit", args=[self.order.order_number]),
            self.edit_data(delivery_workflow=Order.DeliveryWorkflow.ADMIN_REVIEW),
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.assignment_title, "Updated brief")
        self.assertEqual(self.order.word_count, 550)
        self.assertEqual(self.order.total_price, Decimal("24.00"))
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.assertEqual(self.order.delivery_workflow, Order.DeliveryWorkflow.DIRECT_CLIENT)

    def test_client_edit_is_scoped_and_blocked_after_payment_or_processing_checkout(self):
        self.client.force_login(self.other_client)
        other_client_response = self.client.get(reverse("orders:client_edit", args=[self.order.order_number]))
        self.assertEqual(other_client_response.status_code, 404)

        self.client.force_login(self.client_user)
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        paid_response = self.client.get(reverse("orders:client_edit", args=[self.order.order_number]))
        self.assertEqual(paid_response.status_code, 403)

        self.order.payment_status = Order.PaymentStatus.PENDING
        self.order.status = Order.Status.PAYMENT_PENDING
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
        )
        processing_response = self.client.get(reverse("orders:client_edit", args=[self.order.order_number]))
        self.assertEqual(processing_response.status_code, 403)

    def test_client_can_cancel_paid_unassigned_order_while_unpaid_order_can_be_deleted(self):
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.save(update_fields=["payment_status", "status", "updated_at"])
        self.client.force_login(self.client_user)

        cancel_response = self.client.post(
            reverse("orders:client_cancel", args=[self.order.order_number]),
            {"reason": "My course timetable changed before work began."},
        )

        self.assertRedirects(cancel_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.CANCELLED)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertIn("timetable", self.order.cancellation_reason)

        unpaid_order = self.make_order(self.client_user, "Unpaid brief to remove")
        delete_response = self.client.post(reverse("orders:delete_draft", args=[unpaid_order.order_number]))
        self.assertRedirects(delete_response, reverse("orders:list"), fetch_redirect_response=False)
        self.assertFalse(Order.objects.filter(pk=unpaid_order.pk).exists())

    def test_client_cancellation_is_scoped_to_owner(self):
        self.client.force_login(self.other_client)

        response = self.client.post(
            reverse("orders:client_cancel", args=[self.order.order_number]),
            {"reason": "Not my order."},
        )

        self.assertEqual(response.status_code, 404)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.DRAFT)

    def test_client_cannot_cancel_or_delete_while_a_checkout_is_processing(self):
        Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
        )
        self.client.force_login(self.client_user)

        cancel_response = self.client.post(
            reverse("orders:client_cancel", args=[self.order.order_number]),
            {"reason": "Attempt during checkout."},
        )
        delete_response = self.client.post(reverse("orders:delete_draft", args=[self.order.order_number]))

        self.assertEqual(cancel_response.status_code, 403)
        self.assertRedirects(delete_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertTrue(Order.objects.filter(pk=self.order.pk).exists())

    def test_client_payment_pending_filter_excludes_cancelled_orders(self):
        cancelled_order = self.make_order(self.client_user, "Cancelled pending order")
        cancelled_order.status = Order.Status.CANCELLED
        cancelled_order.save(update_fields=["status", "updated_at"])
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("orders:list"), {"payment": Order.PaymentStatus.PENDING})

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.order, response.context["orders"])
        self.assertNotIn(cancelled_order, response.context["orders"])


@override_settings(SECURE_SSL_REDIRECT=False)
class ExternalPaymentConfirmationTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            email="external-payment-admin@example.test",
            password="Strong!Pass123",
            first_name="External",
            last_name="Administrator",
            phone_number="+447700901101",
            country=Country.UNITED_KINGDOM,
        )
        self.client_user = User.objects.create_user(
            email="external-payment-client@example.test",
            password="Strong!Pass123",
            first_name="External",
            last_name="Client",
            phone_number="+447700901102",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.writer = User.objects.create_user(
            email="external-payment-writer@example.test",
            password="Strong!Pass123",
            first_name="External",
            last_name="Writer",
            phone_number="+447700901103",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
            is_writer_approved=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(
            course_level=self.level,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )
        self.order = self.make_draft_order()

    def make_draft_order(self, title="Externally paid draft"):
        return Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            assignment_description="A detailed assignment brief awaiting externally verified payment.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=7),
        )

    def confirmation_data(self, **overrides):
        data = {
            "external_payment_reference": "bank-transfer-20260825-001",
            "confirmation_note": "Bank transfer received and reconciled against the client reference.",
            "confirmation": "on",
        }
        data.update(overrides)
        return data

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_admin_can_confirm_external_payment_for_an_unpaid_draft(self, send_confirmation):
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        payment = Payment.objects.get(order=self.order)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertEqual(payment.provider, Payment.Provider.MANUAL)
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)
        self.assertEqual(payment.provider_reference, "bank-transfer-20260825-001")
        self.assertEqual(payment.provider_payload["confirmation_note"], self.confirmation_data()["confirmation_note"])
        self.assertEqual(payment.invoice_number, f"INV-{payment.pk:06d}")
        self.assertEqual(payment.receipt_number, f"RCT-{payment.pk:06d}")
        send_confirmation.assert_called_once()

        event = AuditLog.objects.get(action="order.external_payment_confirmed", object_id=str(self.order.pk))
        self.assertEqual(event.actor, self.admin_user)
        self.assertEqual(event.metadata["payment_id"], payment.pk)
        self.assertNotIn("bank-transfer-20260825-001", str(event.metadata))
        self.assertNotIn(self.confirmation_data()["confirmation_note"], str(event.metadata))

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_admin_can_confirm_an_external_usd_payment_and_snapshot_the_usd_quote(self, send_confirmation):
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(currency=Order.Currency.USD),
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.order.refresh_from_db()
        payment = Payment.objects.get(order=self.order)
        self.assertEqual(self.order.currency, Order.Currency.USD)
        self.assertEqual(self.order.price_per_page_snapshot, Decimal("16.00"))
        self.assertEqual(self.order.total_price, Decimal("32.00"))
        self.assertEqual(payment.currency, Payment.Currency.USD)
        self.assertEqual(payment.amount, Decimal("32.00"))
        send_confirmation.assert_called_once()

    def test_confirmation_form_requires_an_external_reference_and_note(self):
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            {"external_payment_reference": "", "confirmation_note": "", "confirmation": ""},
        )

        self.assertEqual(response.status_code, 200)
        form = response.context["external_payment_confirmation_form"]
        self.assertIn("external_payment_reference", form.errors)
        self.assertIn("confirmation_note", form.errors)
        self.assertIn("confirmation", form.errors)
        self.assertFalse(Payment.objects.filter(order=self.order).exists())

    def test_client_cannot_confirm_an_external_payment(self):
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )

        self.assertEqual(response.status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertFalse(Payment.objects.filter(order=self.order).exists())

    def test_writer_cannot_confirm_an_external_payment(self):
        self.client.force_login(self.writer)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )

        self.assertEqual(response.status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertFalse(Payment.objects.filter(order=self.order).exists())

    @patch("payments.views.release_checkout", return_value="still_open")
    def test_checkout_still_open_with_provider_blocks_external_confirmation(self, release):
        Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.PROCESSING,
            checkout_reference="cs_test_open",
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        release.assert_called_once()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.DRAFT)
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PENDING)
        self.assertFalse(Payment.objects.filter(order=self.order, provider=Payment.Provider.MANUAL).exists())

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_abandoned_online_checkout_does_not_block_external_confirmation(self, send_confirmation):
        Payment.objects.create(
            order=self.order,
            client=self.client_user,
            provider=Payment.Provider.STRIPE,
            amount=self.order.total_price,
            status=Payment.Status.CANCELLED,
            checkout_reference="cs_test_abandoned",
        )
        self.client.force_login(self.admin_user)

        response = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(self.order.status, Order.Status.AVAILABLE)
        self.assertTrue(Payment.objects.filter(order=self.order, provider=Payment.Provider.MANUAL, status=Payment.Status.SUCCEEDED).exists())

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_duplicate_confirmation_is_rejected_and_keeps_one_payment(self, send_confirmation):
        self.client.force_login(self.admin_user)
        url = reverse("orders:confirm_external_payment", args=[self.order.order_number])

        first = self.client.post(url, self.confirmation_data())
        second = self.client.post(url, self.confirmation_data())

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(Payment.objects.filter(order=self.order).count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="order.external_payment_confirmed").count(), 1)
        send_confirmation.assert_called_once()

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_duplicate_external_reference_cannot_settle_a_second_order(self, send_confirmation):
        second_order = self.make_draft_order("Second external-payment draft")
        self.client.force_login(self.admin_user)

        first = self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )
        second = self.client.post(
            reverse("orders:confirm_external_payment", args=[second_order.order_number]),
            self.confirmation_data(),
        )

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 200)
        second_order.refresh_from_db()
        self.assertEqual(second_order.status, Order.Status.DRAFT)
        self.assertEqual(second_order.payment_status, Order.PaymentStatus.PENDING)
        self.assertFalse(Payment.objects.filter(order=second_order).exists())
        send_confirmation.assert_called_once()

    @patch("payments.notifications.send_payment_confirmation_once")
    def test_confirmed_order_is_published_to_writers_before_a_rate_is_set(self, send_confirmation):
        self.client.force_login(self.admin_user)
        self.client.post(
            reverse("orders:confirm_external_payment", args=[self.order.order_number]),
            self.confirmation_data(),
        )
        self.order.refresh_from_db()

        self.assertTrue(Order.objects.available_to_writers().filter(pk=self.order.pk).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class OrderBidWorkflowTests(TestCase):
    def setUp(self):
        self.admin_user = self.create_user("bid-admin@example.test", UserRole.ADMIN)
        self.client_user = self.create_user("bid-client@example.test", UserRole.CLIENT)
        self.writer = self.create_user("bid-writer@example.test", UserRole.WRITER, approved=True)
        self.other_writer = self.create_user("other-bid-writer@example.test", UserRole.WRITER, approved=True)
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Performance")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Bid-ready paid order",
            assignment_description="A detailed assignment brief for bid workflow testing.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
        )

    def create_user(self, email, role, *, approved=False):
        user = User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Bid",
            last_name=role.title(),
            phone_number=f"+447703{User.objects.count() + 100000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
        )
        if approved:
            user.is_writer_approved = True
            user.save(update_fields=["is_writer_approved"])
        return user

    def test_paid_available_order_without_writer_rate_is_visible_and_accepts_a_bid(self):
        self.assertIsNone(self.order.writer_rate_per_page)
        self.client.force_login(self.writer)

        list_response = self.client.get(reverse("orders:list"), {"status": Order.Status.AVAILABLE})
        detail_response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        bid_response = self.client.post(
            reverse("orders:submit_bid", args=[self.order.order_number]),
            {"message": "I am available to complete this assignment before its deadline."},
        )

        self.assertContains(list_response, self.order.order_number)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "Submit bid")
        self.assertRedirects(bid_response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        bid = OrderBid.objects.get(order=self.order, writer=self.writer)
        self.assertEqual(bid.status, OrderBid.Status.PENDING)
        self.assertIn("available to complete", bid.message)
        self.assertTrue(
            AppNotification.objects.filter(
                recipient=self.admin_user,
                order=self.order,
                kind=AppNotification.Kind.WRITER_BID,
                link=reverse("orders:assign", args=[self.order.order_number]),
            ).exists()
        )

    def test_writer_cannot_bid_on_an_unpaid_or_non_available_order(self):
        self.order.payment_status = Order.PaymentStatus.PENDING
        self.order.save(update_fields=["payment_status", "updated_at"])
        self.client.force_login(self.writer)

        response = self.client.post(reverse("orders:submit_bid", args=[self.order.order_number]), {"message": "Please assign me."})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(OrderBid.objects.filter(order=self.order).exists())

    def test_assigning_a_writer_marks_their_bid_selected_and_closes_competing_bids(self):
        selected_bid, _ = OrderBid.submit(order_id=self.order.pk, writer=self.writer, message="I can take this.")
        other_bid, _ = OrderBid.submit(order_id=self.order.pk, writer=self.other_writer, message="I am also available.")

        self.order.assign_to(self.writer)

        selected_bid.refresh_from_db()
        other_bid.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.order.assigned_writer, self.writer)
        self.assertEqual(self.order.status, Order.Status.ASSIGNED)
        self.assertEqual(selected_bid.status, OrderBid.Status.SELECTED)
        self.assertEqual(other_bid.status, OrderBid.Status.NOT_SELECTED)

        self.order.assign_to(self.other_writer)

        selected_bid.refresh_from_db()
        other_bid.refresh_from_db()
        self.assertEqual(selected_bid.status, OrderBid.Status.NOT_SELECTED)
        self.assertEqual(other_bid.status, OrderBid.Status.SELECTED)

    def test_assignment_form_uses_locked_prior_writer_and_rate_not_stale_instance_values(self):
        stale_order = Order.objects.get(pk=self.order.pk)
        form = OrderAssignmentForm(
            {
                "assigned_writer": self.writer.pk,
                "writer_rate_per_page": "9.50",
                "admin_notes": "New administrator allocation terms.",
            },
            instance=stale_order,
        )
        self.assertTrue(form.is_valid())

        # Simulate another administrator completing an assignment after this
        # browser form has been validated but before it is saved.
        self.order.assign_to(
            self.other_writer,
            writer_rate_per_page=Decimal("7.00"),
            admin_notes="The first administrator's notes.",
        )

        saved_order = form.save()

        saved_order.refresh_from_db()
        self.assertEqual(form.previous_writer_id, self.other_writer.pk)
        self.assertEqual(saved_order.assigned_writer, self.writer)
        self.assertEqual(saved_order.writer_rate_per_page, Decimal("9.50"))
        self.assertEqual(saved_order.writer_total, saved_order.page_count * Decimal("9.50"))
        self.assertEqual(saved_order.admin_notes, "New administrator allocation terms.")

    def test_assignment_settles_pending_bid_alerts_so_they_leave_the_unread_count(self):
        selected_bid = OrderBid.objects.create(order=self.order, writer=self.writer)
        other_bid = OrderBid.objects.create(order=self.order, writer=self.other_writer)
        alert = AppNotification.objects.create(
            recipient=self.admin_user,
            order=self.order,
            kind=AppNotification.Kind.WRITER_BID,
            event_key="bid-alert-before-assignment",
            title="Pending writer bid",
            body="A writer requested this order.",
        )

        self.order.assign_to(self.writer, writer_rate_per_page=Decimal("8.00"))

        selected_bid.refresh_from_db()
        other_bid.refresh_from_db()
        alert.refresh_from_db()
        self.assertEqual(selected_bid.status, OrderBid.Status.SELECTED)
        self.assertEqual(other_bid.status, OrderBid.Status.NOT_SELECTED)
        self.assertIsNotNone(alert.read_at)
        self.assertFalse(
            AppNotification.objects.filter(
                recipient=self.admin_user,
                kind=AppNotification.Kind.WRITER_BID,
                read_at__isnull=True,
            ).exists()
        )

    def test_admin_can_review_pending_bids_without_losing_direct_assignment_choice(self):
        OrderBid.submit(order_id=self.order.pk, writer=self.writer, message="I can start promptly.")
        self.client.force_login(self.admin_user)

        detail_response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        assign_response = self.client.get(reverse("orders:assign", args=[self.order.order_number]))

        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, "Writer bid requests")
        self.assertContains(detail_response, self.writer.full_name)
        self.assertContains(detail_response, "assign a writer who has not submitted a bid")
        self.assertEqual(assign_response.status_code, 200)
        self.assertContains(assign_response, "Writer bid requests")
        self.assertContains(assign_response, self.writer.full_name)


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientStatusRouteTests(TestCase):
    """Learners must cancel through the dedicated flow, never the generic status route."""

    def test_client_cannot_cancel_through_the_generic_status_route(self):
        learner = User.objects.create_user(
            email="route-learner@example.test",
            password="Strong!Pass123",
            first_name="Route",
            last_name="Learner",
            phone_number="+447700907001",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        order = Order.objects.create(
            client=learner,
            course_level=level,
            assignment_title="Draft",
            assignment_description="Brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )
        self.client.force_login(learner)

        response = self.client.post(reverse("orders:update_status", args=[order.order_number]), {"status": Order.Status.CANCELLED})

        self.assertEqual(response.status_code, 403)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DRAFT)
