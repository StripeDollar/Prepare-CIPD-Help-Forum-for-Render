"""Lightweight account-presence tracking for authenticated application users."""

from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import User


class ActiveUserTrackingMiddleware:
    """Record recent activity without creating a database write for every request.

    The stored timestamp is deliberately an approximate operational signal. An
    account is considered online by ``User.is_online`` while it remains inside
    the configured presence window.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not user.is_active:
            return response

        now = timezone.now()
        update_interval = max(int(getattr(settings, "USER_PRESENCE_UPDATE_INTERVAL_SECONDS", 60)), 1)
        stale_before = now - timedelta(seconds=update_interval)
        updated = User.objects.filter(pk=user.pk).filter(
            Q(last_seen_at__isnull=True) | Q(last_seen_at__lt=stale_before)
        ).update(last_seen_at=now)
        if updated:
            user.last_seen_at = now
        return response
