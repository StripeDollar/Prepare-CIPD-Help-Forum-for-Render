"""Cloudflare edge caching for explicitly public, anonymous HTML pages."""

import re

from django.conf import settings
from django.utils.cache import patch_cache_control


PUBLIC_HTML_PATHS = frozenset(
    {
        "/",
        "/about/",
        "/services/",
        "/privacy-policy/",
        "/terms-and-conditions/",
        "/refund-policy/",
        "/cipd-assignment-support/",
        "/cmi-assignment-support/",
        "/cips-assignment-support/",
        "/international-assignment-support/",
        "/what-we-do/",
        "/what-we-do/cipd-assessment-units/",
        "/what-we-do/cmi-assessment-units/",
        "/what-we-do/cips-assignment-modules/",
        "/courses/",
        "/portfolio/",
        "/reviews/",
        "/blog/",
        "/faq/",
    }
)

PUBLIC_HTML_PATH_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"^/courses/[^/]+/$",
        r"^/courses/[^/]+/level-\d+/$",
        r"^/portfolio/\d+/$",
        r"^/blog/[^/]+/$",
    )
)

MESSAGES_COOKIE_NAME = "messages"


class PublicCacheMiddleware:
    """Allow shared caching only for safe public pages with anonymous requests.

    This middleware sits before SessionMiddleware so its response check sees
    cookies set by sessions, CSRF protection, and messages middleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self.edge_ttl = int(getattr(settings, "PUBLIC_CACHE_EDGE_TTL", 3600))
        self.stale_if_error = int(getattr(settings, "PUBLIC_CACHE_STALE_IF_ERROR", 86400))

    def __call__(self, request):
        response = self.get_response(request)
        if not response.get("Content-Type", "").lower().startswith("text/html"):
            return response

        if not self._is_shareable(request, response):
            # Ensure every HTML response outside the narrow public allowlist is
            # safe even if a future view forgets to set a cache policy.
            response["Cache-Control"] = "private, no-store"
            return response

        # Preserve an explicit policy chosen by the view (for example,
        # @never_cache on a form page).
        if response.has_header("Cache-Control"):
            return response

        # stale-if-error lets Cloudflare keep serving its last good copy if
        # the server is briefly unreachable (for example during an update),
        # so visitors and crawlers see the page instead of a 5xx error.
        patch_cache_control(
            response,
            public=True,
            max_age=0,
            s_maxage=self.edge_ttl,
            stale_if_error=self.stale_if_error,
        )
        _remove_vary_cookie(response)
        return response

    @staticmethod
    def _is_shareable(request, response):
        path = request.path_info
        public_path = path in PUBLIC_HTML_PATHS or any(
            pattern.fullmatch(path) for pattern in PUBLIC_HTML_PATH_PATTERNS
        )
        return (
            request.method in {"GET", "HEAD"}
            and response.status_code == 200
            and not getattr(response, "streaming", False)
            and public_path
            and "noindex" not in response.get("X-Robots-Tag", "").lower()
            and settings.SESSION_COOKIE_NAME not in request.COOKIES
            and MESSAGES_COOKIE_NAME not in request.COOKIES
            and not request.META.get("HTTP_AUTHORIZATION")
            and not response.cookies
        )


def _remove_vary_cookie(response):
    """Drop Cookie from Vary when the anonymous representation is shareable."""

    if not response.has_header("Vary"):
        return
    kept = [
        value.strip()
        for value in response["Vary"].split(",")
        if value.strip() and value.strip().lower() != "cookie"
    ]
    if kept:
        response["Vary"] = ", ".join(kept)
    else:
        del response["Vary"]
