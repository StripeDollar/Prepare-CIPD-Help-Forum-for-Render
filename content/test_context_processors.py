from django.core.cache import cache
from django.test import TestCase

from .context_processors import site_context
from .models import SiteSettings


class PublicSiteContextCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_site_settings_context_is_cached_and_invalidated_after_a_save(self):
        site = SiteSettings.current()
        site.contact_email = "first@example.test"
        site.save()

        with self.assertNumQueries(1):
            first_context = site_context()
        with self.assertNumQueries(0):
            cached_context = site_context()
        self.assertEqual(first_context["support_email"], "first@example.test")
        self.assertEqual(cached_context["support_email"], "first@example.test")

        site.contact_email = "updated@example.test"
        site.save()

        with self.assertNumQueries(1):
            refreshed_context = site_context()
        self.assertEqual(refreshed_context["support_email"], "updated@example.test")
