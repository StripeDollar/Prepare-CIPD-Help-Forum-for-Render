from __future__ import annotations

from datetime import timedelta
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.context_processors import mark_area_alerts_read
from accounts.models import UserRole
from accounts.permissions import role_required
from accounts.rate_limit import rate_limit
from audit.services import log_event

from .forms import (
    ContactRequestManagementForm,
    ComplaintForm,
    ComplaintListFilterForm,
    ComplaintManagementForm,
    ConversationStartForm,
    MessageForm,
    QuoteRequestForm,
    QuoteRequestManagementForm,
)
from .models import AppNotification, Complaint, ContactRequest, Conversation, Message, MessageReadReceipt, QuoteRequest, TypingIndicator
from .services import notify_complaint_submitted, notify_complaint_updated, notify_message_recipients

logger = logging.getLogger(__name__)


def _get_conversation(request, conversation_id):
    conversation = get_object_or_404(Conversation.objects.prefetch_related("participants"), pk=conversation_id)
    if not conversation.includes(request.user):
        raise PermissionDenied("You cannot access this conversation.")
    return conversation


def _incoming_messages_for_user(user):
    """Return only messages that can contribute to this user's unread count."""

    incoming_messages = Message.objects.exclude(sender=user)
    if not user.is_administrator:
        incoming_messages = incoming_messages.filter(conversation__participants=user)
    return incoming_messages.distinct()


def _mark_conversation_messages_read(*, conversation, user):
    """Record a recipient's deliberate read action for a conversation."""

    unread_messages = conversation.messages.exclude(sender=user).exclude(read_receipts__user=user)
    unread_ids = list(unread_messages.values_list("pk", flat=True))
    if not unread_ids:
        return 0
    MessageReadReceipt.objects.bulk_create(
        [MessageReadReceipt(message_id=message_id, user=user) for message_id in unread_ids],
        ignore_conflicts=True,
    )
    return len(unread_ids)


def _apply_bulk_read_state(request, queryset, item_label):
    """Change only read state, never the item's workflow status."""

    action = request.POST.get("action")
    if action == "read":
        changed_count = queryset.filter(read_at__isnull=True).update(read_at=timezone.now())
        if changed_count:
            messages.success(request, f"All {item_label} have been marked as read.")
    elif action == "unread":
        changed_count = queryset.filter(read_at__isnull=False).update(read_at=None)
        if changed_count:
            messages.success(request, f"All {item_label} have been marked as unread.")
    else:
        messages.error(request, "Choose whether to mark the items as read or unread.")


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
def conversation_list(request):
    conversations = Conversation.objects.all() if request.user.is_administrator else request.user.conversations.all()
    query = request.GET.get("q", "").strip()
    if query:
        conversations = conversations.filter(Q(subject__icontains=query) | Q(messages__body__icontains=query)).distinct()
    # Display only: how many incoming messages in each thread this user has not
    # read yet (same rule as the sidebar badge), so unread threads stand out.
    unread_in_thread = (
        Message.objects.filter(conversation=OuterRef("pk"))
        .exclude(sender=request.user)
        .exclude(Exists(MessageReadReceipt.objects.filter(message=OuterRef("pk"), user=request.user)))
        .order_by()
        .values("conversation")
        .annotate(total=Count("pk"))
        .values("total")
    )
    conversations = conversations.annotate(
        unread_count=Coalesce(Subquery(unread_in_thread, output_field=IntegerField()), 0)
    )
    return render(request, "communications/conversation_list.html", {"conversations": conversations.prefetch_related("participants")})


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_POST
def messages_mark_all(request):
    """Set the current user's read state for all accessible incoming messages."""

    incoming_messages = _incoming_messages_for_user(request.user)
    action = request.POST.get("action")
    if action == "read":
        unread_ids = list(
            incoming_messages.exclude(read_receipts__user=request.user)
            .values_list("pk", flat=True)
            .distinct()
        )
        if unread_ids:
            MessageReadReceipt.objects.bulk_create(
                [MessageReadReceipt(message_id=message_id, user=request.user) for message_id in unread_ids],
                ignore_conflicts=True,
            )
            messages.success(request, "All accessible messages have been marked as read.")
    elif action == "unread":
        read_receipts = MessageReadReceipt.objects.filter(user=request.user, message__in=incoming_messages)
        changed_count = read_receipts.count()
        if changed_count:
            read_receipts.delete()
            messages.success(request, "All accessible messages have been marked as unread.")
    else:
        messages.error(request, "Choose whether to mark the messages as read or unread.")
    return redirect("communications:list")


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def notification_list(request):
    notifications = request.user.app_notifications.select_related("order")
    if request.method == "POST":
        _apply_bulk_read_state(request, notifications, "notifications")
        return redirect("communications:notifications")
    return render(request, "communications/notification_list.html", {"notifications": notifications})


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_GET
def unread_counts(request):
    """Read-only unread totals for the dashboard's live bell and sound alerts."""

    from accounts.context_processors import current_profile

    counts = current_profile(request)
    data = {
        "messages": counts["unread_messages_count"],
        "notifications": counts["unread_notifications_count"],
        "quotes": counts["unread_quote_requests_count"],
        "contacts": counts["unread_contact_requests_count"],
    }
    data["total"] = sum(data.values())
    # Sidebar areas outside the inbox; they are not added to the total because
    # each of these updates also arrives as a notification.
    data.update(counts["area_alerts"])
    latest = (
        request.user.app_notifications.filter(read_at__isnull=True)
        .order_by("-created_at", "-pk")
        .only("title")
        .first()
    )
    data["latest_notification"] = latest.title if latest else ""
    response = JsonResponse(data)
    response["Cache-Control"] = "no-store"
    return response


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_POST
def notification_open(request, notification_id):
    """Open a recipient-owned notification and clear its unread state."""

    notification = get_object_or_404(
        request.user.app_notifications.select_related("order"),
        pk=notification_id,
    )
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])

    if notification.link and url_has_allowed_host_and_scheme(
        notification.link,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(notification.link)
    return redirect("communications:notifications")


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_POST
def notification_read_state(request, notification_id):
    notification = get_object_or_404(request.user.app_notifications, pk=notification_id)
    action = request.POST.get("action")
    if action == "read" and notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=["read_at"])
    elif action == "unread" and notification.read_at is not None:
        notification.read_at = None
        notification.save(update_fields=["read_at"])
    elif action not in {"read", "unread"}:
        messages.error(request, "Choose whether to mark the notification as read or unread.")
    return redirect("communications:notifications")


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def conversation_start(request):
    initial = {
        key: value
        for key, value in {"recipient": request.GET.get("recipient"), "subject": request.GET.get("subject")}.items()
        if value
    }
    form = ConversationStartForm(request.POST or None, sender=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        recipient = form.cleaned_data["recipient"]
        conversation = Conversation.objects.create(created_by=request.user, subject=form.cleaned_data["subject"])
        conversation.participants.add(request.user, recipient)
        log_event(request, "conversation.created", conversation, {"recipient_id": recipient.pk})
        return redirect("communications:detail", conversation_id=conversation.pk)
    return render(request, "communications/conversation_start.html", {"form": form})


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_POST
def conversation_open(request, conversation_id):
    """Open a permitted conversation after recording an explicit read action."""

    conversation = _get_conversation(request, conversation_id)
    _mark_conversation_messages_read(conversation=conversation, user=request.user)
    return redirect("communications:detail", conversation_id=conversation.pk)


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def conversation_detail(request, conversation_id):
    conversation = _get_conversation(request, conversation_id)
    form = MessageForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        message = form.save(commit=False)
        message.conversation = conversation
        message.sender = request.user
        message.full_clean()
        message.save()
        log_event(request, "message.sent", message, {"conversation_id": conversation.pk})
        notify_message_recipients(
            message,
            dashboard_url=request.build_absolute_uri(reverse("dashboard")),
        )
        _mark_conversation_messages_read(conversation=conversation, user=request.user)
        return redirect("communications:detail", conversation_id=conversation.pk)
    has_unread_messages = conversation.messages.exclude(sender=request.user).exclude(read_receipts__user=request.user).exists()
    return render(
        request,
        "communications/conversation_detail.html",
        {
            "conversation": conversation,
            "messages": conversation.messages.select_related("sender").prefetch_related("read_receipts"),
            "form": form,
            "has_unread_messages": has_unread_messages,
        },
    )


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
def message_attachment(request, message_id):
    message = get_object_or_404(Message.objects.select_related("conversation"), pk=message_id)
    if not message.conversation.includes(request.user) or not message.attachment:
        raise PermissionDenied("This attachment is not available.")
    return FileResponse(message.attachment.open("rb"), as_attachment=True, filename=message.original_filename)


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
def conversation_poll(request, conversation_id):
    conversation = _get_conversation(request, conversation_id)
    try:
        after = int(request.GET.get("after", "0"))
    except ValueError:
        after = 0
    polled_messages = list(conversation.messages.filter(pk__gt=after).select_related("sender")[:50])
    data = [
        {
            "id": message.pk,
            "sender": message.sender.full_name,
            "body": message.body,
            "created_at": message.created_at.isoformat(),
            "has_attachment": bool(message.attachment),
        }
        for message in polled_messages
    ]
    active_after = timezone.now() - timedelta(seconds=15)
    typing_users = list(
        conversation.typing_indicators.filter(updated_at__gte=active_after)
        .exclude(user=request.user)
        .values_list("user__first_name", flat=True)
    )
    return JsonResponse({"messages": data, "typing_users": typing_users})


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_POST
def set_typing(request, conversation_id):
    conversation = _get_conversation(request, conversation_id)
    TypingIndicator.objects.update_or_create(conversation=conversation, user=request.user, defaults={})
    return JsonResponse({"ok": True, "at": timezone.now().isoformat()})


@require_http_methods(["GET", "POST"])
@rate_limit("quote-request", limit=8, window_seconds=3600)
def quote_request(request):
    form = QuoteRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        quote = form.save()
        admin_email = settings.ADMIN_EMAIL
        if admin_email:
            send_mail(
                "New CIPD Help Forum quote request",
                f"Quote request from {quote.first_name} {quote.last_name} ({quote.email}).",
                settings.DEFAULT_FROM_EMAIL,
                [admin_email],
                fail_silently=True,
            )
        messages.success(request, "Your quote request has been sent.")
        return redirect("communications:quote_request")
    return render(request, "communications/quote_request.html", {"form": form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def quote_request_list(request):
    quote_requests = QuoteRequest.objects.all()
    if request.method == "POST":
        _apply_bulk_read_state(request, quote_requests, "quote requests")
        return redirect("communications:quote_request_list")
    return render(request, "communications/quote_request_list.html", {"quote_requests": quote_requests})


@role_required(UserRole.ADMIN)
@require_POST
def quote_request_open(request, quote_id):
    """Mark an enquiry as read only after an administrator explicitly opens it."""

    quote = get_object_or_404(QuoteRequest, pk=quote_id)
    if quote.read_at is None:
        quote.read_at = timezone.now()
        quote.save(update_fields=["read_at"])
    return redirect("communications:quote_request_manage", quote_id=quote.pk)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def quote_request_manage(request, quote_id):
    quote = get_object_or_404(QuoteRequest, pk=quote_id)
    form = QuoteRequestManagementForm(request.POST or None, instance=quote)
    if request.method == "POST" and form.is_valid():
        quote = form.save(commit=False)
        if quote.admin_response:
            quote.responded_at = timezone.now()
        quote.save()
        if quote.admin_response:
            send_mail(
                "Response to your CIPD Help Forum quote request",
                quote.admin_response,
                settings.DEFAULT_FROM_EMAIL,
                [quote.email],
                fail_silently=True,
            )
        log_event(request, "quote_request.updated", quote, {"status": quote.status})
        messages.success(request, "Quote request updated. The recorded reply was sent using the configured email backend.")
        return redirect("communications:quote_request_manage", quote_id=quote.pk)
    return render(request, "communications/quote_request_manage.html", {"quote_request": quote, "form": form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def contact_request_list(request):
    contact_requests = ContactRequest.objects.all()
    if request.method == "POST":
        _apply_bulk_read_state(request, contact_requests, "contact enquiries")
        return redirect("communications:contact_request_list")
    return render(request, "communications/contact_request_list.html", {"contact_requests": contact_requests})


@role_required(UserRole.ADMIN)
@require_POST
def contact_request_open(request, contact_id):
    """Mark a contact enquiry as read only after an administrator opens it."""

    enquiry = get_object_or_404(ContactRequest, pk=contact_id)
    if enquiry.read_at is None:
        enquiry.read_at = timezone.now()
        enquiry.save(update_fields=["read_at"])
    return redirect("communications:contact_request_manage", contact_id=enquiry.pk)


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def contact_request_manage(request, contact_id):
    enquiry = get_object_or_404(ContactRequest, pk=contact_id)
    form = ContactRequestManagementForm(request.POST or None, instance=enquiry)
    if request.method == "POST" and form.is_valid():
        enquiry = form.save(commit=False)
        if enquiry.admin_response:
            enquiry.responded_at = timezone.now()
        enquiry.save()
        if enquiry.admin_response:
            send_mail(
                f"Response to your CIPD Help Forum enquiry: {enquiry.subject}",
                enquiry.admin_response,
                settings.DEFAULT_FROM_EMAIL,
                [enquiry.email],
                fail_silently=True,
            )
        log_event(request, "contact_request.updated", enquiry, {"status": enquiry.status})
        messages.success(request, "Contact request updated. The recorded reply was sent using the configured email backend.")
        return redirect("communications:contact_request_manage", contact_id=enquiry.pk)
    return render(request, "communications/contact_request_manage.html", {"contact_request": enquiry, "form": form})


@role_required(UserRole.CLIENT)
def complaint_list(request):
    """Show a client only the complaints they submitted and their responses."""

    if request.user.role != UserRole.CLIENT:
        raise PermissionDenied("Complaint history is available only to client accounts.")
    mark_area_alerts_read(request, "complaints")
    complaints = Complaint.objects.filter(client=request.user).select_related("order", "responded_by")
    return render(request, "communications/complaint_list.html", {"complaints": complaints})


def _schedule_complaint_alert(notifier, complaint_id):
    """Send a complaint alert once the complaint is saved, without failing the request."""

    def send():
        try:
            notifier(Complaint.objects.select_related("client", "order").get(pk=complaint_id))
        except Exception:
            logger.exception("Unable to send complaint alert", extra={"complaint_id": complaint_id})

    transaction.on_commit(send)


@role_required(UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
@rate_limit("client-complaint", limit=8, window_seconds=3600)
def complaint_create(request, order_number=None):
    """Create a client-owned complaint, optionally tied to one of their orders."""

    if request.user.role != UserRole.CLIENT:
        raise PermissionDenied("Only client accounts can raise a complaint.")

    fixed_order = None
    if order_number:
        fixed_order = get_object_or_404(
            request.user.client_orders.select_related("course_level", "unit"),
            order_number=order_number,
        )
    form = ComplaintForm(request.POST or None, client=request.user, fixed_order=fixed_order)
    if request.method == "POST" and form.is_valid():
        complaint = form.save(commit=False)
        complaint.client = request.user
        if fixed_order is not None:
            complaint.order = fixed_order
        complaint.full_clean()
        complaint.save()
        log_event(request, "complaint.created", complaint, {"order_number": complaint.order.order_number if complaint.order_id else ""})
        _schedule_complaint_alert(notify_complaint_submitted, complaint.pk)
        messages.success(request, "Your complaint has been recorded. You can follow its status and response in your complaint history.")
        return redirect("communications:complaint_list")
    return render(request, "communications/complaint_form.html", {"form": form, "order": fixed_order})


@role_required(UserRole.ADMIN)
def complaint_admin_list(request):
    complaints = Complaint.objects.select_related("client", "order", "responded_by")
    filter_form = ComplaintListFilterForm(request.GET)
    if filter_form.is_valid():
        if filter_form.cleaned_data["client_email"]:
            complaints = complaints.filter(client__email__iexact=filter_form.cleaned_data["client_email"])
        if filter_form.cleaned_data["status"]:
            complaints = complaints.filter(status=filter_form.cleaned_data["status"])
    return render(request, "communications/complaint_admin_list.html", {"complaints": complaints, "filter_form": filter_form})


@role_required(UserRole.ADMIN)
@require_http_methods(["GET", "POST"])
def complaint_manage(request, complaint_id):
    complaint = get_object_or_404(Complaint.objects.select_related("client", "order", "responded_by"), pk=complaint_id)
    form = ComplaintManagementForm(request.POST or None, instance=complaint)
    if request.method == "POST" and form.is_valid():
        client_sees_change = form.has_changed()
        complaint = form.save(commit=False)
        if complaint.admin_response.strip():
            complaint.responded_by = request.user
            complaint.responded_at = timezone.now()
        complaint.full_clean()
        complaint.save()
        log_event(request, "complaint.updated", complaint, {"status": complaint.status})
        if client_sees_change:
            _schedule_complaint_alert(notify_complaint_updated, complaint.pk)
        messages.success(request, "Complaint response and status updated.")
        return redirect("communications:complaint_manage", complaint_id=complaint.pk)
    return render(request, "communications/complaint_manage.html", {"complaint": complaint, "form": form})
