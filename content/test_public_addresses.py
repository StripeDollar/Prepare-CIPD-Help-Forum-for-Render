"""Numbered, unique, permanent web addresses for published articles and portfolio examples."""

from datetime import timedelta
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User
from catalog.models import CourseLevel, CourseUnit

from .forms import BlogPostForm
from .models import BlogPost, PortfolioItem, PublicationStatus, RetiredSlug
from .tests import make_pdf_upload

PUBLISHED = PublicationStatus.PUBLISHED


@override_settings(SECURE_SSL_REDIRECT=False)
class PublicAddressTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = self.settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.admin = User.objects.create_superuser(
            email="address-admin@example.test", password="Strong!Pass123", first_name="Address",
            last_name="Admin", phone_number="+447700900555", country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Organisational performance")

    def post(self, title="How to plan your assignment", status=PUBLISHED, **extra):
        return BlogPost.objects.create(
            title=title, body="Plan each section in turn.", status=status, author=self.admin,
            course_level=self.level, unit=self.unit, **extra,
        )

    def example(self, title="People practice report", status=PUBLISHED):
        return PortfolioItem.objects.create(
            course_level=self.level, unit=self.unit, assignment_title=title, description="An anonymised report.",
            document=make_pdf_upload(), status=status, created_by=self.admin,
        )

    # Numbering in posting order ------------------------------------------------------

    def test_articles_are_numbered_in_the_order_they_are_published(self):
        first, second, third = self.post(), self.post(), self.post()

        self.assertEqual([first.public_number, second.public_number, third.public_number], [1, 2, 3])
        self.assertEqual(first.get_absolute_url(), "/blog/1-cipd-5co01-how-to-plan-your-assignment/")
        self.assertEqual(second.get_absolute_url(), "/blog/2-cipd-5co01-how-to-plan-your-assignment/")
        self.assertEqual(third.get_absolute_url(), "/blog/3-cipd-5co01-how-to-plan-your-assignment/")

    def test_same_unit_posted_several_times_is_all_live_at_its_own_address(self):
        posts = [self.post() for _ in range(3)]
        examples = [self.example() for _ in range(3)]

        for item in posts + examples:
            response = self.client.get(item.get_absolute_url())
            self.assertEqual(response.status_code, 200, item.get_absolute_url())
            self.assertContains(response, f'<link rel="canonical" href="https://cipdhelpforum.com{item.get_absolute_url()}">')
        self.assertEqual(len({item.get_absolute_url() for item in posts + examples}), 6)
        listing = self.client.get(reverse("blog")).content.decode()
        portfolio = self.client.get(reverse("portfolio")).content.decode()
        for post in posts:
            self.assertIn(post.get_absolute_url(), listing)
        for example in examples:
            self.assertIn(example.get_absolute_url(), portfolio)

    def test_a_draft_gets_its_number_only_when_published(self):
        draft = self.post(title="Draft notes", status=PublicationStatus.DRAFT)
        live = self.post(title="Live article")
        self.assertIsNone(draft.public_number)
        self.assertEqual(live.public_number, 1)

        draft.status = PUBLISHED
        draft.save()

        self.assertEqual(draft.public_number, 2)
        self.assertEqual(draft.slug, "2-cipd-5co01-draft-notes")

    def test_numbered_address_is_persisted_when_publish_uses_update_fields(self):
        post = self.post(title="Draft article", status=PublicationStatus.DRAFT)
        example = self.example(title="Draft example", status=PublicationStatus.DRAFT)

        for item in (post, example):
            item.status = PUBLISHED
            item.published_at = timezone.now()
            item.save(update_fields=["status", "published_at", "updated_at"])
            item.refresh_from_db()

            self.assertEqual(item.public_number, 1)
            self.assertTrue(item.slug.startswith("1-"))
            self.assertEqual(self.client.get(item.get_absolute_url()).status_code, 200)

    def test_the_number_never_changes_when_archived_and_republished(self):
        post = self.post()
        self.post()
        url = post.get_absolute_url()

        post.status = PublicationStatus.ARCHIVED
        post.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        post.status = PUBLISHED
        post.save()

        self.assertEqual(post.public_number, 1)
        self.assertEqual(post.get_absolute_url(), url)

    def test_portfolio_has_its_own_numbering_and_readable_address(self):
        self.post()
        first, second = self.example(), self.example(title="Reflective account")

        self.assertEqual(first.get_absolute_url(), "/portfolio/1-cipd-5co01-people-practice-report/")
        self.assertEqual(second.get_absolute_url(), "/portfolio/2-cipd-5co01-reflective-account/")

    # Old and changed addresses keep working ---------------------------------------

    def test_old_numeric_portfolio_address_redirects_permanently(self):
        example = self.example()

        response = self.client.get(f"/portfolio/{example.pk}/")

        self.assertRedirects(response, example.get_absolute_url(), status_code=301)

    def test_changing_an_address_keeps_the_old_one_as_a_permanent_redirect(self):
        post = self.post()
        old_url = post.get_absolute_url()

        post.slug = "planning-guide-for-5co01"
        post.save()

        self.assertEqual(post.slug, "1-planning-guide-for-5co01")  # The number stays at the front.
        self.assertRedirects(self.client.get(old_url), post.get_absolute_url(), status_code=301)
        self.assertEqual(self.client.get(post.get_absolute_url()).status_code, 200)

    def test_an_old_address_is_never_given_to_a_new_post(self):
        post = self.post(title="Unique guide", status=PublicationStatus.DRAFT)
        old_slug = post.slug
        post.slug = "renamed-guide"
        post.save()

        form = BlogPostForm(
            data={"title": "Another", "slug": old_slug, "body": "Text", "status": PublicationStatus.DRAFT},
        )

        self.assertFalse(form.is_valid())
        self.assertIn("slug", form.errors)
        self.assertTrue(RetiredSlug.objects.filter(slug=old_slug, object_id=post.pk).exists())

    # Signals for search engines ----------------------------------------------------

    def test_repeated_titles_get_distinct_page_titles(self):
        first, second = self.post(), self.post()

        self.assertContains(self.client.get(first.get_absolute_url()), "<title>How to plan your assignment (CIPD 5CO01) | CIPD Help Forum</title>")
        self.assertContains(self.client.get(second.get_absolute_url()), "<title>How to plan your assignment (CIPD 5CO01) – 2 | CIPD Help Forum</title>")

    def test_each_piece_links_to_the_others_on_its_unit_in_order(self):
        first, second, third = self.post(), self.post(), self.post()
        example = self.example()

        response = self.client.get(second.get_absolute_url())

        self.assertContains(response, "This is number 2 of 3 published on this unit.")
        page = response.content.decode()
        self.assertLess(page.index(first.get_absolute_url()), page.index(third.get_absolute_url()))
        self.assertIn(example.get_absolute_url(), page)
        self.assertContains(self.client.get(example.get_absolute_url()), third.get_absolute_url())

    def test_sitemap_lists_every_published_repeat(self):
        posts = [self.post(), self.post()]
        examples = [self.example(), self.example()]
        self.post(title="Hidden draft", status=PublicationStatus.DRAFT)

        document = ElementTree.fromstring(self.client.get(reverse("sitemap")).content)
        locations = {element.text for element in document.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")}

        for item in posts + examples:
            self.assertIn(f"https://cipdhelpforum.com{item.get_absolute_url()}", locations)
        self.assertFalse(any("hidden-draft" in location for location in locations))
