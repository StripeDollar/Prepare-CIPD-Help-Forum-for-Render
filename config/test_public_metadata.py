"""Regression tests for canonical public URLs and duplicate-content redirects."""

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Country, User
from catalog.models import CourseLevel, CourseUnit
from content.models import BlogPost, PortfolioItem, PublicationStatus


@override_settings(SECURE_SSL_REDIRECT=False, PUBLIC_SITE_URL="https://cipdhelpforum.com")
class PublicMetadataTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_superuser(
            email="metadata-author@example.test",
            password="Strong!Pass123",
            first_name="Metadata",
            last_name="Author",
            phone_number="+447700904001",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(
            provider="CIPD",
            level=3,
            title="Foundation people practice",
            description="CIPD Level 3 course information for people-practice learners.",
        )
        self.unit = CourseUnit.objects.create(
            course_level=self.level,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )
        self.post = BlogPost.objects.create(
            title="Preparing a CIPD assignment brief",
            slug="preparing-a-cipd-assignment-brief",
            excerpt="Practical guidance for preparing a clear CIPD assignment brief.",
            body="Useful article body.",
            status=PublicationStatus.PUBLISHED,
            author=self.author,
            course_level=self.level,
            unit=self.unit,
        )
        self.portfolio_item = PortfolioItem.objects.create(
            course_level=self.level,
            unit=self.unit,
            assignment_title="CIPD Level 3 anonymised portfolio example",
            description="A redacted CIPD Level 3 portfolio example for reference.",
            document="portfolio/cipd-level-3-example.pdf",
            status=PublicationStatus.PUBLISHED,
            created_by=self.author,
        )

    def assert_public_metadata(self, route_name, *, kwargs=None):
        path = reverse(route_name, kwargs=kwargs)
        response = self.client.get(path)

        self.assertEqual(response.status_code, 200, path)
        self.assertContains(
            response,
            f'<link rel="canonical" href="https://cipdhelpforum.com{path}">',
            html=True,
        )
        self.assertContains(response, '<meta name="description" content=')
        return response

    def test_public_pages_expose_configured_canonicals_and_descriptions(self):
        static_routes = (
            "home",
            "about",
            "services",
            "contact",
            "privacy_policy",
            "terms_and_conditions",
            "refund_policy",
            "orders:quote",
            "cipd_assignment_support",
            "cmi_assignment_support",
            "cips_assignment_support",
            "what_we_do",
            "learning_centres",
            "cipd_assessment_units",
            "cmi_assessment_units",
            "cips_assignment_modules",
            "courses",
            "portfolio",
            "reviews",
            "blog",
            "faq",
        )

        for route_name in static_routes:
            with self.subTest(route=route_name):
                self.assert_public_metadata(route_name)

        self.assert_public_metadata("catalog:provider", kwargs={"provider": "cipd"})
        self.assert_public_metadata(
            "catalog:level_detail",
            kwargs={"provider": "cipd", "number": self.level.level},
        )
        self.assert_public_metadata("blog_detail", kwargs={"slug": self.post.slug})
        self.assert_public_metadata("portfolio_detail", kwargs={"pk": self.portfolio_item.pk})

    def test_legacy_content_urls_permanently_redirect_to_public_canonicals(self):
        redirects = (
            (reverse("content:portfolio_list"), reverse("portfolio")),
            (
                reverse("content:portfolio_detail", kwargs={"pk": self.portfolio_item.pk}),
                reverse("portfolio_detail", kwargs={"pk": self.portfolio_item.pk}),
            ),
            (reverse("content:blog_list"), reverse("blog")),
            (
                reverse("content:blog_detail", kwargs={"slug": self.post.slug}),
                reverse("blog_detail", kwargs={"slug": self.post.slug}),
            ),
            (reverse("content:review_list"), reverse("reviews")),
            (reverse("content:faq_list"), reverse("faq")),
        )

        for legacy_path, canonical_path in redirects:
            with self.subTest(legacy_path=legacy_path):
                response = self.client.get(legacy_path)
                self.assertEqual(response.status_code, 301)
                self.assertEqual(response["Location"], canonical_path)
