from xml.etree import ElementTree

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

    def test_empty_blog_and_portfolio_hubs_remain_indexable_and_in_sitemap(self):
        for label, path in {
            "empty blog listing": reverse("blog"),
            "empty portfolio listing": reverse("portfolio"),
        }.items():
            with self.subTest(route=label):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("X-Robots-Tag", response.headers)

        sitemap = self.client.get(reverse("sitemap"))
        self.assertEqual(sitemap.status_code, 200)
        namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"
        locations = {node.text for node in ElementTree.fromstring(sitemap.content).iter(namespace)}
        self.assertIn("https://cipdhelpforum.com/blog/", locations)
        self.assertIn("https://cipdhelpforum.com/portfolio/", locations)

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
        self.assertNotIn("X-Robots-Tag", sitemap.headers)

        robots = self.client.get(reverse("robots"))
        self.assertContains(robots, "Allow: /")
        self.assertNotContains(robots, "Disallow:")


@override_settings(
    SECURE_SSL_REDIRECT=False,
    PUBLIC_SITE_URL="https://cipdhelpforum.com",
    ALLOWED_HOSTS=["testserver", "cipdhelpforum.com", "www.cipdhelpforum.com"],
)
class CanonicalHostRedirectTests(TestCase):
    def test_www_hostname_redirects_public_get_requests_to_the_canonical_domain(self):
        response = self.client.get(
            f"{reverse('home')}?campaign=search",
            HTTP_HOST="www.cipdhelpforum.com",
        )

        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            "https://cipdhelpforum.com/?campaign=search",
        )

    def test_canonical_domain_is_not_redirected(self):
        response = self.client.get(reverse("home"), HTTP_HOST="cipdhelpforum.com")

        self.assertEqual(response.status_code, 200)


@override_settings(SECURE_SSL_REDIRECT=False, PUBLIC_SITE_URL="https://cipdhelpforum.com")
class AnswerEngineMetadataTests(TestCase):
    """Link previews, structured data and the llms.txt guide for answer engines."""

    def _json_ld(self, response):
        import json
        import re

        blocks = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            response.content.decode(),
            re.S,
        )
        return [json.loads(block) for block in blocks]

    def test_every_public_page_gets_a_preview_image_and_title(self):
        for route in ("about", "services", "contact", "faq", "refund_policy", "courses", "learning_centres"):
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertEqual(html.count('property="og:title"'), 1)
                self.assertEqual(html.count('property="og:image"'), 1)
                self.assertIn('name="twitter:card"', html)

    def test_private_pages_do_not_receive_social_tags(self):
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, 'property="og:title"')

    def test_public_pages_publish_linked_structured_data(self):
        for route, schema_type in (
            ("about", "AboutPage"),
            ("contact", "ContactPage"),
            ("services", "WebPage"),
            ("courses", "CollectionPage"),
            ("refund_policy", "WebPage"),
        ):
            with self.subTest(route=route):
                graph = self._json_ld(self.client.get(reverse(route)))[0]["@graph"]
                types = [node["@type"] for node in graph]
                self.assertIn(schema_type, types)
                self.assertIn("BreadcrumbList", types)
                self.assertEqual(graph[0]["isPartOf"]["@id"], "https://cipdhelpforum.com/#website")

    def test_faq_page_marks_up_default_answers_with_live_pricing(self):
        from orders.models import PricingConfiguration

        pricing = PricingConfiguration.current()
        pricing.gbp_price_per_page = "13.50"
        pricing.save()

        response = self.client.get(reverse("faq"))
        faq_page = self._json_ld(response)[0]
        self.assertEqual(faq_page["@type"], "FAQPage")
        questions = {item["name"]: item["acceptedAnswer"]["text"] for item in faq_page["mainEntity"]}
        self.assertIn("How do I pay, and is payment secure?", questions)
        self.assertIn("\u00a313.50", questions["How is the price calculated?"])
        self.assertContains(response, "What happens if I close the checkout before paying?")

    def test_llms_txt_summarises_the_public_site(self):
        response = self.client.get(reverse("llms_txt"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        self.assertNotIn("X-Robots-Tag", response.headers)
        body = response.content.decode()
        self.assertTrue(body.startswith("# CIPD Help Forum"))
        self.assertIn("https://cipdhelpforum.com/faq/", body)
        self.assertIn("not affiliated", body)
        self.assertIn("llms.txt", self.client.get(reverse("robots")).content.decode())
