from .models import Country


def current_profile(request):
    if not request.user.is_authenticated:
        return {
            "current_profile": None,
            "country_choices": Country.choices,
            "unread_messages_count": 0,
            "unread_notifications_count": 0,
        }
    try:
        profile = request.user.profile
    except Exception:
        profile = None
    try:
        from communications.models import AppNotification, Message

        messages = Message.objects.exclude(sender=request.user).exclude(read_receipts__user=request.user)
        if not request.user.is_administrator:
            messages = messages.filter(conversation__participants=request.user)
        unread_messages_count = messages.distinct().count()
        unread_notifications_count = AppNotification.objects.filter(
            recipient=request.user,
            read_at__isnull=True,
        ).count()
    except Exception:
        # Template context must remain available during migrations or partial app startup.
        unread_messages_count = 0
        unread_notifications_count = 0
    return {
        "current_profile": profile,
        "country_choices": Country.choices,
        "unread_messages_count": unread_messages_count,
        "unread_notifications_count": unread_notifications_count,
    }
