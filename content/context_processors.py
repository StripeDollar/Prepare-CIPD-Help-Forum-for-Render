"""Shared public-site contact and social-link context."""

from .models import SiteSettings


def site_context():
    """Return configured public contact details without creating database rows."""

    site = SiteSettings.objects.filter(pk=1).first()
    if not site:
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
    return {key: value for key, value in context.items() if value}


def public_site_settings(request):
    """Expose configured public-site details to templates extending base.html."""

    return site_context()
