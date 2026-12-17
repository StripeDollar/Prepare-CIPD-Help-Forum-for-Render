"""Writers never see what the client paid; they see their own pay once assigned."""

from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit

from .models import Order


@override_settings(SECURE_SSL_REDIRECT=False)
class WriterPricePrivacyTests(TestCase):
    def setUp(self):
        self.writer = User.objects.create_user(
            email="writer@example.test", password="Strong!Pass123", first_name="Wendy", last_name="Writer",
            phone_number="+447700908001", country=Country.UNITED_KINGDOM, role=UserRole.WRITER,
            is_email_verified=True, is_writer_approved=True,
        )
        client = User.objects.create_user(
            email="learner@example.test", password="Strong!Pass123", first_name="Lee", last_name="Learner",
            phone_number="+447700908002", country=Country.UNITED_KINGDOM, role=UserRole.CLIENT, is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Organisational performance")
        self.order = Order.objects.create(
            client=client, course_level=level, unit=unit, assignment_title="Assessment",
            assignment_description="A detailed assessment brief.", word_count=2750, referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=7),
        )
        self.order.payment_status = Order.PaymentStatus.PAID
        self.order.status = Order.Status.AVAILABLE
        self.order.writer_rate_per_page = Decimal("7.25")
        self.order.save()
        self.order.refresh_from_db()
        self.client_price = self.order.display_total
        self.writer_pay = f"GBP {self.order.writer_total}"
        self.client.force_login(self.writer)

    def writer_pages(self):
        return [
            self.client.get(reverse("dashboard:writer")),
            self.client.get(reverse("orders:list")),
            self.client.get(reverse("orders:list") + "?status=available"),
            self.client.get(reverse("orders:detail", args=[self.order.order_number])),
        ]

    def test_available_order_shows_no_amounts_to_writers(self):
        self.assertTrue(self.client_price)
        for response in self.writer_pages():
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, self.client_price)
            self.assertNotContains(response, str(self.order.total_price))
            self.assertNotContains(response, str(self.order.writer_total))
            self.assertNotContains(response, "7.25")

    def test_assigned_writer_sees_only_their_own_pay(self):
        self.order.assigned_writer = self.writer
        self.order.status = Order.Status.IN_PROGRESS
        self.order.save()
        for response in self.writer_pages():
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, self.client_price)
            self.assertNotContains(response, str(self.order.total_price))
        detail = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        self.assertContains(detail, self.writer_pay)
        self.assertContains(self.client.get(reverse("orders:list")), self.writer_pay)
