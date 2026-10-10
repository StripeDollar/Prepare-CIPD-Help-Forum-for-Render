from django.test import TestCase, override_settings
from django.urls import reverse

from config.seo import NOINDEX_VALUE


@override_settings(SECURE_SSL_REDIRECT=False)
class PrivateRouteCrawlHygieneTests(TestCase):
    def test_private_and_transactional_routes_send_noindex_headers(self):
        private_paths = {
            "login": reverse("login"),
            "registration": reverse("register"),
            "writer registration": reverse("register_writer"),
            "course management": reverse("catalog:admin_levels"),
            "password reset": reverse("forgot_password"),
            "account settings": reverse("accounts:profile"),
            "dashboard": reverse("dashboard"),
            "orders": reverse("orders:list"),
            "payments": reverse("payments:list"),
            "messages": reverse("communications:list"),
            "quote request": reverse("quote"),
            "public order entry": reverse("place_order"),
            "health check": reverse("healthz"),
        }

        for label, path in private_paths.items():
            with self.subTest(route=label):
                response = self.client.get(path)
                self.assertEqual(response.headers.get("X-Robots-Tag"), NOINDEX_VALUE)

    def test_public_seo_pages_remain_indexable_and_robots_allows_crawling(self):
        for label, path in {
            "home": reverse("home"),
            "CIPD support": reverse("cipd_assignment_support"),
            "course directory": reverse("catalog:list"),
            "pricing": reverse("orders:quote"),
        }.items():
            with self.subTest(route=label):
                response = self.client.get(path)
                self.assertNotIn("X-Robots-Tag", response.headers)

        sitemap = self.client.get(reverse("sitemap"))
        sitemap_robots_tag = sitemap.headers.get("X-Robots-Tag", "")
        self.assertIn("noindex", sitemap_robots_tag)
        self.assertNotIn("nofollow", sitemap_robots_tag)

        robots = self.client.get(reverse("robots"))
        self.assertContains(robots, "Allow: /")
        self.assertNotContains(robots, "Disallow:")


@override_settings(
    SECURE_SSL_REDIRECT=False,
    PUBLIC_SITE_URL="https://cipdhelpforum.com",
    RENDER_EXTERNAL_HOSTNAME="cipd-help-forum.onrender.com",
    ALLOWED_HOSTS=["testserver", "cipdhelpforum.com", "cipd-help-forum.onrender.com"],
)
class RenderCanonicalHostRedirectTests(TestCase):
    def test_render_hostname_redirects_public_get_requests_to_the_canonical_domain(self):
        response = self.client.get(
            f"{reverse('home')}?campaign=search",
            HTTP_HOST="cipd-help-forum.onrender.com",
        )

        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            "https://cipdhelpforum.com/?campaign=search",
        )

    def test_render_health_check_remains_available_on_the_service_hostname(self):
        response = self.client.get(
            reverse("healthz"),
            HTTP_HOST="cipd-help-forum.onrender.com",
        )

        self.assertEqual(response.status_code, 200)

    def test_canonical_domain_is_not_redirected(self):
        response = self.client.get(reverse("home"), HTTP_HOST="cipdhelpforum.com")

        self.assertEqual(response.status_code, 200)
