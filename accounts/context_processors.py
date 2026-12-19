from django.db.models import Count, Q

from .models import Country, UserRole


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
        "area_alerts": area_alert_counts(request),
    }


# Notification kinds that also light up the sidebar item where the update lives.
AREA_NOTIFICATION_KINDS = {
    "client": {
        "complaints": ("complaint_updated",),
        "payments": ("payment_confirmed", "payment_notice"),
    },
    "writer": {
        "payouts": ("payout_updated",),
    },
}


def area_alert_counts(request):
    """Badge counts for sidebar areas other than the inbox, cached per request.

    Administrators see work waiting for them (open complaints, outside payments
    to verify). Clients and writers see unread updates about their complaints,
    payments and payouts; opening the update or the page clears the badge.
    """
    cached = getattr(request, "_area_alert_counts", None)
    if cached is not None:
        return cached
    counts = {"complaints": 0, "payment_notices": 0, "payments": 0, "payouts": 0, "bids": 0}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        try:
            if user.is_administrator:
                from communications.models import Complaint
                from payments.models import ExternalPaymentClaim

                counts["complaints"] = Complaint.objects.filter(
                    status__in=[Complaint.Status.OPEN, Complaint.Status.IN_REVIEW]
                ).count()
                counts["payment_notices"] = ExternalPaymentClaim.objects.filter(
                    status=ExternalPaymentClaim.Status.SUBMITTED
                ).count()
                from orders.models import OrderBid

                counts["bids"] = OrderBid.objects.filter(status=OrderBid.Status.PENDING).count()
            else:
                if user.role == UserRole.WRITER:
                    from orders.models import OrderBid

                    counts["bids"] = OrderBid.objects.filter(writer=user, status=OrderBid.Status.PENDING).count()
                areas = AREA_NOTIFICATION_KINDS.get(user.role, {})
                if areas:
                    unread = user.app_notifications.filter(read_at__isnull=True)
                    aggregates = unread.aggregate(
                        **{area: Count("id", filter=Q(kind__in=kinds)) for area, kinds in areas.items()}
                    )
                    counts.update({area: value or 0 for area, value in aggregates.items()})
        except Exception:
            # Navigation must still render during migrations or partial startup.
            pass
    try:
        request._area_alert_counts = counts
    except AttributeError:
        pass
    return counts


# Updates that are fully shown on the area's list page, so opening it reads them.
# A declined payment notice is kept unread until its own page is opened.
AREA_CLEARED_ON_OPEN = {
    "complaints": ("complaint_updated",),
    "payments": ("payment_confirmed",),
    "payouts": ("payout_updated",),
}


def mark_area_alerts_read(request, area):
    """Opening a page marks the updates its sidebar badge counted as read."""

    user = request.user
    if area not in AREA_NOTIFICATION_KINDS.get(getattr(user, "role", ""), {}):
        return 0
    kinds = AREA_CLEARED_ON_OPEN.get(area)
    if not kinds or user.is_administrator:
        return 0
    from django.utils import timezone

    updated = user.app_notifications.filter(read_at__isnull=True, kind__in=kinds).update(read_at=timezone.now())
    if updated and hasattr(request, "_area_alert_counts"):
        del request._area_alert_counts
    return updated


# ---------------------------------------------------------------------------
# Administrator navigation
# ---------------------------------------------------------------------------
# Maps a resolved URL (namespace:url_name) to the admin sidebar item that
# should be marked as the current page. Keeping this in one place means every
# administration page highlights the same, single navigation entry.
_ADMIN_NAV_ROUTES = {
    "dashboard:admin": "overview",
    "orders:bids": "bids",
    "orders:time_requests": "time_requests",
    "orders:admin_create": "orders",
    "orders:detail": "orders",
    "orders:edit": "orders",
    "communications:list": "messages",
    "communications:detail": "messages",
    "communications:start": "messages",
    "communications:notifications": "notifications",
    "communications:quote_request_list": "quotes",
    "communications:quote_request_manage": "quotes",
    "communications:contact_request_list": "contacts",
    "communications:contact_request_manage": "contacts",
    "communications:complaint_admin_list": "complaints",
    "communications:complaint_manage": "complaints",
    "accounts:client_list": "clients",
    "accounts:writer_list": "writers",
    "accounts:writer_create": "writers",
    "accounts:writer_delete": "writers",
    "accounts:request_email_change": "profile",
    "accounts:confirm_email_change": "profile",
    "accounts:request_phone_change": "profile",
    "accounts:confirm_phone_change": "profile",
    "accounts:close_account": "profile",
    "accounts:user_management": "clients",
    "accounts:user_detail": "clients",
    "accounts:user_edit": "clients",
    "accounts:activity": "activity",
    "accounts:profile": "profile",
    "accounts:change_password": "security",
    "payments:list": "payments",
    "payments:detail": "payments",
    "payments:refund": "payments",
    "payments:receipt": "payments",
    "payments:invoice": "payments",
    "payments:report": "reports",
    "payments:writer_payout_admin_list": "payouts",
    "payments:writer_payout_manage": "payouts",
    "payments:invoice_list": "invoices",
    "payments:invoice_create": "invoices",
    "payments:invoice_detail": "invoices",
    "payments:payment_notice_list": "payment_notices",
    "payments:payment_notice_detail": "payment_notices",
    "payments:invoice_edit": "invoices",
    "payments:invoice_business_profile": "invoices",
    "orders:pricing_settings": "pricing",
    "content:site_settings": "website_settings",
    "content:admin_portfolio_list": "portfolio",
    "content:admin_portfolio_edit": "portfolio",
    "content:portfolio_create": "portfolio",
    "content:admin_blog_list": "blog",
    "content:admin_blog_edit": "blog",
    "content:blog_create": "blog",
    "content:admin_reviews": "reviews",
    "content:admin_review_edit": "reviews",
    "content:admin_faqs": "faqs",
    "content:admin_faq_edit": "faqs",
    "catalog:admin_levels": "courses",
    "catalog:admin_level_edit": "courses",
    "catalog:admin_units": "courses",
    "catalog:admin_unit_edit": "courses",
}

# Order list shortcuts share one URL and differ only by the status filter.
_ORDER_STATUS_ITEMS = {
    "draft": "drafts",
    "available": "available",
    "awaiting_review": "review",
    "revision": "revisions",
}

# Which collapsible sidebar group each item lives in, so the group holding
# the current page is always rendered open.
_ADMIN_NAV_GROUPS = {
    "orders": "orders", "drafts": "orders", "available": "orders", "bids": "orders", "review": "orders", "revisions": "orders",
    "time_requests": "orders", "late": "orders",
    "messages": "inbox", "notifications": "inbox", "quotes": "inbox", "contacts": "inbox", "complaints": "inbox",
    "clients": "people", "writers": "people", "writers_pending": "people",
    "payments": "finance", "payment_notices": "finance", "invoices": "finance", "payouts": "finance", "reports": "finance",
    "portfolio": "content", "reviews": "content", "blog": "content", "courses": "content", "faqs": "content",
    "website_settings": "settings", "pricing": "settings", "activity": "settings",
}


def _admin_nav_active(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return ""
    route = f"{match.namespace}:{match.url_name}" if match.namespace else (match.url_name or "")
    if route == "orders:list":
        if request.GET.get("timing") == "late":
            return "late"
        return _ORDER_STATUS_ITEMS.get(request.GET.get("status", ""), "orders")
    if route == "accounts:writer_list" and request.GET.get("approval") == "pending":
        return "writers_pending"
    if route in _ADMIN_NAV_ROUTES:
        return _ADMIN_NAV_ROUTES[route]
    # Every other order page (detail, assign, cancel, status, delete...) belongs to Orders.
    if match.namespace == "orders":
        return "orders"
    return ""


def admin_navigation(request):
    """Counts and current-page state for the shared administrator sidebar.

    Work that needs an administrator decision gets an amber badge; the People
    group shows grey totals of client and writer accounts.
    """
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(user, "is_administrator", False)):
        return {}
    active = _admin_nav_active(request)
    counts = {
        "drafts": 0, "available": 0, "review": 0, "revisions": 0,
        "complaints": 0, "payment_notices": 0, "clients": 0, "writers": 0, "writers_pending": 0, "bids": 0,
        "time_requests": 0, "late": 0,
    }
    try:
        from orders.deadlines import overdue_filter
        from orders.models import DeadlineExtensionRequest, Order

        order_counts = Order.objects.aggregate(
            drafts=Count("id", filter=Q(status=Order.Status.DRAFT, payment_status=Order.PaymentStatus.PENDING)),
            review=Count("id", filter=Q(status=Order.Status.AWAITING_REVIEW)),
            revisions=Count("id", filter=Q(status=Order.Status.REVISION)),
            late=Count("id", filter=overdue_filter()),
        )
        counts.update(order_counts)
        counts["time_requests"] = DeadlineExtensionRequest.objects.filter(
            status=DeadlineExtensionRequest.Status.PENDING
        ).count()
        # Matches the writer marketplace and the overview metric exactly.
        counts["available"] = Order.objects.available_to_writers().count()
        area = area_alert_counts(request)
        counts["payment_notices"] = area["payment_notices"]
        counts["complaints"] = area["complaints"]
        counts["bids"] = area["bids"]
        from .models import User

        people = User.objects.filter(role__in=[UserRole.CLIENT, UserRole.WRITER]).aggregate(
            clients=Count("id", filter=Q(role=UserRole.CLIENT)),
            writers=Count("id", filter=Q(role=UserRole.WRITER)),
            writers_pending=Count("id", filter=Q(role=UserRole.WRITER, is_writer_approved=False, is_active=True)),
        )
        counts.update(people)
    except Exception:
        # Navigation must still render during migrations or partial startup.
        pass
    return {
        "nav_active": active,
        "admin_nav": {
            "active": active,
            "group": _ADMIN_NAV_GROUPS.get(active, ""),
            "counts": counts,
        },
    }


# Writer sidebar: one menu for every writer page.
_WRITER_ORDER_STATUS_ITEMS = {
    "available": "available",
    "assigned": "assigned",
    "in_progress": "in_progress",
    "revision": "revisions",
    "awaiting_review": "under_review",
    "completed": "completed",
}
_WRITER_NAV_ROUTES = {
    "dashboard:writer": "overview",
    "orders:my_bids": "bids",
    "communications:list": "messages",
    "communications:detail": "messages",
    "communications:start": "messages",
    "communications:notifications": "notifications",
    "payments:writer_payout_history": "earnings",
    "accounts:profile": "profile",
    "accounts:request_email_change": "profile",
    "accounts:confirm_email_change": "profile",
    "accounts:request_phone_change": "profile",
    "accounts:confirm_phone_change": "profile",
    "accounts:close_account": "profile",
    "accounts:change_password": "security",
    "accounts:writer_security": "security",
}
_WRITER_NAV_GROUPS = {
    "orders": "work", "available": "work", "bids": "work", "assigned": "work", "in_progress": "work",
    "revisions": "work", "under_review": "work", "completed": "work",
    "messages": "inbox", "notifications": "inbox",
    "earnings": "earnings",
}


def _writer_nav_active(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return ""
    route = f"{match.namespace}:{match.url_name}" if match.namespace else (match.url_name or "")
    if route == "orders:list":
        return _WRITER_ORDER_STATUS_ITEMS.get(request.GET.get("status", ""), "orders")
    if route in _WRITER_NAV_ROUTES:
        return _WRITER_NAV_ROUTES[route]
    if match.namespace == "orders":
        return "orders"
    return ""


def writer_navigation(request):
    """Current-page state and work counts for the shared writer sidebar."""

    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(user, "role", "") == UserRole.WRITER):
        return {}
    active = _writer_nav_active(request)
    counts = {"available": 0, "assigned": 0, "in_progress": 0, "revisions": 0, "under_review": 0, "to_rate": 0}
    try:
        from content.models import Review
        from orders.models import Order

        # The learner reviewed the work; the writer has not rated the learner yet.
        counts["to_rate"] = Review.objects.filter(
            writer=user, order__isnull=False, order__writer_feedback__isnull=True
        ).count()

        counts.update(
            Order.objects.for_writer(user).aggregate(
                assigned=Count("id", filter=Q(status=Order.Status.ASSIGNED)),
                in_progress=Count("id", filter=Q(status=Order.Status.IN_PROGRESS)),
                revisions=Count("id", filter=Q(status=Order.Status.REVISION)),
                under_review=Count("id", filter=Q(status=Order.Status.AWAITING_REVIEW)),
            )
        )
        if getattr(user, "is_writer_approved", False):
            counts["available"] = Order.objects.available_to_writers().count()
    except Exception:
        pass
    return {
        "nav_active": active,
        "writer_nav": {
            "active": active,
            "group": _WRITER_NAV_GROUPS.get(active, ""),
            "counts": counts,
        },
    }


# Client sidebar: one menu for every client page.
_CLIENT_NAV_ROUTES = {
    "dashboard:client": "overview",
    "orders:create": "new_order",
    "content:submit_review": "completed",
    "communications:list": "messages",
    "communications:detail": "messages",
    "communications:start": "messages",
    "communications:notifications": "notifications",
    "communications:complaint_list": "complaints",
    "communications:complaint_create": "complaints",
    "communications:complaint_create_for_order": "complaints",
    "accounts:profile": "profile",
    "accounts:request_email_change": "profile",
    "accounts:confirm_email_change": "profile",
    "accounts:request_phone_change": "profile",
    "accounts:confirm_phone_change": "profile",
    "accounts:close_account": "profile",
    "accounts:change_password": "security",
}
_CLIENT_NAV_GROUPS = {
    "new_order": "orders", "orders": "orders", "awaiting_payment": "orders", "completed": "orders",
    "messages": "inbox", "notifications": "inbox",
    "payments": "billing", "complaints": "billing",
}


def _client_nav_active(request):
    match = getattr(request, "resolver_match", None)
    if match is None:
        return ""
    route = f"{match.namespace}:{match.url_name}" if match.namespace else (match.url_name or "")
    if route == "orders:list":
        if request.GET.get("payment") == "pending":
            return "awaiting_payment"
        if request.GET.get("status") == "completed":
            return "completed"
        return "orders"
    if route in _CLIENT_NAV_ROUTES:
        return _CLIENT_NAV_ROUTES[route]
    if match.namespace == "payments":
        return "payments"
    if match.namespace == "orders":
        return "orders"
    return ""


def client_navigation(request):
    """Current-page state and to-do counts for the shared client sidebar."""

    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(user, "role", "") == UserRole.CLIENT):
        return {}
    active = _client_nav_active(request)
    counts = {"awaiting_payment": 0, "active": 0, "to_review": 0}
    try:
        from orders.models import Order

        counts.update(
            Order.objects.for_client(user).aggregate(
                awaiting_payment=Count(
                    "id",
                    filter=Q(
                        payment_status=Order.PaymentStatus.PENDING,
                        status__in=[Order.Status.DRAFT, Order.Status.PAYMENT_PENDING],
                    ),
                ),
                active=Count(
                    "id",
                    filter=Q(
                        status__in=[
                            Order.Status.AVAILABLE,
                            Order.Status.ASSIGNED,
                            Order.Status.IN_PROGRESS,
                            Order.Status.AWAITING_REVIEW,
                            Order.Status.REVISION,
                        ]
                    ),
                ),
                to_review=Count("id", filter=Q(status=Order.Status.COMPLETED, review__isnull=True)),
            )
        )
    except Exception:
        pass
    return {
        "nav_active": active,
        "client_nav": {
            "active": active,
            "group": _CLIENT_NAV_GROUPS.get(active, ""),
            "counts": counts,
        },
    }
