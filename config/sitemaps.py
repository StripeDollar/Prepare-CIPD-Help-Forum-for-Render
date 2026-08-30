"""Sitemap entries for the public marketing pages."""

from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.urls import reverse


class PublicPageSitemap(Sitemap):
    changefreq = "weekly"
    priority = 0.7

    _routes = (
        "home",
        "services",
        "cipd_assignment_support",
        "cmi_assignment_support",
        "cips_assignment_support",
        "courses",
        "about",
        "faq",
        "contact",
        "portfolio",
        "reviews",
        "blog",
    )
    _priorities = {
        "home": 1.0,
        "cipd_assignment_support": 0.9,
        "cmi_assignment_support": 0.9,
        "cips_assignment_support": 0.9,
        "services": 0.8,
        "courses": 0.8,
    }

    def items(self):
        return self._routes

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        return self._priorities.get(item, 0.6)

    def get_domain(self, site=None):
        return urlsplit(settings.PUBLIC_SITE_URL).netloc

    def get_protocol(self, protocol=None):
        return urlsplit(settings.PUBLIC_SITE_URL).scheme
