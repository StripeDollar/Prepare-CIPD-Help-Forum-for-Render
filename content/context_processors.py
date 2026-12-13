"""Shared public-site contact and social-link context."""

from functools import lru_cache

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.templatetags.static import static

from .models import SiteSettings


SITE_CONTEXT_CACHE_KEY = "content.public-site-context:v1"
SITE_CONTEXT_CACHE_SECONDS = 300
_CACHE_MISS = object()


def site_context():
    """Return configured public contact details without creating database rows."""

    cached_context = cache.get(SITE_CONTEXT_CACHE_KEY, _CACHE_MISS)
    if cached_context is not _CACHE_MISS:
        return cached_context.copy()

    site = SiteSettings.objects.filter(pk=1).first()
    if not site:
        cache.set(SITE_CONTEXT_CACHE_KEY, {}, SITE_CONTEXT_CACHE_SECONDS)
        return {}

    context = {
        "hero_title": site.homepage_hero_title,
        "hero_copy": site.homepage_hero_copy,
        "services_intro_title": site.services_intro_title,
        "services_intro_copy": site.services_intro_copy,
        "support_email": site.contact_email,
        "support_phone": site.phone_number,
        "support_phone_link": site.phone_number.replace(" ", ""),
        "facebook_url": site.facebook_url,
        "linkedin_url": site.linkedin_url,
        "x_url": site.x_url,
    }
    if site.whatsapp_number:
        context["whatsapp_url"] = f"https://wa.me/{site.whatsapp_number.lstrip('+').replace(' ', '')}"
    context = {key: value for key, value in context.items() if value}
    cache.set(SITE_CONTEXT_CACHE_KEY, context, SITE_CONTEXT_CACHE_SECONDS)
    return context.copy()


def public_site_settings(request):
    """Expose configured public-site details to templates extending base.html."""

    return site_context()


# Approved third-party brand assets are optional: drop the file into
# static/images/brand/ and every placement picks it up. Until then, templates
# fall back to a plain-text mark, so a missing file can never break a page.
TURNITIN_LOGO_CANDIDATES = (
    "images/brand/turnitin-logo.svg",
    "images/brand/turnitin-logo.png",
    "images/brand/turnitin-logo.webp",
)


@lru_cache(maxsize=1)
def _turnitin_logo_url():
    for path in TURNITIN_LOGO_CANDIDATES:
        if finders.find(path):
            return static(path)
    return ""


def brand_assets(request):
    """Expose optional, permission-dependent brand assets to templates."""

    from config.learning_centres import awarding_body_logo

    assets = {
        "awarding_body_logos": {body: awarding_body_logo(body) for body in ("cipd", "cmi", "cips")},
    }
    logo_url = _turnitin_logo_url()
    if logo_url:
        assets["turnitin_logo_url"] = logo_url
    return assets
