"""Mark in-app notifications as read when the page they point to is opened."""

from __future__ import annotations

import logging

from django.utils import timezone

logger = logging.getLogger(__name__)

# Overview and inbox pages list many updates at once; opening them must not
# read every notification that happens to point there.
_NEVER_MARKS_READ = {
    "dashboard",
    "dashboard:home",
    "dashboard:admin",
    "dashboard:writer",
    "dashboard:client",
    "communications:notifications",
    "communications:list",
    "communications:unread_counts",
}


class OpenedLinkReadMiddleware:
    """Clear unread notifications whose link is the page being opened.

    A person can reach an update from the bell, an email, the order list or a
    bookmark. However they arrive, once they open the page the notification
    points to, it counts as read and its badge goes down. This runs before the
    view so the page renders with the lower count.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.method != "GET":
            return None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return None
        match = getattr(request, "resolver_match", None)
        if match is None or match.view_name in _NEVER_MARKS_READ:
            return None
        links = {request.path}
        full_path = request.get_full_path()
        if full_path != request.path:
            links.add(full_path)
        try:
            user.app_notifications.filter(read_at__isnull=True, link__in=links).update(read_at=timezone.now())
        except Exception:
            # Reading a page must never fail because a notice could not be updated.
            logger.exception("Unable to mark opened notifications as read")
        return None
