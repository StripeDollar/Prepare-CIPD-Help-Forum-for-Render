from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db.models import Q
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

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
from .services import notify_message_recipients


def _get_conversation(request, conversation_id):
    conversation = get_object_or_404(Conversation.objects.prefetch_related("participants"), pk=conversation_id)
    if not conversation.includes(request.user):
        raise PermissionDenied("You cannot access this conversation.")
    return conversation


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
def conversation_list(request):
    conversations = Conversation.objects.all() if request.user.is_administrator else request.user.conversations.all()
    query = request.GET.get("q", "").strip()
    if query:
        conversations = conversations.filter(Q(subject__icontains=query) | Q(messages__body__icontains=query)).distinct()
    return render(request, "communications/conversation_list.html", {"conversations": conversations.prefetch_related("participants")})


@role_required(UserRole.ADMIN, UserRole.WRITER, UserRole.CLIENT)
@require_http_methods(["GET", "POST"])
def notification_list(request):
    notifications = request.user.app_notifications.select_related("order")
    if request.method == "POST":
        marked_count = notifications.filter(read_at__isnull=True).update(read_at=timezone.now())
        if marked_count:
            messages.success(request, "All notifications have been marked as read.")
        return redirect("communications:notifications")
    return render(request, "communications/notification_list.html", {"notifications": notifications})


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
        return redirect("communications:detail", conversation_id=conversation.pk)
    unread = conversation.messages.exclude(sender=request.user).exclude(read_receipts__user=request.user)
    MessageReadReceipt.objects.bulk_create(
        [MessageReadReceipt(message=message, user=request.user) for message in unread],
        ignore_conflicts=True,
    )
    return render(
        request,
        "communications/conversation_detail.html",
        {"conversation": conversation, "messages": conversation.messages.select_related("sender").prefetch_related("read_receipts"), "form": form},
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
    newly_read = [message for message in polled_messages if message.sender_id != request.user.pk]
    if newly_read:
        MessageReadReceipt.objects.bulk_create(
            [MessageReadReceipt(message=message, user=request.user) for message in newly_read],
            ignore_conflicts=True,
        )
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
def quote_request_list(request):
    return render(request, "communications/quote_request_list.html", {"quote_requests": QuoteRequest.objects.all()})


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
def contact_request_list(request):
    return render(request, "communications/contact_request_list.html", {"contact_requests": ContactRequest.objects.all()})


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
    complaints = Complaint.objects.filter(client=request.user).select_related("order", "responded_by")
    return render(request, "communications/complaint_list.html", {"complaints": complaints})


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
        complaint = form.save(commit=False)
        if complaint.admin_response.strip():
            complaint.responded_by = request.user
            complaint.responded_at = timezone.now()
        complaint.full_clean()
        complaint.save()
        log_event(request, "complaint.updated", complaint, {"status": complaint.status})
        messages.success(request, "Complaint response and status updated.")
        return redirect("communications:complaint_manage", complaint_id=complaint.pk)
    return render(request, "communications/complaint_manage.html", {"complaint": complaint, "form": form})
