"""Sitemap entries for public, indexable pages.

Search engines (Google, Bing) and AI answer engines that build on them
(ChatGPT search, Copilot, Perplexity) read ``<lastmod>`` to decide what to
recrawl, so every entry carries a date that reflects a real content change.
``<changefreq>`` and ``<priority>`` are left out: Google and Bing ignore them.
"""

from datetime import date, datetime, time
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.db.models import Max, Q
from django.urls import reverse
from django.utils import timezone

from catalog.models import CourseLevel, CourseProvider, CourseUnit
from content.models import FAQ, BlogPost, PortfolioItem, PublicationStatus, Review

# The day each public page's own wording, links or structured data last
# changed. When you edit what a page says, set its date here to the day the
# change goes live. Pages that show database content (articles, reviews,
# FAQs, prices, units) also move forward on their own when that content changes.
PAGE_CONTENT_DATES = {
    "home": date(2026, 12, 19),
    "services": date(2026, 12, 19),
    "cipd_assignment_support": date(2026, 12, 19),
    "cmi_assignment_support": date(2026, 12, 19),
    "cips_assignment_support": date(2026, 12, 19),
    "international_assignment_support": date(2026, 12, 19),
    "what_we_do": date(2026, 12, 19),
    "learning_centres": date(2026, 12, 19),
    "cipd_assessment_units": date(2026, 12, 19),
    "cmi_assessment_units": date(2026, 12, 19),
    "cips_assignment_modules": date(2026, 12, 19),
    "courses": date(2026, 12, 19),
    "about": date(2026, 12, 19),
    "faq": date(2026, 12, 19),
    "contact": date(2026, 12, 19),
    "privacy_policy": date(2026, 12, 19),
    "terms_and_conditions": date(2026, 12, 19),
    "refund_policy": date(2026, 12, 19),
    "orders:quote": date(2026, 12, 19),
    "portfolio": date(2026, 12, 19),
    "reviews": date(2026, 12, 19),
    "blog": date(2026, 12, 19),
}

# The same, for the page templates behind every course provider page
# (/courses/cipd/) and every course level page (/courses/cipd/level-5/).
COURSE_PAGE_CONTENT_DATES = {
    "provider": date(2026, 12, 19),
    "level": date(2026, 12, 19),
}


def _clean(value):
    """An aware date-time without microseconds; a plain date counts from midnight."""

    if not value:
        return None
    if not isinstance(value, datetime):
        value = datetime.combine(value, time.min)
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return value.replace(microsecond=0)


def _latest(*values):
    """The most recent of several dates or date-times, ignoring empty ones."""

    present = [_clean(value) for value in values if value]
    return max(present) if present else None


def _published_posts():
    return BlogPost.objects.filter(status=PublicationStatus.PUBLISHED)


def _published_portfolio():
    return PortfolioItem.objects.filter(status=PublicationStatus.PUBLISHED)


def _approved_reviews():
    return Review.objects.filter(status=Review.Status.APPROVED)


def _max_updated(queryset):
    return queryset.aggregate(latest=Max("updated_at"))["latest"]


class PublicSiteSitemap(Sitemap):
    """Use the configured public domain instead of the request host."""

    def get_domain(self, site=None):
        return urlsplit(settings.PUBLIC_SITE_URL).netloc

    def get_protocol(self, protocol=None):
        return urlsplit(settings.PUBLIC_SITE_URL).scheme

    def public_url(self, path):
        return f"{settings.PUBLIC_SITE_URL.rstrip('/')}{path}"

    def images(self, item):
        """Absolute image URLs shown on the page (Google image sitemap extension)."""

        return ()

    def get_urls(self, page=1, site=None, protocol=None):
        urls = super().get_urls(page=page, site=site, protocol=protocol)
        for url in urls:
            url["images"] = self.images(url["item"])
        return urls


class PublicPageSitemap(PublicSiteSitemap):
    _routes = tuple(PAGE_CONTENT_DATES)

    def items(self):
        # Blog and portfolio are canonical discovery hubs even before their
        # first article or example is published. Keep them indexable and in
        # the sitemap while empty so crawlers can revisit them as they grow.
        has_public_content = {
            "reviews": _approved_reviews().exists(),
        }
        self._data_dates = self._content_data_dates()
        return [
            route
            for route in self._routes
            if route not in has_public_content or has_public_content[route]
        ]

    @staticmethod
    def _content_data_dates():
        """When the database content each page shows last changed."""

        from orders.models import PricingConfiguration

        posts = _max_updated(_published_posts())
        portfolio = _max_updated(_published_portfolio())
        reviews = _max_updated(_approved_reviews())
        faqs = _max_updated(FAQ.objects.filter(is_published=True))
        pricing = _max_updated(PricingConfiguration.objects.all())
        courses = _latest(
            _max_updated(CourseLevel.objects.filter(is_active=True)),
            _max_updated(CourseUnit.objects.filter(is_active=True)),
        )
        return {
            "home": (reviews,),
            "blog": (posts,),
            "portfolio": (portfolio,),
            "reviews": (reviews,),
            "faq": (faqs,),
            "orders:quote": (pricing,),
            "courses": (courses,),
        }

    def location(self, item):
        return reverse(item)

    def lastmod(self, item):
        data_dates = getattr(self, "_data_dates", None) or self._content_data_dates()
        return _latest(PAGE_CONTENT_DATES[item], *data_dates.get(item, ()))


class BlogPostSitemap(PublicSiteSitemap):
    def items(self):
        return _published_posts().only("slug", "updated_at", "featured_image").order_by("-published_at", "-pk")

    def location(self, item):
        return reverse("blog_detail", kwargs={"slug": item.slug})

    def lastmod(self, item):
        return _clean(item.updated_at)

    def images(self, item):
        if not item.featured_image:
            return ()
        return (self.public_url(reverse("blog_featured_image", kwargs={"slug": item.slug})),)


class PortfolioItemSitemap(PublicSiteSitemap):
    def items(self):
        return _published_portfolio().only("pk", "slug", "updated_at").order_by("-published_at", "-pk")

    def location(self, item):
        return reverse("portfolio_detail", kwargs={"slug": item.slug})

    def lastmod(self, item):
        return _clean(item.updated_at)


class CourseProviderSitemap(PublicSiteSitemap):
    def items(self):
        level_dates = dict(
            CourseLevel.objects.filter(is_active=True)
            .values("provider")
            .annotate(last_updated=Max("updated_at"))
            .values_list("provider", "last_updated")
        )
        unit_dates = dict(
            CourseUnit.objects.filter(is_active=True, course_level__is_active=True)
            .values("course_level__provider")
            .annotate(last_updated=Max("updated_at"))
            .values_list("course_level__provider", "last_updated")
        )
        return [
            (
                provider,
                _latest(COURSE_PAGE_CONTENT_DATES["provider"], level_dates.get(provider), unit_dates.get(provider)),
            )
            for provider in CourseProvider.values
        ]

    def location(self, item):
        return reverse("catalog:provider", kwargs={"provider": item[0].lower()})

    def lastmod(self, item):
        return item[1]


class CourseLevelSitemap(PublicSiteSitemap):
    """Level pages that have a unit list; pages without one are noindex."""

    def items(self):
        from catalog.level_pages import level_has_units

        levels = [
            level
            for level in CourseLevel.objects.filter(is_active=True)
            .annotate(units_updated=Max("units__updated_at", filter=Q(units__is_active=True)))
            .order_by("provider", "level")
            if level_has_units(level)
        ]
        article_dates = {
            (provider, number): latest
            for provider, number, latest in _published_posts()
            .filter(course_level__isnull=False)
            .values_list("course_level__provider", "course_level__level")
            .annotate(latest=Max("updated_at"))
            .values_list("course_level__provider", "course_level__level", "latest")
        }
        for level in levels:
            level.articles_updated = article_dates.get((level.provider, level.level))
        return levels

    def location(self, item):
        return item.get_absolute_url()

    def lastmod(self, item):
        return _latest(
            COURSE_PAGE_CONTENT_DATES["level"], item.updated_at, item.units_updated, item.articles_updated
        )
