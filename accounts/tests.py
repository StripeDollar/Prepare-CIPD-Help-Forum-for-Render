from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.test import TestCase, override_settings
from django.core.cache import cache
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from catalog.models import CourseLevel, CourseUnit
from orders.models import Order

from .forms import AdminUserCreateForm, AdminUserProfileForm, AdminWriterCreateForm, ClientRegistrationForm
from .models import Country, EmailChangeRequest, PhoneChangeRequest, User, UserRole
from .validators import validate_allowed_account_email


@override_settings(SECURE_SSL_REDIRECT=False)
class JwtVerificationTests(TestCase):
    def create_user(self, email, verified):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Token",
            last_name="User",
            phone_number="+447700900099",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=verified,
        )

    def test_unverified_account_cannot_obtain_jwt(self):
        self.create_user("unverified@example.test", verified=False)

        response = self.client.post(
            reverse("token_obtain_pair"),
            {"email": "unverified@example.test", "password": "Strong!Pass123"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 401)

    def test_verified_account_can_obtain_jwt(self):
        self.create_user("verified@example.test", verified=True)

        response = self.client.post(
            reverse("token_obtain_pair"),
            {"email": "verified@example.test", "password": "Strong!Pass123"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("access", response.json())
        self.assertIn("refresh", response.json())


@override_settings(SECURE_SSL_REDIRECT=False)
class WorldwideCountryTests(TestCase):
    def test_country_catalogue_contains_global_iso_entries(self):
        countries = dict(Country.choices)

        self.assertEqual(len(countries), 249)
        self.assertEqual(countries["KE"], "Kenya")
        self.assertEqual(countries["US"], "United States")
        self.assertEqual(countries["GB"], "United Kingdom")

    def test_registration_accepts_country_outside_the_original_list(self):
        response = self.client.post(
            reverse("accounts:register_client"),
            {
                "first_name": "Amina",
                "last_name": "Njoroge",
                "email": "amina@example.com",
                "phone_number": "+254712345678",
                "country": "KE",
                "password1": "Worldwide!Pass2026",
                "password2": "Worldwide!Pass2026",
            },
        )

        self.assertRedirects(response, reverse("accounts:verification_pending"), fetch_redirect_response=False)
        self.assertEqual(User.objects.get(email="amina@example.com").country, "KE")


@override_settings(SECURE_SSL_REDIRECT=False)
class AccountHardeningTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email="safe.redirect@gmail.com",
            password=self.password,
            first_name="Safe",
            last_name="Redirect",
            phone_number="+447700900077",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )

    def _registration_data(self, email):
        return {
            "first_name": "Registration",
            "last_name": "Failure",
            "email": email,
            "phone_number": "+254712345678",
            "country": "KE",
            "password1": "Worldwide!Pass2026",
            "password2": "Worldwide!Pass2026",
        }

    def test_login_rejects_external_scheme_relative_and_backslash_next_urls(self):
        unsafe_urls = (
            "https://attacker.example/landing",
            "//attacker.example/landing",
            r"\\attacker.example\landing",
            r"/\attacker.example/landing",
        )
        for next_url in unsafe_urls:
            with self.subTest(next_url=next_url):
                response = self.client.post(
                    reverse("accounts:login"),
                    {"email": self.user.email, "password": self.password, "next": next_url},
                )

                self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
                self.client.logout()

    def test_login_keeps_a_local_next_url(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"email": self.user.email, "password": self.password, "next": "/orders/new/"},
        )

        self.assertRedirects(response, "/orders/new/", fetch_redirect_response=False)

    def test_login_page_retains_safe_next_and_offers_account_choice(self):
        next_url = reverse("orders:create")
        response = self.client.get(reverse("accounts:login"), {"next": next_url})
        account_choice_url = f"{reverse('register')}?{urlencode({'next': next_url})}"

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'name="next" value="{next_url}"')
        self.assertContains(response, f'href="{account_choice_url}"')

    def test_registration_retains_safe_next_until_email_verification(self):
        next_url = reverse("orders:create")
        with patch("accounts.views.send_mail", return_value=1):
            response = self.client.post(
                reverse("accounts:register_client"),
                {**self._registration_data("continue.order@gmail.com"), "next": next_url},
            )

        self.assertRedirects(response, reverse("accounts:verification_pending"), fetch_redirect_response=False)
        self.assertEqual(self.client.session["post_verification_next"], next_url)

    def test_registration_rolls_back_when_verification_delivery_reports_zero(self):
        email = "delivery.zero@gmail.com"
        with patch("accounts.views.send_mail", return_value=0) as send:
            response = self.client.post(reverse("accounts:register_client"), self._registration_data(email))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "We could not send a verification link")
        self.assertFalse(User.objects.filter(email=email).exists())
        self.assertEqual(send.call_args.kwargs["fail_silently"], False)

        with patch("accounts.views.send_mail", return_value=1):
            retry = self.client.post(reverse("accounts:register_client"), self._registration_data(email))
        self.assertRedirects(retry, reverse("accounts:verification_pending"), fetch_redirect_response=False)

    def test_registration_rolls_back_when_verification_delivery_raises(self):
        email = "delivery.exception@gmail.com"
        with patch("accounts.views.send_mail", side_effect=OSError("SMTP unavailable")):
            response = self.client.post(reverse("accounts:register_client"), self._registration_data(email))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "We could not send a verification link")
        self.assertFalse(User.objects.filter(email=email).exists())

    def test_invalid_email_verification_link_renders_an_accessible_error(self):
        response = self.client.get(
            reverse(
                "accounts:verify_email",
                kwargs={"uidb64": "invalid", "token": "not-a-valid-token"},
            )
        )

        self.assertEqual(response.status_code, 400)
        content = response.content.decode()
        self.assertIn("This verification link is invalid or has expired.", content)
        self.assertIn('class="form-alert form-alert--error"', content)
        self.assertIn('role="alert"', content)
        self.assertIn(reverse("accounts:login"), content)


@override_settings(SECURE_SSL_REDIRECT=False)
class AccountManagementTests(TestCase):
    password = "Strong!Pass123"

    def create_user(self, email, role, **kwargs):
        defaults = {
            "password": self.password,
            "first_name": "Test",
            "last_name": role.title(),
            "phone_number": f"+447700{User.objects.count() + 900000:06d}",
            "country": Country.UNITED_KINGDOM,
            "role": role,
            "is_email_verified": True,
        }
        defaults.update(kwargs)
        return User.objects.create_user(email=email, **defaults)

    def setUp(self):
        self.admin = self.create_user(
            "admin@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.client_user = self.create_user("client@example.test", UserRole.CLIENT)
        self.writer = self.create_user("writer@example.test", UserRole.WRITER, is_writer_approved=True)

    def test_admin_can_filter_writer_list_and_create_writer(self):
        pending_writer = self.create_user("pending@example.test", UserRole.WRITER, is_writer_approved=False)
        self.client.force_login(self.admin)

        response = self.client.get(reverse("accounts:writer_list"), {"approval": "pending"})

        self.assertContains(response, pending_writer.email)
        self.assertNotContains(response, self.writer.email)

        response = self.client.post(
            reverse("accounts:writer_create"),
            {
                "first_name": "New",
                "last_name": "Writer",
                "email": "new.writer@example.com",
                "phone_number": "+447700900099",
                "country": "GB",
                "password1": "NewWriter!Pass123",
                "password2": "NewWriter!Pass123",
                "status": "active",
                "is_email_verified": "on",
                "is_writer_approved": "on",
            },
        )

        created = User.objects.get(email="new.writer@example.com")
        self.assertRedirects(response, reverse("accounts:user_detail", args=[created.pk]), fetch_redirect_response=False)
        self.assertEqual(created.role, UserRole.WRITER)
        self.assertTrue(created.is_email_verified)
        self.assertTrue(created.is_writer_approved)

    def test_admin_can_edit_client_profile_and_status(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("accounts:user_edit", args=[self.client_user.pk]),
            {
                "first_name": "Updated",
                "last_name": "Client",
                "email": "replacement@example.com",
                "phone_number": "+447700911111",
                "country": "KE",
                "status": "suspended",
                "is_email_verified": "on",
                "address_line_1": "21 Example Street",
                "address_line_2": "",
                "city": "Nairobi",
                "postal_code": "00100",
                "bio": "Updated account profile.",
                "notification_email": "on",
                "notification_messages": "on",
            },
        )

        self.assertRedirects(response, reverse("accounts:user_detail", args=[self.client_user.pk]), fetch_redirect_response=False)
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.first_name, "Updated")
        self.assertEqual(self.client_user.country, "KE")
        self.assertEqual(self.client_user.status, "suspended")
        self.assertFalse(self.client_user.is_active)
        self.assertEqual(self.client_user.email, "replacement@example.com")
        self.assertEqual(self.client_user.phone_number, "+447700911111")
        self.assertFalse(self.client_user.is_email_verified)
        self.assertEqual(self.client_user.profile.city, "Nairobi")

    @patch("accounts.views.send_mail", side_effect=OSError("mail provider unavailable"))
    def test_admin_email_edit_keeps_existing_email_when_verification_delivery_fails(self, mocked_send_mail):
        self.client.force_login(self.admin)
        original_email = self.client_user.email

        response = self.client.post(
            reverse("accounts:user_edit", args=[self.client_user.pk]),
            {
                "first_name": "Recovered",
                "last_name": "Client",
                "email": "replacement@example.com",
                "phone_number": "+447700911111",
                "country": "KE",
                "status": "active",
                "is_email_verified": "on",
                "address_line_1": "21 Example Street",
                "address_line_2": "",
                "city": "Nairobi",
                "postal_code": "00100",
                "bio": "Updated account profile.",
                "notification_email": "on",
                "notification_messages": "on",
            },
        )

        self.assertRedirects(response, reverse("accounts:user_detail", args=[self.client_user.pk]), fetch_redirect_response=False)
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.email, original_email)
        self.assertTrue(self.client_user.is_email_verified)
        self.assertEqual(self.client_user.first_name, "Recovered")
        self.assertEqual(self.client_user.phone_number, "+447700911111")
        mocked_send_mail.assert_called_once()

    def test_password_change_requires_current_password_and_preserves_session(self):
        self.client.force_login(self.client_user)
        response = self.client.post(
            reverse("accounts:change_password"),
            {
                "current_password": "Wrong!Pass123",
                "new_password": "Changed!Pass123",
                "confirm_password": "Changed!Pass123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.check_password(self.password))

        response = self.client.post(
            reverse("accounts:change_password"),
            {
                "current_password": self.password,
                "new_password": "Changed!Pass123",
                "confirm_password": "Changed!Pass123",
            },
        )

        self.assertRedirects(response, reverse("accounts:change_password"), fetch_redirect_response=False)
        self.client_user.refresh_from_db()
        self.assertTrue(self.client_user.check_password("Changed!Pass123"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.client_user.pk)

    def test_writer_delete_requires_no_operational_history(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("accounts:writer_delete", args=[self.writer.pk]), {"confirmation": "DELETE"})

        self.assertRedirects(response, reverse("accounts:writer_list"), fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(pk=self.writer.pk).exists())

    def test_writer_delete_is_blocked_when_assigned_orders_exist(self):
        from catalog.models import CourseLevel, CourseUnit
        from orders.models import Order

        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(course_level=level, code="3CO01", name="Business context")
        order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Protected assignment",
            assignment_description="A detailed assignment brief.",
            word_count=500,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=4),
        )
        order.payment_status = Order.PaymentStatus.PAID
        order.status = Order.Status.AVAILABLE
        order.save(update_fields=["payment_status", "status", "updated_at"])
        order.assign_to(self.writer)
        self.client.force_login(self.admin)

        response = self.client.post(reverse("accounts:writer_delete", args=[self.writer.pk]), {"confirmation": "DELETE"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "assigned orders")
        self.assertTrue(User.objects.filter(pk=self.writer.pk).exists())

    def test_writer_delete_is_blocked_when_order_bids_exist(self):
        from catalog.models import CourseLevel, CourseUnit
        from orders.models import Order, OrderBid

        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Evidence-based practice")
        order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Bid history must be retained",
            assignment_description="A detailed assignment brief with an allocation request.",
            word_count=500,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=4),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
        )
        OrderBid.objects.create(order=order, writer=self.writer)
        self.client.force_login(self.admin)

        response = self.client.post(reverse("accounts:writer_delete", args=[self.writer.pk]), {"confirmation": "DELETE"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "order bids")
        self.assertTrue(User.objects.filter(pk=self.writer.pk).exists())

    def test_admin_available_order_metric_excludes_unpaid_available_rows(self):
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(course_level=level, code="3CO01", name="Business context")
        paid_order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Paid marketplace order",
            assignment_description="A paid order ready for a writer allocation.",
            word_count=500,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=4),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
        )
        unpaid_order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Unpaid row with a stale available status",
            assignment_description="This row must not be shown as ready for writer allocation.",
            word_count=500,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=4),
            payment_status=Order.PaymentStatus.PENDING,
            status=Order.Status.AVAILABLE,
        )
        self.client.force_login(self.admin)

        response = self.client.get(reverse("dashboard:admin"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["admin_metrics"]["available_orders"], 1)
        self.assertTrue(Order.objects.available_to_writers().filter(pk=paid_order.pk).exists())
        self.assertFalse(Order.objects.available_to_writers().filter(pk=unpaid_order.pk).exists())

    def test_unread_message_context_is_scoped_to_participating_client(self):
        from communications.models import Conversation, Message

        conversation = Conversation.objects.create(created_by=self.admin, subject="Order update")
        conversation.participants.add(self.admin, self.client_user)
        Message.objects.create(conversation=conversation, sender=self.admin, body="Your order has an update.")
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("dashboard:client"))

        self.assertEqual(response.context["unread_messages_count"], 1)

    def test_admin_account_detail_and_activity_screens_render(self):
        self.client.force_login(self.admin)

        detail_response = self.client.get(reverse("accounts:user_detail", args=[self.client_user.pk]))
        activity_response = self.client.get(reverse("accounts:activity"))

        self.assertContains(detail_response, self.client_user.email)
        self.assertContains(activity_response, "Activity and notifications")


@override_settings(
    SECURE_SSL_REDIRECT=False,
    USER_PRESENCE_TIMEOUT_SECONDS=300,
    USER_PRESENCE_UPDATE_INTERVAL_SECONDS=60,
)
class PresenceTrackingTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        self.admin = User.objects.create_user(
            email="presence.admin@gmail.com",
            password=self.password,
            first_name="Presence",
            last_name="Admin",
            phone_number="+447700900155",
            country=Country.UNITED_KINGDOM,
            role=UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_email_verified=True,
        )
        self.client_user = User.objects.create_user(
            email="presence.client@gmail.com",
            password=self.password,
            first_name="Presence",
            last_name="Client",
            phone_number="+447700900156",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )

    def test_authenticated_request_records_presence_visible_to_administrator(self):
        self.client.force_login(self.client_user)
        self.client.get(reverse("accounts:profile"))
        self.client_user.refresh_from_db()

        self.assertIsNotNone(self.client_user.last_seen_at)
        self.assertTrue(self.client_user.is_online)

        self.client.force_login(self.admin)
        response = self.client.get(reverse("accounts:user_detail", args=[self.client_user.pk]))

        self.assertContains(response, "Online now")
        self.assertContains(response, "Last active")

    def test_stale_or_inactive_account_is_offline(self):
        self.client_user.last_seen_at = timezone.now() - timedelta(seconds=301)
        self.client_user.save(update_fields=["last_seen_at"])
        self.assertFalse(self.client_user.is_online)

        self.client_user.last_seen_at = timezone.now()
        self.client_user.is_active = False
        self.client_user.save(update_fields=["last_seen_at", "is_active"])
        self.assertFalse(self.client_user.is_online)


@override_settings(SECURE_SSL_REDIRECT=False, PHONE_CHANGE_CODE_TTL_MINUTES=15)
class PhoneChangeSecurityTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email="phone.owner@example.test",
            password=self.password,
            first_name="Phone",
            last_name="Owner",
            phone_number="+447700900101",
            country=Country.UNITED_KINGDOM,
            role=UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_email_verified=True,
        )
        self.client.force_login(self.user)

    def _request_change(self, new_phone_number="+447700900102"):
        captured = {}

        def capture_code(user, code):
            captured["recipient"] = user.email
            captured["code"] = code

        with patch("accounts.views._send_phone_change_code", side_effect=capture_code):
            response = self.client.post(
                reverse("accounts:request_phone_change"),
                {
                    "current_phone_number": self.user.phone_number,
                    "new_phone_number": new_phone_number,
                    "confirm_phone_number": new_phone_number,
                    "current_password": self.password,
                },
            )
        return response, captured

    def test_phone_change_requires_current_password_and_keeps_old_number(self):
        response = self.client.post(
            reverse("accounts:request_phone_change"),
            {
                "current_phone_number": self.user.phone_number,
                "new_phone_number": "+447700900102",
                "confirm_phone_number": "+447700900102",
                "current_password": "Wrong!Pass123",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "current password is incorrect")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")
        self.assertFalse(PhoneChangeRequest.objects.filter(user=self.user).exists())

    def test_request_sends_code_to_existing_email_and_retains_phone_until_confirmed(self):
        response, captured = self._request_change()

        self.assertRedirects(response, reverse("accounts:confirm_phone_change"), fetch_redirect_response=False)
        self.assertEqual(captured["recipient"], self.user.email)
        self.assertRegex(captured["code"], r"^\d{6}$")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")
        pending = PhoneChangeRequest.active_for(self.user)
        self.assertIsNotNone(pending)
        self.assertEqual(pending.new_phone_number, "+447700900102")
        self.assertNotEqual(pending.code_hash, captured["code"])

    def test_wrong_expired_and_replayed_codes_are_rejected(self):
        _, captured = self._request_change()
        response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": "000000"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "invalid or has expired")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")

        pending = PhoneChangeRequest.active_for(self.user)
        pending.expires_at = timezone.now() - timedelta(seconds=1)
        pending.save(update_fields=["expires_at"])
        response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:request_phone_change"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")

        _, captured = self._request_change("+447700900103")
        with patch("accounts.views._send_phone_change_notice") as notify:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notify.assert_called_once_with(self.user, "+447700900101", "+447700900103")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900103")

        response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:request_phone_change"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900103")

    def test_resend_invalidates_previous_code(self):
        _, original = self._request_change()
        replacement = {}

        def capture_code(user, code):
            replacement["code"] = code

        with patch("accounts.views._send_phone_change_code", side_effect=capture_code):
            response = self.client.post(reverse("accounts:resend_phone_change_code"))
        self.assertRedirects(response, reverse("accounts:confirm_phone_change"), fetch_redirect_response=False)

        with patch("accounts.views._send_phone_change_notice"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": original["code"]})
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")

        with patch("accounts.views._send_phone_change_notice"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": replacement["code"]})
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900102")

    def test_code_delivery_failure_leaves_no_usable_challenge(self):
        with patch("accounts.views._send_phone_change_code", side_effect=RuntimeError("mail unavailable")):
            response = self.client.post(
                reverse("accounts:request_phone_change"),
                {
                    "current_phone_number": self.user.phone_number,
                    "new_phone_number": "+447700900102",
                    "confirm_phone_number": "+447700900102",
                    "current_password": self.password,
                },
            )
        self.assertRedirects(response, reverse("accounts:request_phone_change"), fetch_redirect_response=False)
        self.assertIsNone(PhoneChangeRequest.active_for(self.user))
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")

    def test_phone_change_notice_delivery_failure_does_not_rollback_the_change(self):
        _, captured = self._request_change()
        with patch("accounts.views._send_phone_change_notice", side_effect=RuntimeError("mail unavailable")) as notice:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": captured["code"]})

        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notice.assert_called_once_with(self.user, "+447700900101", "+447700900102")
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900102")

    @override_settings(PHONE_CHANGE_CODE_MAX_ATTEMPTS=2)
    def test_failed_code_attempt_cap_invalidates_the_challenge(self):
        _, captured = self._request_change()
        self.client.post(reverse("accounts:confirm_phone_change"), {"code": "000000"})
        self.client.post(reverse("accounts:confirm_phone_change"), {"code": "000000"})

        pending = PhoneChangeRequest.objects.get(user=self.user)
        self.assertEqual(pending.failed_attempts, 2)
        self.assertIsNotNone(pending.consumed_at)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_number, "+447700900101")

        response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:request_phone_change"), fetch_redirect_response=False)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    EMAIL_CHANGE_CODE_TTL_MINUTES=15,
    EMAIL_CHANGE_CODE_MAX_ATTEMPTS=3,
)
class EmailChangeSecurityTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.user = User.objects.create_user(
            email="admin.legacy@example.test",
            password=self.password,
            first_name="Email",
            last_name="Owner",
            phone_number="+447700900201",
            country=Country.UNITED_KINGDOM,
            role=UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
            is_email_verified=True,
        )
        self.client.force_login(self.user)

    def _request_change(self, new_email="new.admin@gmail.com"):
        captured = {}

        def capture_code(recipient, code):
            captured["recipient"] = recipient
            captured["code"] = code

        with patch("accounts.views._send_email_change_code", side_effect=capture_code):
            response = self.client.post(
                reverse("accounts:request_email_change"),
                {
                    "current_email": self.user.email,
                    "new_email": new_email,
                    "confirm_new_email": new_email,
                    "current_password": self.password,
                },
            )
        return response, captured

    def test_request_requires_current_email_password_and_allowed_domain(self):
        response = self.client.post(
            reverse("accounts:request_email_change"),
            {
                "current_email": "wrong@example.test",
                "new_email": "new.admin@gmail.com",
                "confirm_new_email": "new.admin@gmail.com",
                "current_password": self.password,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "currently saved")

        response = self.client.post(
            reverse("accounts:request_email_change"),
            {
                "current_email": self.user.email,
                "new_email": "new@personal.net",
                "confirm_new_email": "new@personal.net",
                "current_password": self.password,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "approved consumer email")

        response = self.client.post(
            reverse("accounts:request_email_change"),
            {
                "current_email": self.user.email,
                "new_email": "new.admin@gmail.com",
                "confirm_new_email": "new.admin@gmail.com",
                "current_password": "Wrong!Pass123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "current password is incorrect")
        self.assertFalse(EmailChangeRequest.objects.filter(user=self.user).exists())

    def test_request_sends_code_to_proposed_address_and_keeps_old_email(self):
        response, captured = self._request_change()

        self.assertRedirects(response, reverse("accounts:confirm_email_change"), fetch_redirect_response=False)
        self.assertEqual(captured["recipient"], "new.admin@gmail.com")
        self.assertRegex(captured["code"], r"^\d{6}$")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin.legacy@example.test")
        pending = EmailChangeRequest.active_for(self.user)
        self.assertIsNotNone(pending)
        self.assertEqual(pending.new_email, "new.admin@gmail.com")
        self.assertNotEqual(pending.code_hash, captured["code"])

    def test_confirmation_notifies_old_and_new_keeps_session_and_prevents_replay(self):
        _, captured = self._request_change()
        with patch("accounts.views._send_email_change_notices") as notices:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": captured["code"]})

        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notices.assert_called_once_with("admin.legacy@example.test", "new.admin@gmail.com")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new.admin@gmail.com")
        self.assertTrue(self.user.is_email_verified)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.assertEqual(EmailChangeRequest.objects.get(user=self.user).consumed_at is None, False)

        response = self.client.post(reverse("accounts:confirm_email_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:request_email_change"), fetch_redirect_response=False)

    def test_email_change_notice_is_deferred_until_after_commit(self):
        _, captured = self._request_change()
        with patch("accounts.views._send_email_change_notices") as notices:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": captured["code"]})

            self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
            self.assertEqual(len(callbacks), 1)
            notices.assert_not_called()
            self.user.refresh_from_db()
            self.assertEqual(self.user.email, "new.admin@gmail.com")

            callbacks[0]()

        notices.assert_called_once_with("admin.legacy@example.test", "new.admin@gmail.com")

    def test_email_change_notice_delivery_failure_does_not_rollback_the_change(self):
        _, captured = self._request_change()
        with patch("accounts.views._send_email_change_notices", side_effect=RuntimeError("mail unavailable")) as notices:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": captured["code"]})

        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notices.assert_called_once_with("admin.legacy@example.test", "new.admin@gmail.com")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new.admin@gmail.com")
        self.assertTrue(self.user.is_email_verified)

    def test_expired_and_attempt_limited_codes_do_not_change_email(self):
        _, captured = self._request_change()
        pending = EmailChangeRequest.active_for(self.user)
        pending.expires_at = timezone.now() - timedelta(seconds=1)
        pending.save(update_fields=["expires_at"])
        response = self.client.post(reverse("accounts:confirm_email_change"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:request_email_change"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin.legacy@example.test")

        _, captured = self._request_change("next.admin@gmail.com")
        for _ in range(3):
            self.client.post(reverse("accounts:confirm_email_change"), {"code": "000000"})
        pending = EmailChangeRequest.objects.get(user=self.user, new_email="next.admin@gmail.com")
        self.assertEqual(pending.failed_attempts, 3)
        self.assertIsNotNone(pending.consumed_at)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin.legacy@example.test")

    def test_resend_invalidates_the_old_code_and_delivery_failure_invalidates_challenge(self):
        _, original = self._request_change()
        replacement = {}

        def capture_code(recipient, code):
            replacement["recipient"] = recipient
            replacement["code"] = code

        with patch("accounts.views._send_email_change_code", side_effect=capture_code):
            response = self.client.post(reverse("accounts:resend_email_change_code"))
        self.assertRedirects(response, reverse("accounts:confirm_email_change"), fetch_redirect_response=False)
        self.assertEqual(replacement["recipient"], "new.admin@gmail.com")

        response = self.client.post(reverse("accounts:confirm_email_change"), {"code": original["code"]})
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "admin.legacy@example.test")

        with patch("accounts.views._send_email_change_notices"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": replacement["code"]})
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)

        self.user.refresh_from_db()
        self.client.force_login(self.user)
        with patch("accounts.views._send_email_change_code", side_effect=RuntimeError("mail unavailable")):
            response = self.client.post(
                reverse("accounts:request_email_change"),
                {
                    "current_email": self.user.email,
                    "new_email": "final.admin@gmail.com",
                    "confirm_new_email": "final.admin@gmail.com",
                    "current_password": self.password,
                },
            )
        self.assertRedirects(response, reverse("accounts:request_email_change"), fetch_redirect_response=False)
        self.assertIsNone(EmailChangeRequest.active_for(self.user))

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_change_notice_is_delivered_to_both_email_addresses(self):
        from accounts.views import _send_email_change_notices

        _send_email_change_notices("old.admin@gmail.com", "new.admin@gmail.com")

        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, ["old.admin@gmail.com"])
        self.assertEqual(mail.outbox[1].to, ["new.admin@gmail.com"])
        for notice in mail.outbox:
            self.assertIn("Previous email: old.admin@gmail.com", notice.body)
            self.assertIn("New email: new.admin@gmail.com", notice.body)


class AllowedEmailDomainTests(TestCase):
    def test_allowed_consumer_business_and_educational_email_patterns(self):
        allowed = (
            "person@gmail.com",
            "person@yahoo.com",
            "person@outlook.com",
            "person@hotmail.com",
            "person@live.com",
            "person@icloud.com",
            "person@me.com",
            "person@company.com",
            "person@university.edu",
            "person@student.edu.ke",
            "person@university.ac.ke",
            "person@college.org.uk",
        )
        for email in allowed:
            with self.subTest(email=email):
                validate_allowed_account_email(email)

    def test_generic_personal_domains_are_rejected(self):
        for email in ("person@example.net", "person@example.org", "person@gmail.con", "person@business.co"):
            with self.subTest(email=email):
                with self.assertRaisesMessage(Exception, "approved consumer email"):
                    validate_allowed_account_email(email)

    def test_registration_and_admin_account_forms_apply_the_policy(self):
        registration = ClientRegistrationForm(
            data={
                "first_name": "Amina",
                "last_name": "Njoroge",
                "email": "amina@example.net",
                "phone_number": "+254712345678",
                "country": "KE",
                "password1": "Worldwide!Pass2026",
                "password2": "Worldwide!Pass2026",
            }
        )
        self.assertFalse(registration.is_valid())
        self.assertIn("email", registration.errors)

        writer = AdminWriterCreateForm(
            data={
                "first_name": "New",
                "last_name": "Writer",
                "email": "new.writer@personal.net",
                "phone_number": "+447700900099",
                "country": "GB",
                "password1": "NewWriter!Pass123",
                "password2": "NewWriter!Pass123",
                "status": "active",
            }
        )
        self.assertFalse(writer.is_valid())
        self.assertIn("email", writer.errors)

        admin_add = AdminUserCreateForm(
            data={
                "email": "new.admin@personal.net",
                "first_name": "New",
                "last_name": "Admin",
                "phone_number": "+447700900099",
                "country": "GB",
                "role": UserRole.ADMIN,
                "password1": "NewAdmin!Pass123",
                "password2": "NewAdmin!Pass123",
            }
        )
        self.assertFalse(admin_add.is_valid())
        self.assertIn("email", admin_add.errors)

    def test_admin_profile_can_keep_a_legacy_unapproved_email_but_cannot_replace_it_with_one(self):
        user = User.objects.create_user(
            email="legacy.person@example.net",
            password="Strong!Pass123",
            first_name="Legacy",
            last_name="Person",
            phone_number="+447700900099",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        common_data = {
            "first_name": "Updated",
            "last_name": "Person",
            "phone_number": "+447700900099",
            "country": Country.UNITED_KINGDOM,
            "status": "active",
            "is_email_verified": "on",
            "notification_email": "on",
            "notification_messages": "on",
        }

        unchanged = AdminUserProfileForm(
            data={**common_data, "email": "LEGACY.PERSON@EXAMPLE.NET"},
            instance=user.profile,
            user=user,
        )
        self.assertTrue(unchanged.is_valid(), unchanged.errors)

        changed = AdminUserProfileForm(
            data={**common_data, "email": "replacement@example.net"},
            instance=user.profile,
            user=user,
        )
        self.assertFalse(changed.is_valid())
        self.assertIn("email", changed.errors)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    EMAIL_CHANGE_CODE_TTL_MINUTES=15,
    PHONE_CHANGE_CODE_TTL_MINUTES=15,
)
class ClientProfileSecurityTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        cache.clear()
        self.client_user = User.objects.create_user(
            email="client.security@gmail.com",
            password=self.password,
            first_name="Client",
            last_name="Security",
            phone_number="+254712345678",
            country="KE",
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.client.force_login(self.client_user)

    def test_profile_settings_expose_client_id_and_security_contact_controls(self):
        response = self.client.get(reverse("accounts:profile"))

        self.assertContains(response, "Client ID")
        self.assertContains(response, self.client_user.account_code)
        self.assertContains(response, "Contact verification")
        self.assertContains(response, "Change email")
        self.assertContains(response, "Change phone number")
        self.assertContains(response, "Change password")

    def test_client_registration_page_has_no_role_selector(self):
        self.client.logout()

        response = self.client.get(reverse("accounts:register_client"))

        self.assertContains(response, "Create your learner account")
        self.assertNotContains(response, 'name="role"')

    def test_client_email_and_phone_changes_are_staged_and_verified(self):
        email_code = {}

        def capture_email_code(recipient, code):
            email_code["recipient"] = recipient
            email_code["code"] = code

        with patch("accounts.views._send_email_change_code", side_effect=capture_email_code):
            response = self.client.post(
                reverse("accounts:request_email_change"),
                {
                    "current_email": self.client_user.email,
                    "new_email": "client.updated@outlook.com",
                    "confirm_new_email": "client.updated@outlook.com",
                    "current_password": self.password,
                },
            )

        self.assertRedirects(response, reverse("accounts:confirm_email_change"), fetch_redirect_response=False)
        self.assertEqual(email_code["recipient"], "client.updated@outlook.com")
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.email, "client.security@gmail.com")

        with patch("accounts.views._send_email_change_notices") as notices:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": email_code["code"]})

        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notices.assert_called_once_with("client.security@gmail.com", "client.updated@outlook.com")
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.email, "client.updated@outlook.com")

        phone_code = {}

        def capture_phone_code(user, code):
            phone_code["recipient"] = user.email
            phone_code["code"] = code

        with patch("accounts.views._send_phone_change_code", side_effect=capture_phone_code):
            response = self.client.post(
                reverse("accounts:request_phone_change"),
                {
                    "current_phone_number": self.client_user.phone_number,
                    "new_phone_number": "+254712345679",
                    "confirm_phone_number": "+254712345679",
                    "current_password": self.password,
                },
            )

        self.assertRedirects(response, reverse("accounts:confirm_phone_change"), fetch_redirect_response=False)
        self.assertEqual(phone_code["recipient"], "client.updated@outlook.com")
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.phone_number, "+254712345678")

        with patch("accounts.views._send_phone_change_notice") as notice:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": phone_code["code"]})

        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        notice.assert_called_once_with(self.client_user, "+254712345678", "+254712345679")
        self.client_user.refresh_from_db()
        self.assertEqual(self.client_user.phone_number, "+254712345679")

    def test_client_registration_route_remains_client_when_role_is_posted(self):
        self.client.logout()
        response = self.client.post(
            reverse("accounts:register_client"),
            {
                "first_name": "Amina",
                "last_name": "Njoroge",
                "email": "amina.registration@gmail.com",
                "phone_number": "+254712345677",
                "country": "KE",
                "password1": "Worldwide!Pass2026",
                "password2": "Worldwide!Pass2026",
                "role": UserRole.WRITER,
            },
        )

        self.assertRedirects(response, reverse("accounts:verification_pending"), fetch_redirect_response=False)
        self.assertEqual(User.objects.get(email="amina.registration@gmail.com").role, UserRole.CLIENT)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    WRITER_TWO_FACTOR_CODE_TTL_MINUTES=10,
    WRITER_TWO_FACTOR_CODE_MAX_ATTEMPTS=3,
)
class WriterTwoFactorAuthenticationTests(TestCase):
    password = "Strong!Pass123"

    def setUp(self):
        cache.clear()
        self.writer = User.objects.create_user(
            email="twofactor.writer@example.test",
            password=self.password,
            first_name="Two",
            last_name="Factor",
            phone_number="+447700900301",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
            is_writer_approved=True,
        )

    def _begin_sign_in(self):
        captured = {}

        def capture_code(user, code):
            captured["user"] = user
            captured["code"] = code

        with patch("accounts.views._send_writer_two_factor_code", side_effect=capture_code):
            response = self.client.post(
                reverse("accounts:login"),
                {"email": self.writer.email, "password": self.password},
            )
        return response, captured

    def test_enabled_writer_is_not_logged_in_until_code_is_confirmed(self):
        self.writer.profile.two_factor_enabled = True
        self.writer.profile.save(update_fields=["two_factor_enabled"])

        response, captured = self._begin_sign_in()

        self.assertRedirects(response, reverse("accounts:writer_two_factor_verify"), fetch_redirect_response=False)
        self.assertEqual(captured["user"], self.writer)
        self.assertRegex(captured["code"], r"^\d{6}$")
        self.assertNotIn("_auth_user_id", self.client.session)

        response = self.client.post(reverse("accounts:writer_two_factor_verify"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.writer.pk)

    def test_disabled_writer_uses_normal_password_sign_in(self):
        response, captured = self._begin_sign_in()

        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(captured, {})
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.writer.pk)

    def test_invalid_codes_are_limited_and_a_confirmed_code_cannot_be_replayed(self):
        self.writer.profile.two_factor_enabled = True
        self.writer.profile.save(update_fields=["two_factor_enabled"])
        _, captured = self._begin_sign_in()

        for _ in range(3):
            response = self.client.post(reverse("accounts:writer_two_factor_verify"), {"code": "000000"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

        # The capped challenge was invalidated; a fresh sign-in is required.
        response = self.client.post(reverse("accounts:writer_two_factor_verify"), {"code": captured["code"]})
        self.assertRedirects(response, reverse("accounts:login"), fetch_redirect_response=False)

        _, replacement = self._begin_sign_in()
        response = self.client.post(reverse("accounts:writer_two_factor_verify"), {"code": replacement["code"]})
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.client.logout()

        # The successful challenge is single use and cannot create a session a second time.
        response = self.client.post(reverse("accounts:writer_two_factor_verify"), {"code": replacement["code"]})
        self.assertRedirects(response, reverse("accounts:login"), fetch_redirect_response=False)

    def test_security_setting_requires_current_password(self):
        self.client.force_login(self.writer)
        response = self.client.post(
            reverse("accounts:writer_security"),
            {"enabled": "on", "current_password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.writer.profile.refresh_from_db()
        self.assertFalse(self.writer.profile.two_factor_enabled)

        response = self.client.post(
            reverse("accounts:writer_security"),
            {"enabled": "on", "current_password": self.password},
        )
        self.assertRedirects(response, reverse("accounts:writer_security"), fetch_redirect_response=False)
        self.writer.profile.refresh_from_db()
        self.assertTrue(self.writer.profile.two_factor_enabled)

    def test_writer_contact_changes_use_the_global_authenticated_code_flow(self):
        """Writers use the same staged contact-security controls as administrators."""

        self.client.force_login(self.writer)
        email_code = {}

        def capture_email_code(recipient, code):
            email_code["recipient"] = recipient
            email_code["code"] = code

        with patch("accounts.views._send_email_change_code", side_effect=capture_email_code):
            response = self.client.post(
                reverse("accounts:request_email_change"),
                {
                    "current_email": self.writer.email,
                    "new_email": "writer.changed@gmail.com",
                    "confirm_new_email": "writer.changed@gmail.com",
                    "current_password": self.password,
                },
            )
        self.assertRedirects(response, reverse("accounts:confirm_email_change"), fetch_redirect_response=False)
        self.assertEqual(email_code["recipient"], "writer.changed@gmail.com")
        self.writer.refresh_from_db()
        self.assertEqual(self.writer.email, "twofactor.writer@example.test")

        with patch("accounts.views._send_email_change_notices"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_email_change"), {"code": email_code["code"]})
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        self.writer.refresh_from_db()
        self.assertEqual(self.writer.email, "writer.changed@gmail.com")

        phone_code = {}

        def capture_phone_code(user, code):
            phone_code["recipient"] = user.email
            phone_code["code"] = code

        with patch("accounts.views._send_phone_change_code", side_effect=capture_phone_code):
            response = self.client.post(
                reverse("accounts:request_phone_change"),
                {
                    "current_phone_number": self.writer.phone_number,
                    "new_phone_number": "+447700900399",
                    "confirm_phone_number": "+447700900399",
                    "current_password": self.password,
                },
            )
        self.assertRedirects(response, reverse("accounts:confirm_phone_change"), fetch_redirect_response=False)
        self.assertEqual(phone_code["recipient"], "writer.changed@gmail.com")
        with patch("accounts.views._send_phone_change_notice"):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(reverse("accounts:confirm_phone_change"), {"code": phone_code["code"]})
        self.assertRedirects(response, reverse("accounts:profile"), fetch_redirect_response=False)
        self.writer.refresh_from_db()
        self.assertEqual(self.writer.phone_number, "+447700900399")


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientDashboardPaymentMetricTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(
            email="dashboard.client@example.test",
            password="Strong!Pass123",
            first_name="Dashboard",
            last_name="Client",
            phone_number="+447700900450",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=level, code="3CO01", name="Business context")
        self.level = level

    def _create_order(self, *, status):
        return Order.objects.create(
            client=self.client_user,
            course_level=self.level,
            unit=self.unit,
            assignment_title=f"{status.title()} assessment",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            status=status,
            payment_status=Order.PaymentStatus.PENDING,
        )

    def test_cancelled_unpaid_orders_do_not_count_as_amount_due(self):
        payable_order = self._create_order(status=Order.Status.PAYMENT_PENDING)
        self._create_order(status=Order.Status.CANCELLED)
        self._create_order(status=Order.Status.AVAILABLE)
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("dashboard:client"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["client_metrics"]["pending_payment"], payable_order.total_price)


@override_settings(SECURE_SSL_REDIRECT=False)
class WriterWorkspaceNavigationTests(TestCase):
    """Writers see one menu on every page, with the current page marked."""

    def setUp(self):
        self.writer = User.objects.create_user(
            email="nav-writer@example.test",
            password="Strong!Pass123",
            first_name="Nav",
            last_name="Writer",
            phone_number="+447700880001",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
            is_writer_approved=True,
        )
        self.client_user = User.objects.create_user(
            email="nav-client@example.test",
            password="Strong!Pass123",
            first_name="Nav",
            last_name="Client",
            phone_number="+447700880002",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            assignment_title="Queue item due soon",
            assignment_description="A detailed assignment brief.",
            word_count=500,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(hours=6),
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
        )
        self.order.assign_to(self.writer)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.REVISION)
        self.client.force_login(self.writer)

    def test_same_writer_menu_on_dashboard_and_order_list(self):
        dashboard = self.client.get(reverse("dashboard:writer"))
        orders = self.client.get(reverse("orders:list"), {"status": "revision"})
        for response in (dashboard, orders):
            self.assertContains(response, 'data-nav-group="work"')
            self.assertContains(response, 'data-nav-label="Available orders"')
            self.assertContains(response, 'data-nav-label="Funds and payouts"')
            self.assertContains(response, 'class="writer-tabbar"')
        self.assertEqual(dashboard.context["nav_active"], "overview")
        self.assertEqual(orders.context["nav_active"], "revisions")
        self.assertContains(orders, 'aria-label="Revisions, 1 need action"')

    def test_order_detail_marks_orders_and_offers_submit_at_the_top(self):
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.IN_PROGRESS)
        response = self.client.get(reverse("orders:detail", args=[self.order.order_number]))
        self.assertEqual(response.context["nav_active"], "orders")
        self.assertContains(response, f"Order {self.order.order_number}")
        self.assertNotContains(response, f"Order #{self.order.order_number}")

    def test_work_queue_lists_unfinished_work_and_flags_due_soon(self):
        response = self.client.get(reverse("dashboard:writer"))
        queue = response.context["active_orders"]
        self.assertEqual([order.pk for order in queue], [self.order.pk])
        self.assertTrue(queue[0].is_due_soon)
        self.assertContains(response, "data-deadline-countdown")
        self.assertContains(response, "Start revision")

    def test_client_does_not_get_writer_menu(self):
        self.client.force_login(self.client_user)
        response = self.client.get(reverse("dashboard:client"))
        self.assertNotIn("writer_nav", response.context)
        self.assertNotContains(response, 'class="writer-tabbar"')


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientWorkspaceNavigationTests(TestCase):
    """Learners see one menu on every page, a to-do list and an order tracker."""

    def setUp(self):
        self.client_user = User.objects.create_user(
            email="nav-learner@example.test",
            password="Strong!Pass123",
            first_name="Nav",
            last_name="Learner",
            phone_number="+447700880003",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        common = {
            "client": self.client_user,
            "course_level": level,
            "assignment_description": "A detailed assignment brief.",
            "word_count": 500,
            "referencing_style": "Harvard",
            "deadline": timezone.now() + timedelta(days=3),
        }
        self.unpaid = Order.objects.create(
            assignment_title="Unpaid brief",
            payment_status=Order.PaymentStatus.PENDING,
            status=Order.Status.PAYMENT_PENDING,
            **common,
        )
        self.finding = Order.objects.create(
            assignment_title="Paid brief",
            payment_status=Order.PaymentStatus.PAID,
            status=Order.Status.AVAILABLE,
            **common,
        )
        self.client.force_login(self.client_user)

    def test_same_menu_and_highlight_on_every_client_page(self):
        pages = {
            reverse("dashboard:client"): "overview",
            reverse("orders:list"): "orders",
            reverse("orders:list") + "?payment=pending": "awaiting_payment",
            reverse("orders:detail", args=[self.unpaid.order_number]): "orders",
            reverse("payments:list"): "payments",
            reverse("communications:list"): "messages",
        }
        for url, key in pages.items():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["nav_active"], key)
                self.assertContains(response, 'data-nav-label="Awaiting payment"')
                self.assertContains(response, 'aria-label="Awaiting payment, 1 to pay"')
                self.assertContains(response, 'class="writer-tabbar client-tabbar"')

    def test_dashboard_lists_payment_to_do_and_tracks_orders(self):
        response = self.client.get(reverse("dashboard:client"))
        checkout_url = reverse("payments:checkout", args=[self.unpaid.order_number])
        self.assertContains(response, f"Pay for order {self.unpaid.order_number}")
        self.assertContains(response, checkout_url)
        tracked = [order.pk for order in response.context["tracked_orders"]]
        self.assertEqual(sorted(tracked), sorted([self.unpaid.pk, self.finding.pk]))
        # A paid order waiting for a writer is described in the learner's words.
        self.assertContains(response, "Finding a writer")
        self.assertContains(response, 'aria-current="step"')

    def test_order_list_offers_payment_in_the_row(self):
        response = self.client.get(reverse("orders:list"))
        self.assertContains(response, reverse("payments:checkout", args=[self.unpaid.order_number]))
        self.assertContains(response, "Awaiting payment")

    def test_writer_does_not_get_client_menu(self):
        writer = User.objects.create_user(
            email="nav-writer-2@example.test",
            password="Strong!Pass123",
            phone_number="+447700880004",
            country=Country.UNITED_KINGDOM,
            role=UserRole.WRITER,
            is_email_verified=True,
        )
        self.client.force_login(writer)
        response = self.client.get(reverse("dashboard:writer"))
        self.assertNotIn("client_nav", response.context)
        self.assertNotContains(response, "client-tabbar")
