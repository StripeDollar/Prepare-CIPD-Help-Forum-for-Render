from .models import Country


def current_profile(request):
    if not request.user.is_authenticated:
        return {
            "current_profile": None,
            "country_choices": Country.choices,
            "unread_messages_count": 0,
            "read_messages_count": 0,
            "unread_notifications_count": 0,
            "read_notifications_count": 0,
            "unread_quote_requests_count": 0,
            "read_quote_requests_count": 0,
            "unread_contact_requests_count": 0,
            "read_contact_requests_count": 0,
        }
    try:
        profile = request.user.profile
    except Exception:
        profile = None
    try:
        from communications.models import AppNotification, ContactRequest, Message, MessageReadReceipt, QuoteRequest

        incoming_messages = Message.objects.exclude(sender=request.user)
        if not request.user.is_administrator:
            incoming_messages = incoming_messages.filter(conversation__participants=request.user)
        incoming_messages = incoming_messages.distinct()
        unread_messages_count = incoming_messages.exclude(read_receipts__user=request.user).count()
        read_messages_count = MessageReadReceipt.objects.filter(user=request.user, message__in=incoming_messages).count()

        notifications = AppNotification.objects.filter(recipient=request.user)
        unread_notifications_count = notifications.filter(read_at__isnull=True).count()
        read_notifications_count = notifications.filter(read_at__isnull=False).count()

        if request.user.is_administrator:
            quote_requests = QuoteRequest.objects.all()
            contact_requests = ContactRequest.objects.all()
            unread_quote_requests_count = quote_requests.filter(read_at__isnull=True).count()
            read_quote_requests_count = quote_requests.filter(read_at__isnull=False).count()
            unread_contact_requests_count = contact_requests.filter(read_at__isnull=True).count()
            read_contact_requests_count = contact_requests.filter(read_at__isnull=False).count()
        else:
            unread_quote_requests_count = 0
            read_quote_requests_count = 0
            unread_contact_requests_count = 0
            read_contact_requests_count = 0
    except Exception:
        # Template context must remain available during migrations or partial app startup.
        unread_messages_count = 0
        read_messages_count = 0
        unread_notifications_count = 0
        read_notifications_count = 0
        unread_quote_requests_count = 0
        read_quote_requests_count = 0
        unread_contact_requests_count = 0
        read_contact_requests_count = 0
    return {
        "current_profile": profile,
        "country_choices": Country.choices,
        "unread_messages_count": unread_messages_count,
        "read_messages_count": read_messages_count,
        "unread_notifications_count": unread_notifications_count,
        "read_notifications_count": read_notifications_count,
        "unread_quote_requests_count": unread_quote_requests_count,
        "read_quote_requests_count": read_quote_requests_count,
        "unread_contact_requests_count": unread_contact_requests_count,
        "read_contact_requests_count": read_contact_requests_count,
    }
