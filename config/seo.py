"""Public canonical URL helpers and crawl hygiene for private routes."""

from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponsePermanentRedirect


NOINDEX_VALUE = "noindex, nofollow, noarchive"


class RenderCanonicalHostRedirectMiddleware:
    """Keep the Render service hostname out of the public URL index."""

    _health_check_path = "/healthz/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        render_host = settings.RENDER_EXTERNAL_HOSTNAME.lower().rstrip(".")
        canonical_host = urlsplit(settings.PUBLIC_SITE_URL).hostname
        request_host = request.get_host().split(":", 1)[0].lower().rstrip(".")

        if (
            render_host
            and canonical_host
            and render_host != canonical_host
            and request_host == render_host
            and request.method in {"GET", "HEAD"}
            and request.path_info != self._health_check_path
        ):
            location = f"{settings.PUBLIC_SITE_URL.rstrip('/')}{request.get_full_path()}"
            return HttpResponsePermanentRedirect(location)

        return self.get_response(request)


class PrivateRouteNoIndexMiddleware:
    """Prevent private, authenticated, and transactional routes from appearing in search."""

    _public_paths = frozenset(
        {
            "/orders/quote/",
        }
    )
    _private_prefixes = (
        "/accounts/",
        "/api/",
        "/courses/manage/",
        "/content/manage/",
        "/dashboard/",
        "/django-admin/",
        "/messages/",
        "/orders/",
        "/payments/",
        "/register/",
    )
    _private_paths = frozenset(
        {
            "/healthz/",
            "/login/",
            "/forgot-password/",
            "/quote/",
            "/order-request/",
            "/place-order/",
        }
    )
    _private_content_paths = (
        "/content/portfolio/new/",
        "/content/blogs/new/",
        "/content/reviews/order/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    @classmethod
    def should_noindex(cls, path: str) -> bool:
        if path in cls._public_paths:
            return False
        return (
            path in cls._private_paths
            or path.startswith(cls._private_prefixes)
            or path.startswith(cls._private_content_paths)
        )

    def __call__(self, request):
        response = self.get_response(request)
        if self.should_noindex(request.path_info):
            response["X-Robots-Tag"] = NOINDEX_VALUE
        return response


def public_absolute_url(path):
    """Return a URL on the configured public site, never a proxy host."""

    return f"{settings.PUBLIC_SITE_URL.rstrip('/')}/{path.lstrip('/')}"
