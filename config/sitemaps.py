"""Sitemap entries for public, indexable pages."""

from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.db.models import Max, Q
from django.urls import reverse

from catalog.models import CourseLevel, CourseProvider
from content.models import BlogPost, PortfolioItem, PublicationStatus, Review


class PublicSiteSitemap(Sitemap):
    """Use the configured public domain instead of the request host."""

    def get_domain(self, site=None):
        return urlsplit(settings.PUBLIC_SITE_URL).netloc

    def get_protocol(self, protocol=None):
        return urlsplit(settings.PUBLIC_SITE_URL).scheme


class PublicPageSitemap(PublicSiteSitemap):
    changefreq = "weekly"
    priority = 0.7

    _routes = (
        "home",
        "services",
        "cipd_assignment_support",
        "cmi_assignment_support",
        "cips_assignment_support",
        "international_assignment_support",
        "what_we_do",
        "learning_centres",
        "cipd_assessment_units",
        "cmi_assessment_units",
        "cips_assignment_modules",
        "courses",
        "about",
        "faq",
        "contact",
        "privacy_policy",
        "terms_and_conditions",
        "refund_policy",
        "orders:quote",
        "portfolio",
        "reviews",
        "blog",
    )
    _priorities = {
        "home": 1.0,
        "cipd_assignment_support": 0.9,
        "cmi_assignment_support": 0.9,
        "cips_assignment_support": 0.9,
        "what_we_do": 0.9,
        "cipd_assessment_units": 0.9,
        "cmi_assessment_units": 0.9,
        "cips_assignment_modules": 0.9,
        "services": 0.8,
        "courses": 0.8,
        "privacy_policy": 0.3,
        "terms_and_conditions": 0.3,
        "refund_policy": 0.3,
        "orders:quote": 0.7,
    }

    def items(self):
        routes = list(self._routes)
        has_public_content = {
            "blog": BlogPost.objects.filter(status=PublicationStatus.PUBLISHED).exists(),
            "portfolio": PortfolioItem.objects.filter(status=PublicationStatus.PUBLISHED).exists(),
            "reviews": Review.objects.filter(status=Review.Status.APPROVED).exists(),
        }
        return [
            route
            for route in routes
            if route not in has_public_content or has_public_content[route]
        ]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        return self._priorities.get(item, 0.6)

class BlogPostSitemap(PublicSiteSitemap):
    changefreq = "weekly"
    priority = 0.7

    def items(self):
        return BlogPost.objects.filter(status=PublicationStatus.PUBLISHED).only("slug", "updated_at")

    def location(self, item):
        return reverse("blog_detail", kwargs={"slug": item.slug})

    def lastmod(self, item):
        return item.updated_at


class PortfolioItemSitemap(PublicSiteSitemap):
    changefreq = "monthly"
    priority = 0.5

    def items(self):
        return PortfolioItem.objects.filter(status=PublicationStatus.PUBLISHED).only("pk", "updated_at")

    def location(self, item):
        return reverse("portfolio_detail", kwargs={"pk": item.pk})

    def lastmod(self, item):
        return item.updated_at


class CourseProviderSitemap(PublicSiteSitemap):
    changefreq = "monthly"
    priority = 0.7

    def items(self):
        last_updated_by_provider = dict(
            CourseLevel.objects.filter(is_active=True)
            .values("provider")
            .annotate(last_updated=Max("updated_at"))
            .values_list("provider", "last_updated")
        )
        return [
            (provider, last_updated_by_provider.get(provider))
            for provider in CourseProvider.values
        ]

    def location(self, item):
        return reverse("catalog:provider", kwargs={"provider": item[0].lower()})

    def lastmod(self, item):
        return item[1]


class CourseLevelSitemap(PublicSiteSitemap):
    changefreq = "monthly"
    priority = 0.6

    def items(self):
        return (
            CourseLevel.objects.filter(is_active=True)
            .filter(
                Q(units__is_active=True)
                | Q(provider__in=(CourseProvider.CMI, CourseProvider.CIPS))
            )
            .distinct()
            .only("pk", "provider", "level", "updated_at")
        )

    def location(self, item):
        return item.get_absolute_url()

    def lastmod(self, item):
        return item.updated_at
