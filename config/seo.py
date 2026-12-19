"""Public canonical URL helpers and crawl hygiene for private routes."""

import html
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps.views import sitemap as django_sitemap
from django.http import HttpResponsePermanentRedirect
from django.templatetags.static import static


NOINDEX_VALUE = "noindex, nofollow, noarchive"
THIN_PAGE_NOINDEX_VALUE = "noindex, follow"


class CanonicalHostRedirectMiddleware:
    """Redirect the www alias straight to the configured canonical URL."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        canonical_host = (
            (urlsplit(settings.PUBLIC_SITE_URL).hostname or "").lower().rstrip(".")
        )
        request_host = request.get_host().split(":", 1)[0].lower().rstrip(".")
        redirect_hosts = set()

        if canonical_host.startswith("www."):
            redirect_hosts.add(canonical_host[4:])
        elif canonical_host:
            redirect_hosts.add(f"www.{canonical_host}")
        if (
            canonical_host
            and request_host in redirect_hosts
            and request.method in {"GET", "HEAD"}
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


class SocialMetaFallbackMiddleware:
    """Give every public page Open Graph and Twitter card tags.

    Pages that already declare their own ``og:title`` are left untouched. For the
    rest, the tags are built from the page's own title, meta description and
    canonical link, so link previews and AI answer engines see the same summary
    that search engines do.
    """

    DEFAULT_IMAGE = "images/home/learner-study.jpg"
    DEFAULT_IMAGE_ALT = "Learner working at a laptop in a quiet study space"
    _title_re = re.compile(r"<title>(.*?)</title>", re.S | re.I)
    _description_re = re.compile(r'<meta name="description" content="([^"]*)"', re.I)
    _canonical_re = re.compile(r'<link rel="canonical" href="([^"]*)"', re.I)

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            request.method != "GET"
            or response.status_code != 200
            or getattr(response, "streaming", False)
            or "text/html" not in response.get("Content-Type", "")
            or PrivateRouteNoIndexMiddleware.should_noindex(request.path_info)
        ):
            return response
        content = response.content.decode(response.charset or "utf-8", errors="replace")
        head_end = content.find("</head>")
        if head_end == -1:
            return response
        head = content[:head_end]
        image = public_absolute_url(static(self.DEFAULT_IMAGE))
        if 'property="og:title"' in head:
            if 'property="og:image"' in head:
                return response
            # The page wrote its own text tags but no preview image.
            tags = [
                f'<meta property="og:image" content="{image}">',
                f'<meta property="og:image:alt" content="{self.DEFAULT_IMAGE_ALT}">',
            ]
            if 'name="twitter:card"' not in head:
                tags.append('<meta name="twitter:card" content="summary_large_image">')
            return self._inject(response, content, head_end, tags)
        title_match = self._title_re.search(head)
        if not title_match:
            return response

        def attr(value):
            return html.escape(html.unescape(" ".join(value.split())), quote=True)

        title = attr(title_match.group(1))
        description_match = self._description_re.search(head)
        description = attr(description_match.group(1)) if description_match else ""
        canonical_match = self._canonical_re.search(head)
        url = canonical_match.group(1) if canonical_match else public_absolute_url(request.path)
        tags = [
            '<meta property="og:type" content="website">',
            f'<meta property="og:title" content="{title}">',
            f'<meta property="og:url" content="{url}">',
            f'<meta property="og:image" content="{image}">',
            f'<meta property="og:image:alt" content="{self.DEFAULT_IMAGE_ALT}">',
            '<meta property="og:locale" content="en_GB">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{title}">',
            f'<meta name="twitter:image" content="{image}">',
        ]
        if description:
            tags.insert(2, f'<meta property="og:description" content="{description}">')
            tags.append(f'<meta name="twitter:description" content="{description}">')
        return self._inject(response, content, head_end, tags)

    @staticmethod
    def _inject(response, content, head_end, tags):
        content = content[:head_end] + "  " + "\n  ".join(tags) + "\n" + content[head_end:]
        response.content = content.encode(response.charset or "utf-8")
        if response.has_header("Content-Length"):
            response["Content-Length"] = str(len(response.content))
        return response



class CrawlHintLinkMiddleware:
    """Mark links to pages that must stay out of search with rel="nofollow".

    Sign-in, registration, order forms, quote forms and filtered views carry a
    noindex header. Every public page links to some of them (the header, the
    footer and each unit's "Order Now"), so crawlers kept discovering hundreds
    of these URLs and listing them in Search Console under "Excluded by
    'noindex' tag". A nofollow hint asks crawlers not to follow those links
    while visitors use them exactly as before.
    """

    _anchor_re = re.compile(r"<a\b[^>]*>", re.I)
    _href_re = re.compile(r'\shref="([^"]*)"', re.I)
    _rel_re = re.compile(r'\srel="([^"]*)"', re.I)

    def __init__(self, get_response):
        self.get_response = get_response
        self._hosts = {
            (urlsplit(settings.PUBLIC_SITE_URL).netloc or "").lower(),
        }
        canonical = next(iter(self._hosts))
        if canonical:
            self._hosts.add(canonical[4:] if canonical.startswith("www.") else f"www.{canonical}")

    @classmethod
    def is_hidden_target(cls, path, query):
        """Whether a link target is a page kept out of search results."""

        if PrivateRouteNoIndexMiddleware.should_noindex(path):
            return True
        if path == "/blog/" and ("provider=" in query or "unit=" in query):
            return True  # Learning Hub unit filters (noindex, follow)
        if path == "/contact/" and query:
            return True  # Contact topics share the /contact/ canonical
        return False

    def _hint(self, match):
        tag = match.group(0)
        href_match = self._href_re.search(tag)
        if not href_match:
            return tag
        target = urlsplit(html.unescape(href_match.group(1)))
        if target.scheme not in ("", "http", "https"):
            return tag
        if target.netloc and target.netloc.lower() not in self._hosts:
            return tag
        if not target.path.startswith("/") or not self.is_hidden_target(target.path, target.query):
            return tag
        rel_match = self._rel_re.search(tag)
        if rel_match:
            values = rel_match.group(1).split()
            if "nofollow" in values:
                return tag
            return tag[: rel_match.start(1)] + " ".join([*values, "nofollow"]) + tag[rel_match.end(1):]
        return tag[:2] + ' rel="nofollow"' + tag[2:]

    def __call__(self, request):
        response = self.get_response(request)
        if (
            request.method != "GET"
            or response.status_code != 200
            or getattr(response, "streaming", False)
            or "text/html" not in response.get("Content-Type", "")
            or PrivateRouteNoIndexMiddleware.should_noindex(request.path_info)
        ):
            return response
        content = response.content.decode(response.charset or "utf-8", errors="replace")
        updated = self._anchor_re.sub(self._hint, content)
        if updated != content:
            response.content = updated.encode(response.charset or "utf-8")
            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))
        return response

def public_absolute_url(path):
    """Return a URL on the configured public site, never a proxy host."""

    return f"{settings.PUBLIC_SITE_URL.rstrip('/')}/{path.lstrip('/')}"


def public_sitemap(request, *args, **kwargs):
    """Serve the public sitemap without Django's default noindex response header."""

    response = django_sitemap(request, *args, **kwargs)
    response.headers.pop("X-Robots-Tag", None)
    # Let browsers, Cloudflare and crawlers reuse the file for an hour; Django
    # also sends Last-Modified from the newest <lastmod> in the file.
    response["Cache-Control"] = "public, max-age=3600"
    response["Content-Type"] = "application/xml; charset=utf-8"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def seo_context(request):
    """Expose the canonical public origin so templates can reference site-wide schema ids."""

    return {"public_site_url": settings.PUBLIC_SITE_URL.rstrip("/")}
