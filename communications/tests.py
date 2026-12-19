from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from orders.models import Order

from .models import (
    AppNotification,
    Complaint,
    ContactRequest,
    Conversation,
    Message,
    MessageReadReceipt,
    OrderPlacementEmailDelivery,
    QuoteRequest,
)
from .services import notify_order_placed


@override_settings(SECURE_SSL_REDIRECT=False)
class AdministrationCommunicationTests(TestCase):
    def setUp(self):
        self.admin = self.create_user("admin-comms@example.test", UserRole.ADMIN, is_staff=True, is_superuser=True)
        self.client_user = self.create_user("client-comms@example.test", UserRole.CLIENT)
        self.quote = QuoteRequest.objects.create(
            first_name="Amina",
            last_name="Njoroge",
            email="amina@example.test",
            phone_number="+254712345678",
            country="KE",
            word_count=1200,
            course_interest="CIPD",
            message="Please provide a quote.",
        )
        self.contact = ContactRequest.objects.create(
            name="Sam Client",
            email="sam@example.test",
            subject="Account support",
            message="I need assistance with my client account.",
        )

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Support",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 700000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def test_admin_can_manage_quote_and_contact_enquiries(self):
        self.client.force_login(self.admin)

        quote_response = self.client.post(
            reverse("communications:quote_request_manage", args=[self.quote.pk]),
            {"status": QuoteRequest.Status.CONTACTED, "admin_response": "Your tailored quote is ready."},
        )
        contact_response = self.client.post(
            reverse("communications:contact_request_manage", args=[self.contact.pk]),
            {"status": ContactRequest.Status.IN_PROGRESS, "admin_response": "We are reviewing your account."},
        )

        self.assertEqual(quote_response.status_code, 302)
        self.assertEqual(contact_response.status_code, 302)
        self.quote.refresh_from_db()
        self.contact.refresh_from_db()
        self.assertEqual(self.quote.status, QuoteRequest.Status.CONTACTED)
        self.assertEqual(self.contact.status, ContactRequest.Status.IN_PROGRESS)
        self.assertIsNotNone(self.quote.responded_at)
        self.assertIsNotNone(self.contact.responded_at)

    def test_admin_can_open_a_conversation_with_a_client(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("communications:start"),
            {"recipient": self.client_user.pk, "subject": "Client account support"},
        )

        self.assertEqual(response.status_code, 302)
        conversation = Conversation.objects.get(subject="Client account support")
        self.assertTrue(conversation.participants.filter(pk=self.admin.pk).exists())
        self.assertTrue(conversation.participants.filter(pk=self.client_user.pk).exists())

    def test_admin_recipient_choices_show_names_and_account_ids_not_emails(self):
        writer = self.create_user("writer-choice@example.test", UserRole.WRITER)
        self.client.force_login(self.admin)

        response = self.client.get(reverse("communications:start"))

        self.assertContains(response, f"{writer.full_name} (Writer ID: {writer.account_code})")
        self.assertContains(response, f"{self.client_user.full_name} (Client ID: {self.client_user.account_code})")
        self.assertNotContains(response, writer.email)
        self.assertNotContains(response, self.client_user.email)

    def test_client_cannot_open_admin_enquiry_queues(self):
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("communications:quote_request_list"))

        self.assertEqual(response.status_code, 403)

    def test_client_can_start_a_conversation_with_an_administrator(self):
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("communications:start"),
            {"recipient": self.admin.pk, "subject": "Order support"},
        )

        self.assertEqual(response.status_code, 302)
        conversation = Conversation.objects.get(subject="Order support")
        self.assertTrue(conversation.participants.filter(pk=self.client_user.pk).exists())
        self.assertTrue(conversation.participants.filter(pk=self.admin.pk).exists())

    def test_client_and_writer_contact_choices_label_admin_as_support(self):
        writer = self.create_user("writer-contact@example.test", UserRole.WRITER)

        for account in (self.client_user, writer):
            with self.subTest(role=account.role):
                self.client.force_login(account)
                response = self.client.get(reverse("communications:start"))
                self.assertContains(response, "Support (Admin)")
                self.assertNotContains(response, self.admin.email)


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientComplaintTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        from catalog.models import CourseLevel, CourseUnit
        from orders.models import Order

        self.admin = self.create_user("complaint-admin@example.test", UserRole.ADMIN, "+447700902001", is_staff=True, is_superuser=True)
        self.client_user = self.create_user("complaint-client@example.test", UserRole.CLIENT, "+447700902002")
        self.other_client = self.create_user("complaint-other@example.test", UserRole.CLIENT, "+447700902003")
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Organisational performance")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Client complaint order",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )
        self.other_order = Order.objects.create(
            client=self.other_client,
            course_level=level,
            unit=unit,
            assignment_title="Other client order",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )

    def create_user(self, email, role, phone_number, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Complaint",
            last_name=role.title(),
            phone_number=phone_number,
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def test_client_complaint_is_scoped_to_owned_order_and_visible_in_history(self):
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("communications:complaint_create_for_order", args=[self.order.order_number]),
            {"subject": "Delivery concern", "details": "Please review the planned delivery date."},
        )

        self.assertRedirects(response, reverse("communications:complaint_list"), fetch_redirect_response=False)
        complaint = Complaint.objects.get()
        self.assertEqual(complaint.client, self.client_user)
        self.assertEqual(complaint.order, self.order)
        self.assertTrue(complaint.complaint_number.startswith("CMP-"))
        history = self.client.get(reverse("communications:complaint_list"))
        self.assertEqual(list(history.context["complaints"]), [complaint])

    def test_client_cannot_attach_a_complaint_to_another_clients_order(self):
        self.client.force_login(self.client_user)

        form_rejection = self.client.post(
            reverse("communications:complaint_create"),
            {
                "order": self.other_order.pk,
                "subject": "Improper reference",
                "details": "This must not be linked to another client order.",
            },
        )
        fixed_route_rejection = self.client.get(
            reverse("communications:complaint_create_for_order", args=[self.other_order.order_number])
        )

        self.assertEqual(form_rejection.status_code, 200)
        self.assertEqual(fixed_route_rejection.status_code, 404)
        self.assertFalse(Complaint.objects.exists())

    def test_admin_can_record_a_response_and_client_history_remains_isolated(self):
        complaint = Complaint.objects.create(
            client=self.client_user,
            order=self.order,
            subject="Payment concern",
            details="Please explain the outstanding amount.",
        )
        other_complaint = Complaint.objects.create(
            client=self.other_client,
            order=self.other_order,
            subject="Other concern",
            details="This belongs to another client.",
        )
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("communications:complaint_manage", args=[complaint.pk]),
            {"status": Complaint.Status.RESOLVED, "admin_response": "The payment record has been reviewed."},
        )

        self.assertRedirects(response, reverse("communications:complaint_manage", args=[complaint.pk]), fetch_redirect_response=False)
        complaint.refresh_from_db()
        self.assertEqual(complaint.status, Complaint.Status.RESOLVED)
        self.assertEqual(complaint.responded_by, self.admin)
        self.assertIsNotNone(complaint.responded_at)

        self.client.force_login(self.client_user)
        history = self.client.get(reverse("communications:complaint_list"))
        self.assertEqual(list(history.context["complaints"]), [complaint])
        self.assertNotIn(other_complaint, history.context["complaints"])


@override_settings(SECURE_SSL_REDIRECT=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MessageNotificationTests(TestCase):
    def setUp(self):
        mail.outbox.clear()
        self.admin = self.create_user("admin-notify@example.test", UserRole.ADMIN, is_staff=True, is_superuser=True)
        self.writer = self.create_user(
            "writer-notify@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        self.conversation = Conversation.objects.create(created_by=self.admin, subject="Writer assignment")
        self.conversation.participants.add(self.admin, self.writer)

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Message",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 800000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def send_message(self, body="Private assignment detail: confidential source material"):
        self.client.force_login(self.admin)
        return self.client.post(
            reverse("communications:detail", args=[self.conversation.pk]),
            {"body": body},
        )

    def test_writer_with_message_email_preferences_receives_private_notice(self):
        response = self.send_message()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        notification = mail.outbox[0]
        self.assertEqual(notification.to, [self.writer.email])
        self.assertIn("New CIPD Help Forum message available", notification.subject)
        self.assertIn(reverse("dashboard"), notification.body)
        self.assertNotIn("Private assignment detail", notification.body)
        self.assertNotIn("confidential source material", notification.body)

    def test_writer_with_either_notification_preference_disabled_receives_no_notice(self):
        for field_name in ("notification_email", "notification_messages"):
            with self.subTest(field_name=field_name):
                setattr(self.writer.profile, field_name, False)
                self.writer.profile.save(update_fields=[field_name])

                response = self.send_message(body=f"Message with {field_name} disabled")

                self.assertEqual(response.status_code, 302)
                self.assertEqual(len(mail.outbox), 0)
                setattr(self.writer.profile, field_name, True)
                self.writer.profile.save(update_fields=[field_name])

    @patch("communications.services.send_mail", side_effect=RuntimeError("mail backend unavailable"))
    def test_message_is_saved_when_notification_delivery_fails(self, mocked_send_mail):
        with self.assertLogs("communications.services", level="WARNING"):
            response = self.send_message()

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Message.objects.filter(conversation=self.conversation).exists())
        mocked_send_mail.assert_called_once()


@override_settings(
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    ADMIN_EMAIL="",
)
class OrderPlacementNotificationTests(TestCase):
    def setUp(self):
        mail.outbox.clear()
        self.admin = self.create_user(
            "order-admin@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.client_user = self.create_user("order-client@example.test", UserRole.CLIENT)
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(course_level=level, code="5CO01", name="Evidence-based practice")
        self.order = Order.objects.create(
            client=self.client_user,
            course_level=level,
            unit=unit,
            assignment_title="Order notification assessment",
            assignment_description="A detailed assessment brief for order notification testing.",
            word_count=550,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
        )

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Order",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 810000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def test_order_placement_creates_client_and_admin_notices_and_emails(self):
        order_url = f"https://example.test{reverse('orders:detail', args=[self.order.order_number])}"

        result = notify_order_placed(self.order, order_url=order_url)

        self.assertEqual(result["client_notification_created"], 1)
        self.assertEqual(result["admin_notifications_created"], 1)
        self.assertEqual(AppNotification.objects.filter(order=self.order, read_at__isnull=True).count(), 2)
        self.assertEqual(len(mail.outbox), 2)
        client_email = next(item for item in mail.outbox if item.to == [self.client_user.email])
        admin_email = next(item for item in mail.outbox if item.to == [self.admin.email])
        self.assertIn(self.order.order_number, client_email.subject)
        self.assertIn("Payment status: Pending", client_email.body)
        self.assertIn("Order notification assessment", admin_email.body)
        self.assertIn("Word count: 550", admin_email.body)
        self.assertIn(order_url, admin_email.body)

        repeated = notify_order_placed(self.order, order_url=order_url)
        self.assertEqual(repeated["notifications_created"], 0)
        self.assertEqual(AppNotification.objects.filter(order=self.order).count(), 2)
        self.assertEqual(OrderPlacementEmailDelivery.objects.filter(order=self.order, sent_at__isnull=False).count(), 2)
        self.assertEqual(len(mail.outbox), 2)

    @patch("communications.services.send_mail", return_value=0)
    def test_unsent_order_emails_are_retried_without_duplicate_dashboard_notices(self, mocked_send_mail):
        order_url = f"https://example.test{reverse('orders:detail', args=[self.order.order_number])}"

        first_attempt = notify_order_placed(self.order, order_url=order_url)

        self.assertEqual(first_attempt["emails_sent"], 0)
        self.assertEqual(AppNotification.objects.filter(order=self.order).count(), 2)
        self.assertEqual(OrderPlacementEmailDelivery.objects.filter(order=self.order, sent_at__isnull=True).count(), 2)
        self.assertEqual(mocked_send_mail.call_count, 2)

        with patch("communications.services.send_mail", return_value=1) as retry_send_mail:
            second_attempt = notify_order_placed(self.order, order_url=order_url)

        self.assertEqual(second_attempt["notifications_created"], 0)
        self.assertEqual(second_attempt["emails_sent"], 2)
        self.assertEqual(AppNotification.objects.filter(order=self.order).count(), 2)
        self.assertEqual(OrderPlacementEmailDelivery.objects.filter(order=self.order, sent_at__isnull=False).count(), 2)
        self.assertEqual(retry_send_mail.call_count, 2)

    def test_notification_centre_marks_a_recipients_unread_items_as_read(self):
        notify_order_placed(
            self.order,
            order_url=f"https://example.test{reverse('orders:detail', args=[self.order.order_number])}",
        )
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("communications:notifications"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["unread_notifications_count"], 1)
        self.assertContains(response, self.order.order_number)
        response = self.client.post(reverse("communications:notifications"), {"action": "read"})
        self.assertRedirects(response, reverse("communications:notifications"), fetch_redirect_response=False)
        self.assertFalse(AppNotification.objects.filter(recipient=self.client_user, read_at__isnull=True).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class DashboardUnreadBadgeTests(TestCase):
    """Keep the message count visible wherever each role enters its workspace."""

    def setUp(self):
        self.admin = self.create_user(
            "badge-admin@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.writer = self.create_user(
            "badge-writer@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )
        self.client_user = self.create_user("badge-client@example.test", UserRole.CLIENT)

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Badge",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 850000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def create_unread_message(self, recipient, sender=None):
        sender = sender or self.admin
        conversation = Conversation.objects.create(created_by=sender, subject="Unread dashboard message")
        conversation.participants.add(sender, recipient)
        return Message.objects.create(conversation=conversation, sender=sender, body="Please review this update.")

    def assert_unread_message_badge(self, response):
        self.assertEqual(response.context["unread_messages_count"], 1)
        self.assertContains(response, 'aria-label="Messages, 1 unread"')
        self.assertContains(
            response,
            '<span class="dashboard-nav__badge" aria-hidden="true">1</span>',
            html=True,
        )

    def assert_notification_link(self, response):
        self.assertContains(response, f'href="{reverse("communications:notifications")}"')

    def test_writer_dashboard_shows_the_unread_message_badge(self):
        self.create_unread_message(self.writer)
        self.client.force_login(self.writer)

        response = self.client.get(reverse("dashboard:writer"))

        self.assert_unread_message_badge(response)
        self.assert_notification_link(response)

    def test_client_dashboard_shows_the_unread_message_badge(self):
        self.create_unread_message(self.client_user)
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("dashboard:client"))

        self.assert_unread_message_badge(response)
        self.assert_notification_link(response)

    def test_admin_dashboard_shows_message_and_notification_navigation(self):
        self.create_unread_message(self.admin, sender=self.writer)
        self.client.force_login(self.admin)

        response = self.client.get(reverse("dashboard:admin"))

        self.assert_unread_message_badge(response)
        self.assertEqual(response.context["unread_notifications_count"], 0)
        self.assertContains(response, 'aria-label="Notifications"')
        self.assert_notification_link(response)

    def test_message_list_keeps_the_badge_in_the_shared_dashboard_navigation(self):
        self.create_unread_message(self.writer)
        self.client.force_login(self.writer)

        response = self.client.get(reverse("communications:list"))

        self.assert_unread_message_badge(response)

    def test_polling_a_visible_message_does_not_mutate_its_read_state(self):
        message = self.create_unread_message(self.writer)
        self.client.force_login(self.writer)

        response = self.client.get(reverse("communications:poll", args=[message.conversation_id]), {"after": 0})

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()["messages"]], [message.pk])
        self.assertFalse(MessageReadReceipt.objects.filter(message=message, user=self.writer).exists())

        dashboard_response = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(dashboard_response.context["unread_messages_count"], 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class DashboardReadStateTests(TestCase):
    """Unread counters must track opened records and explicit bulk actions."""

    def setUp(self):
        self.admin = self.create_user(
            "read-state-admin@example.test",
            UserRole.ADMIN,
            is_staff=True,
            is_superuser=True,
        )
        self.writer = self.create_user(
            "read-state-writer@example.test",
            UserRole.WRITER,
            is_writer_approved=True,
        )

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Read",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 860000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def create_incoming_message(self, index):
        conversation = Conversation.objects.create(created_by=self.admin, subject=f"Unread message {index}")
        conversation.participants.add(self.admin, self.writer)
        return Message.objects.create(conversation=conversation, sender=self.admin, body=f"Message {index}")

    def create_notification(self, index):
        return AppNotification.objects.create(
            recipient=self.writer,
            kind=AppNotification.Kind.ORDER_PLACED,
            title=f"Notification {index}",
            body="A dashboard update is ready.",
            link=reverse("dashboard:writer"),
        )

    def test_opening_one_of_three_messages_reduces_badge_to_two(self):
        first, _, _ = [self.create_incoming_message(index) for index in range(1, 4)]
        self.client.force_login(self.writer)

        before = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(before.context["unread_messages_count"], 3)

        detail_response = self.client.get(reverse("communications:detail", args=[first.conversation_id]))
        self.assertEqual(detail_response.status_code, 200)

        still_unread = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(still_unread.context["unread_messages_count"], 3)

        response = self.client.post(reverse("communications:conversation_open", args=[first.conversation_id]))
        self.assertRedirects(
            response,
            reverse("communications:detail", args=[first.conversation_id]),
            fetch_redirect_response=False,
        )

        after = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(after.context["unread_messages_count"], 2)
        self.assertContains(after, 'aria-label="Messages, 2 unread"')

    def test_message_bulk_actions_mark_all_read_and_unread(self):
        [self.create_incoming_message(index) for index in range(1, 4)]
        self.client.force_login(self.writer)

        read_response = self.client.post(reverse("communications:messages_mark_all"), {"action": "read"})
        self.assertRedirects(read_response, reverse("communications:list"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard:writer")).context["unread_messages_count"], 0)
        self.assertEqual(MessageReadReceipt.objects.filter(user=self.writer).count(), 3)

        unread_response = self.client.post(reverse("communications:messages_mark_all"), {"action": "unread"})
        self.assertRedirects(unread_response, reverse("communications:list"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard:writer")).context["unread_messages_count"], 3)
        self.assertFalse(MessageReadReceipt.objects.filter(user=self.writer).exists())

    def test_opening_one_of_three_notifications_reduces_badge_to_two(self):
        first, _, _ = [self.create_notification(index) for index in range(1, 4)]
        self.client.force_login(self.writer)

        before = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(before.context["unread_notifications_count"], 3)

        response = self.client.post(reverse("communications:notification_open", args=[first.pk]))
        self.assertRedirects(response, reverse("dashboard:writer"), fetch_redirect_response=False)

        after = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(after.context["unread_notifications_count"], 2)
        self.assertContains(after, 'aria-label="Notifications, 2 unread"')

    def test_notification_bulk_actions_mark_all_read_and_unread(self):
        [self.create_notification(index) for index in range(1, 4)]
        self.client.force_login(self.writer)

        read_response = self.client.post(reverse("communications:notifications"), {"action": "read"})
        self.assertRedirects(read_response, reverse("communications:notifications"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard:writer")).context["unread_notifications_count"], 0)

        unread_response = self.client.post(reverse("communications:notifications"), {"action": "unread"})
        self.assertRedirects(unread_response, reverse("communications:notifications"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard:writer")).context["unread_notifications_count"], 3)

    def test_opening_quote_and_contact_enquiries_decrements_their_admin_badges(self):
        quotes = [
            QuoteRequest.objects.create(
                first_name=f"Quote{index}",
                last_name="Learner",
                email=f"quote-read-{index}@example.test",
                phone_number="+447700900000",
                country=Country.UNITED_KINGDOM,
                word_count=500,
                message="Please provide a quote.",
            )
            for index in range(1, 3)
        ]
        contacts = [
            ContactRequest.objects.create(
                name=f"Contact {index}",
                email=f"contact-read-{index}@example.test",
                subject="Support request",
                message="Please help with this enquiry.",
            )
            for index in range(1, 3)
        ]
        self.client.force_login(self.admin)

        before = self.client.get(reverse("dashboard:admin"))
        self.assertEqual(before.context["unread_quote_requests_count"], 2)
        self.assertEqual(before.context["unread_contact_requests_count"], 2)

        quote_detail_response = self.client.get(reverse("communications:quote_request_manage", args=[quotes[0].pk]))
        contact_detail_response = self.client.get(reverse("communications:contact_request_manage", args=[contacts[0].pk]))
        self.assertEqual(quote_detail_response.status_code, 200)
        self.assertEqual(contact_detail_response.status_code, 200)

        still_unread = self.client.get(reverse("dashboard:admin"))
        self.assertEqual(still_unread.context["unread_quote_requests_count"], 2)
        self.assertEqual(still_unread.context["unread_contact_requests_count"], 2)

        quote_response = self.client.post(reverse("communications:quote_request_open", args=[quotes[0].pk]))
        contact_response = self.client.post(reverse("communications:contact_request_open", args=[contacts[0].pk]))
        self.assertRedirects(
            quote_response,
            reverse("communications:quote_request_manage", args=[quotes[0].pk]),
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            contact_response,
            reverse("communications:contact_request_manage", args=[contacts[0].pk]),
            fetch_redirect_response=False,
        )

        after = self.client.get(reverse("dashboard:admin"))
        self.assertEqual(after.context["unread_quote_requests_count"], 1)
        self.assertEqual(after.context["unread_contact_requests_count"], 1)
        self.assertContains(after, 'aria-label="Quote requests, 1 unread"')
        self.assertContains(after, 'aria-label="Contact enquiries, 1 unread"')

    def test_open_routes_require_post(self):
        message = self.create_incoming_message(1)
        quote = QuoteRequest.objects.create(
            first_name="Quote",
            last_name="Learner",
            email="quote-open@example.test",
            phone_number="+447700900000",
            country=Country.UNITED_KINGDOM,
            word_count=500,
            message="Please provide a quote.",
        )
        contact = ContactRequest.objects.create(
            name="Contact Learner",
            email="contact-open@example.test",
            subject="Support request",
            message="Please help with this enquiry.",
        )

        self.client.force_login(self.writer)
        self.assertEqual(
            self.client.get(reverse("communications:conversation_open", args=[message.conversation_id])).status_code,
            405,
        )

        self.client.force_login(self.admin)
        self.assertEqual(
            self.client.get(reverse("communications:quote_request_open", args=[quote.pk])).status_code,
            405,
        )
        self.assertEqual(
            self.client.get(reverse("communications:contact_request_open", args=[contact.pk])).status_code,
            405,
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class LiveUnreadCountsTests(TestCase):
    """The dashboard bell polls this read-only endpoint for new arrivals."""

    def setUp(self):
        self.admin = self.create_user("live-admin@example.test", UserRole.ADMIN, is_staff=True, is_superuser=True)
        self.client_user = self.create_user("live-client@example.test", UserRole.CLIENT)

    def create_user(self, email, role, **kwargs):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Live",
            last_name=role.title(),
            phone_number=f"+447700{User.objects.count() + 870000:06d}",
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            **kwargs,
        )

    def test_requires_sign_in(self):
        response = self.client.get(reverse("communications:unread_counts"))
        self.assertEqual(response.status_code, 302)

    def test_returns_unread_totals_without_changing_read_state(self):
        conversation = Conversation.objects.create(created_by=self.client_user, subject="Live check")
        conversation.participants.add(self.client_user, self.admin)
        Message.objects.create(conversation=conversation, sender=self.client_user, body="Hello")
        AppNotification.objects.create(
            recipient=self.admin,
            kind=AppNotification.Kind.ORDER_PLACED,
            title="New order paid",
            body="An order is ready.",
        )
        QuoteRequest.objects.create(
            first_name="Quote",
            last_name="Learner",
            email="live-quote@example.test",
            phone_number="+447700900000",
            country=Country.UNITED_KINGDOM,
            word_count=500,
            message="Please provide a quote.",
        )
        self.client.force_login(self.admin)

        response = self.client.get(reverse("communications:unread_counts"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(
            response.json(),
            {
                "messages": 1,
                "notifications": 1,
                "quotes": 1,
                "contacts": 0,
                "total": 3,
                "complaints": 0,
                "payment_notices": 0,
                "payments": 0,
                "payouts": 0,
                "bids": 0,
                "latest_notification": "New order paid",
            },
        )
        self.assertTrue(AppNotification.objects.filter(read_at__isnull=True).exists())
        self.assertFalse(MessageReadReceipt.objects.exists())

    def test_client_sees_only_their_own_counts(self):
        QuoteRequest.objects.create(
            first_name="Quote",
            last_name="Learner",
            email="live-quote-2@example.test",
            phone_number="+447700900001",
            country=Country.UNITED_KINGDOM,
            word_count=500,
            message="Please provide a quote.",
        )
        self.client.force_login(self.client_user)

        data = self.client.get(reverse("communications:unread_counts")).json()

        self.assertEqual(data["quotes"], 0)
        self.assertEqual(data["total"], 0)

    def test_post_is_not_allowed(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("communications:unread_counts"))
        self.assertEqual(response.status_code, 405)

    def test_dashboard_exposes_live_alert_hooks(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dashboard:admin"))
        self.assertContains(response, f'data-live-url="{reverse("communications:unread_counts")}"')
        self.assertContains(response, "data-live-bell")
        self.assertContains(response, "data-live-sound-toggle")
