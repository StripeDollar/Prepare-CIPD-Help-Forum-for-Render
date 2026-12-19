from datetime import datetime, timedelta
from io import BytesIO
from tempfile import TemporaryDirectory

import pymupdf
from docx import Document
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from communications.models import AppNotification
from orders.models import Order

from .context_processors import site_context
from .models import BlogPost, FAQ, PortfolioItem, PublicationStatus, Review, SiteSettings, WriterFeedback, sentence_case


def make_pdf_upload(name="sample.pdf", text="Published document preview"):
    """Return a small, structurally valid PDF for document preview tests."""
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    payload = document.tobytes()
    document.close()
    return SimpleUploadedFile(name, payload, content_type="application/pdf")


def make_docx_upload(name="sample.docx", text="Published document preview"):
    """Return a valid DOCX file for public blog document preview tests."""
    document = Document()
    document.add_paragraph(text)
    buffer = BytesIO()
    document.save(buffer)
    return SimpleUploadedFile(
        name,
        buffer.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    )


@override_settings(SECURE_SSL_REDIRECT=False)
class PublicDocumentPreviewTests(TestCase):
    """Regression coverage for the image-only public document viewers."""

    def setUp(self):
        self.temporary_media = TemporaryDirectory()
        self.settings_override = self.settings(MEDIA_ROOT=self.temporary_media.name)
        self.settings_override.enable()
        self.addCleanup(self.temporary_media.cleanup)
        self.addCleanup(self.settings_override.disable)

        self.admin = User.objects.create_superuser(
            email="preview-admin@example.test",
            password="Strong!Pass123",
            first_name="Preview",
            last_name="Admin",
            phone_number="+447700900090",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(
            course_level=self.level,
            code="3CO01",
            name="Business context",
        )

    def create_portfolio(self, status=PublicationStatus.PUBLISHED, title="Preview sample"):
        return PortfolioItem.objects.create(
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            description="An anonymised example for the public viewer.",
            document=make_pdf_upload(f"{title.lower().replace(' ', '-')}.pdf"),
            status=status,
            created_by=self.admin,
        )

    def create_blog(self, slug, document):
        return BlogPost.objects.create(
            title=f"{slug.replace('-', ' ').title()} preview",
            slug=slug,
            body="Published guidance for the image-only document viewer.",
            author=self.admin,
            status=PublicationStatus.PUBLISHED,
            document=document,
        )

    def assert_public_preview_image(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertEqual(response["Cache-Control"], "public, max-age=600")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("noindex", response["X-Robots-Tag"])
        return response

    def test_published_portfolio_exposes_webp_preview_not_source_document(self):
        item = self.create_portfolio()
        preview_url = reverse(
            "portfolio_preview_image", kwargs={"pk": item.pk, "page": 1}
        )
        response = self.assert_public_preview_image(preview_url)
        self.assertGreater(len(response.content), 0)

        page_response = self.client.get(reverse("portfolio_detail", kwargs={"pk": item.pk}))
        self.assertContains(page_response, preview_url)
        self.assertNotContains(
            page_response,
            reverse("content:portfolio_document", kwargs={"pk": item.pk}),
        )

    def test_raw_portfolio_source_is_not_available_to_visitors(self):
        item = self.create_portfolio()
        response = self.client.get(
            reverse("content:portfolio_document", kwargs={"pk": item.pk})
        )
        self.assertEqual(response.status_code, 404)

    def test_draft_and_archived_portfolio_previews_are_not_public(self):
        for status, title in (
            (PublicationStatus.DRAFT, "Draft preview"),
            (PublicationStatus.ARCHIVED, "Archived preview"),
        ):
            item = self.create_portfolio(status=status, title=title)
            response = self.client.get(
                reverse(
                    "portfolio_preview_image", kwargs={"pk": item.pk, "page": 1}
                )
            )
            self.assertEqual(response.status_code, 404)

    def test_published_blog_pdf_document_has_a_webp_preview(self):
        post = self.create_blog("published-pdf-preview", make_pdf_upload("post.pdf"))
        preview_url = reverse(
            "blog_preview_image", kwargs={"slug": post.slug, "page": 1}
        )
        self.assert_public_preview_image(preview_url)

        page_response = self.client.get(reverse("blog_detail", kwargs={"slug": post.slug}))
        self.assertContains(page_response, preview_url)

    def test_published_blog_docx_document_has_a_webp_preview(self):
        post = self.create_blog("published-docx-preview", make_docx_upload("post.docx"))
        preview_url = reverse(
            "blog_preview_image", kwargs={"slug": post.slug, "page": 1}
        )
        self.assert_public_preview_image(preview_url)

    def test_administrator_draft_blog_preview_is_not_cacheable(self):
        post = BlogPost.objects.create(
            title="Draft preview cache control",
            slug="draft-preview-cache-control",
            body="This is only available to administrators.",
            author=self.admin,
            status=PublicationStatus.DRAFT,
            document=make_pdf_upload("draft.pdf"),
        )
        self.client.force_login(self.admin)

        response = self.client.get(
            reverse("blog_preview_image", kwargs={"slug": post.slug, "page": 1})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_administrator_can_attach_a_docx_document_to_a_blog_post(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse("content:blog_create"),
            {
                "course_level": "",
                "unit": "",
                "manual_unit_code": "",
                "manual_unit_name": "",
                "title": "DOCX attachment guidance",
                "slug": "",
                "excerpt": "",
                "body": "A blog post with a DOCX image preview.",
                "document": make_docx_upload("guide.docx"),
                "status": PublicationStatus.DRAFT,
            },
        )

        self.assertEqual(response.status_code, 302)
        post = BlogPost.objects.get(title="DOCX attachment guidance")
        self.assertTrue(post.document.name.endswith("guide.docx"))

    def test_blog_rejects_an_unsupported_document_type(self):
        post = BlogPost(
            title="Unsupported document",
            slug="unsupported-document",
            body="This upload should be rejected.",
            author=self.admin,
            status=PublicationStatus.PUBLISHED,
            document=SimpleUploadedFile(
                "unsupported.txt", b"Not a permitted document", content_type="text/plain"
            ),
        )
        with self.assertRaises(ValidationError) as error:
            post.full_clean()
        self.assertIn("document", getattr(error.exception, "message_dict", {}))


@override_settings(SECURE_SSL_REDIRECT=False)
class ContentManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email="admin@example.test",
            password="Strong!Pass123",
            first_name="Admin",
            last_name="User",
            phone_number="+447700900001",
            country=Country.UNITED_KINGDOM,
        )
        self.client_user = User.objects.create_user(
            email="client@example.test",
            password="Strong!Pass123",
            first_name="Client",
            last_name="User",
            phone_number="+447700900002",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="3CO01", name="Business context")

    def test_non_admin_cannot_access_content_management(self):
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("content:admin_portfolio_list"))

        self.assertEqual(response.status_code, 403)

    def test_admin_can_create_publish_edit_and_delete_portfolio_item(self):
        self.client.force_login(self.admin)
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("content:portfolio_create"),
                {
                    "course_level": self.level.pk,
                    "unit": self.unit.pk,
                    "assignment_title": "Redacted sample",
                    "description": "A redacted course sample.",
                    "document": make_pdf_upload("sample.pdf", "Redacted sample"),
                    "status": PublicationStatus.DRAFT,
                    "sort_order": 2,
                },
            )
            self.assertEqual(response.status_code, 302)
            item = PortfolioItem.objects.get(assignment_title="Redacted sample")

            response = self.client.post(reverse("content:admin_portfolio_publish", args=[item.pk]))
            self.assertEqual(response.status_code, 302)
            item.refresh_from_db()
            self.assertEqual(item.status, PublicationStatus.PUBLISHED)

            response = self.client.post(
                reverse("content:admin_portfolio_edit", args=[item.pk]),
                {
                    "course_level": self.level.pk,
                    "unit": self.unit.pk,
                    "assignment_title": "Updated sample",
                    "description": "An updated redacted course sample.",
                    "status": PublicationStatus.PUBLISHED,
                    "sort_order": 1,
                },
            )
            self.assertEqual(response.status_code, 302)
            item.refresh_from_db()
            self.assertEqual(item.assignment_title, "Updated sample")

            response = self.client.post(reverse("content:admin_portfolio_delete", args=[item.pk]))
            self.assertEqual(response.status_code, 302)
            self.assertFalse(PortfolioItem.objects.filter(pk=item.pk).exists())

    def test_content_course_picker_filters_curated_units_and_persists_manual_units(self):
        level_five = CourseLevel.objects.create(provider="CIPD", level=5)
        level_cmi = CourseLevel.objects.create(provider="CMI", level=5)
        level_cips = CourseLevel.objects.create(provider="CIPS", level=4)
        unit_five = CourseUnit.objects.create(course_level=level_five, code="5CO01", name="Organisational performance")
        self.client.force_login(self.admin)

        response = self.client.get(reverse("content:blog_create"))
        self.assertContains(response, "data-course-unit-picker")
        picker_units = response.context["form"].course_unit_picker_data["units"]
        self.assertEqual(
            {entry["course_level_id"] for entry in picker_units if entry["code"] == "3CO01"},
            {str(self.level.pk)},
        )
        self.assertEqual(
            {entry["course_level_id"] for entry in picker_units if entry["code"] == "5CO01"},
            {str(level_five.pk)},
        )

        response = self.client.post(
            reverse("content:blog_create"),
            {
                "course_level": self.level.pk,
                "unit": "",
                "manual_unit_code": "3co99",
                "manual_unit_name": "People practice extension",
                "title": "Manual CIPD unit guidance",
                "slug": "",
                "excerpt": "",
                "body": "Guidance for a manually entered CIPD unit.",
                "status": PublicationStatus.DRAFT,
            },
        )
        self.assertEqual(response.status_code, 302)
        post = BlogPost.objects.get(title="Manual CIPD unit guidance")
        self.assertIsNone(post.unit)
        self.assertEqual(post.manual_unit_code, "3CO99")
        self.assertEqual(post.manual_unit_name, "People practice extension")

        response = self.client.post(
            reverse("content:blog_create"),
            {
                "course_level": level_cips.pk,
                "unit": "",
                "manual_unit_code": "L4M1",
                "manual_unit_name": "Procurement and supply operations",
                "title": "Manual CIPS unit guidance",
                "slug": "",
                "excerpt": "",
                "body": "Guidance for a manually entered CIPS unit.",
                "status": PublicationStatus.DRAFT,
            },
        )
        self.assertEqual(response.status_code, 302)
        cips_post = BlogPost.objects.get(title="Manual CIPS unit guidance")
        self.assertIsNone(cips_post.unit)
        self.assertEqual(cips_post.manual_unit_name, "Procurement and supply operations")

        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("content:portfolio_create"),
                {
                    "course_level": level_cmi.pk,
                    "unit": "",
                    "manual_unit_code": "M5A",
                    "manual_unit_name": "Management and leadership practice",
                    "assignment_title": "Manual CMI sample",
                    "description": "A manually categorised portfolio sample.",
                    "document": make_pdf_upload("manual-cmi.pdf", "Manual CMI sample"),
                    "status": PublicationStatus.DRAFT,
                    "sort_order": 1,
                },
            )
        self.assertEqual(response.status_code, 302)
        item = PortfolioItem.objects.get(assignment_title="Manual CMI sample")
        self.assertIsNone(item.unit)
        self.assertEqual(item.unit_display, "M5A - Management and leadership practice")

        response = self.client.post(
            reverse("content:blog_create"),
            {
                "course_level": level_five.pk,
                "unit": self.unit.pk,
                "manual_unit_code": "",
                "manual_unit_name": "",
                "title": "Mismatched unit guidance",
                "slug": "",
                "excerpt": "",
                "body": "This selection must not be accepted.",
                "status": PublicationStatus.DRAFT,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose a unit from the selected course level.")

    def test_admin_can_manage_blog_review_faq_and_site_copy(self):
        self.client.force_login(self.admin)
        post = BlogPost.objects.create(
            title="CIPD study guide",
            slug="cipd-study-guide",
            body="A helpful guide.",
            status=PublicationStatus.DRAFT,
            author=self.admin,
            course_level=self.level,
            unit=self.unit,
        )
        review = Review.objects.create(country=Country.UNITED_KINGDOM, rating=5, body="Clear and helpful.")
        faq = FAQ.objects.create(question="How does it work?", answer="Start with a quote.", is_published=False)

        response = self.client.post(reverse("content:admin_blog_publish", args=[post.slug]))
        self.assertEqual(response.status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.status, PublicationStatus.PUBLISHED)

        response = self.client.post(reverse("content:admin_review_approve", args=[review.pk]))
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("content:admin_review_feature", args=[review.pk]))
        self.assertEqual(response.status_code, 302)
        review.refresh_from_db()
        self.assertEqual(review.status, Review.Status.APPROVED)
        self.assertTrue(review.featured)

        response = self.client.post(reverse("content:admin_faq_publish", args=[faq.pk]))
        self.assertEqual(response.status_code, 302)
        faq.refresh_from_db()
        self.assertTrue(faq.is_published)

        response = self.client.post(
            reverse("content:site_settings"),
            {
                "business_name": "CIPD Help Forum",
                "homepage_hero_title": "Custom home title",
                "homepage_hero_copy": "Custom home copy.",
                "services_intro_title": "Custom services title",
                "services_intro_copy": "Custom services copy.",
                "contact_email": "support@example.test",
                "phone_number": "+447700900003",
                "whatsapp_number": "+447700900003",
                "facebook_url": "https://facebook.example.test/cipd",
                "linkedin_url": "https://linkedin.example.test/company/cipd",
                "x_url": "https://x.example.test/cipd",
            },
        )
        self.assertEqual(response.status_code, 302)
        settings = SiteSettings.current()
        self.assertEqual(settings.homepage_hero_title, "Custom home title")
        self.assertEqual(settings.x_url, "https://x.example.test/cipd")

        self.client.logout()
        self.assertContains(self.client.get(reverse("home")), "Custom home title")
        self.assertContains(self.client.get(reverse("services")), "Custom services title")
        self.assertContains(self.client.get(reverse("portfolio")), "https://x.example.test/cipd")


@override_settings(SECURE_SSL_REDIRECT=False)
class PortfolioPublicAccessTests(TestCase):
    def setUp(self):
        self.media_root = TemporaryDirectory()
        self.media_override = override_settings(MEDIA_ROOT=self.media_root.name)
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(self.media_root.cleanup)

        self.admin = User.objects.create_superuser(
            email="portfolio-admin@example.test",
            password="Strong!Pass123",
            first_name="Portfolio",
            last_name="Admin",
            phone_number="+447700900020",
            country=Country.UNITED_KINGDOM,
        )
        self.visitor = User.objects.create_user(
            email="portfolio-visitor@example.test",
            password="Strong!Pass123",
            first_name="Portfolio",
            last_name="Visitor",
            phone_number="+447700900021",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="3CO01", name="Business context")

    def create_portfolio_item(self, *, title, status=PublicationStatus.PUBLISHED):
        return PortfolioItem.objects.create(
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            description=f"Public description for {title}.",
            document=make_pdf_upload("sample.pdf", f"Portfolio preview for {title}"),
            status=status,
            created_by=self.admin,
        )

    def test_visitor_can_list_open_and_preview_a_published_portfolio_item(self):
        item = self.create_portfolio_item(title="Published portfolio example")

        list_response = self.client.get(reverse("portfolio"))
        detail_response = self.client.get(reverse("portfolio_detail", args=[item.pk]))
        preview_response = self.client.get(
            reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1})
        )
        source_response = self.client.get(reverse("content:portfolio_document", args=[item.pk]))

        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, item.assignment_title)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, item.assignment_title)
        self.assertContains(detail_response, item.description)
        self.assertContains(
            detail_response,
            reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1}),
        )
        self.assertNotContains(detail_response, reverse("content:portfolio_document", args=[item.pk]))
        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(preview_response["Content-Type"], "image/webp")
        self.assertEqual(preview_response["Content-Disposition"], 'inline; filename="published-preview-page-1.webp"')
        self.assertEqual(preview_response["Cache-Control"], "public, max-age=600")
        self.assertEqual(preview_response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(preview_response["X-Robots-Tag"], "noindex, noarchive")
        self.assertEqual(source_response.status_code, 404)

    def test_draft_and_archived_portfolio_items_are_inaccessible_to_non_admins(self):
        private_items = [
            self.create_portfolio_item(title="Draft portfolio example", status=PublicationStatus.DRAFT),
            self.create_portfolio_item(title="Archived portfolio example", status=PublicationStatus.ARCHIVED),
        ]

        list_response = self.client.get(reverse("portfolio"))
        for item in private_items:
            with self.subTest(item=item.assignment_title, access="public list"):
                self.assertNotContains(list_response, item.assignment_title)

            for name, url in (
                ("detail", reverse("portfolio_detail", args=[item.pk])),
                ("preview", reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1})),
                ("document", reverse("content:portfolio_document", args=[item.pk])),
            ):
                with self.subTest(item=item.assignment_title, access=f"anonymous {name}"):
                    self.assertEqual(self.client.get(url).status_code, 404)

        self.client.force_login(self.visitor)
        for item in private_items:
            for name, url in (
                ("detail", reverse("portfolio_detail", args=[item.pk])),
                ("preview", reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1})),
                ("document", reverse("content:portfolio_document", args=[item.pk])),
            ):
                with self.subTest(item=item.assignment_title, access=f"visitor {name}"):
                    self.assertEqual(self.client.get(url).status_code, 404)

    def test_administrator_can_preview_a_draft_portfolio_item(self):
        item = self.create_portfolio_item(title="Draft administrator preview", status=PublicationStatus.DRAFT)
        self.client.force_login(self.admin)

        detail_response = self.client.get(reverse("portfolio_detail", args=[item.pk]))
        preview_response = self.client.get(
            reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1})
        )

        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, item.assignment_title)
        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(preview_response["Content-Type"], "image/webp")
        self.assertEqual(preview_response["Cache-Control"], "private, no-store")

    def test_missing_published_portfolio_document_returns_not_found(self):
        item = self.create_portfolio_item(title="Missing document example")
        item.document.storage.delete(item.document.name)

        response = self.client.get(
            reverse("portfolio_preview_image", kwargs={"pk": item.pk, "page": 1})
        )

        self.assertEqual(response.status_code, 404)


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientReviewWorkflowTests(TestCase):
    def setUp(self):
        self.client_user = self.create_client("review-client@example.test", "+447700903001")
        self.other_client = self.create_client("review-other@example.test", "+447700903002")
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="3CO01", name="Business context")
        self.completed_order = self.make_order(self.client_user, "Completed assignment", completed=True)
        self.incomplete_order = self.make_order(self.client_user, "Incomplete assignment", completed=False)
        self.other_completed_order = self.make_order(self.other_client, "Other completed assignment", completed=True)

    def create_client(self, email, phone_number):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Review",
            last_name="Client",
            phone_number=phone_number,
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )

    def make_order(self, client, title, *, completed):
        return Order.objects.create(
            client=client,
            course_level=self.level,
            unit=self.unit,
            assignment_title=title,
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID if completed else Order.PaymentStatus.PENDING,
            status=Order.Status.COMPLETED if completed else Order.Status.PAYMENT_PENDING,
            completed_at=timezone.now() if completed else None,
        )

    def test_client_can_submit_a_review_for_own_completed_order_only(self):
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse("content:submit_review", args=[self.completed_order.order_number]),
            {
                "rating": 5,
                "feedback_title": "Clear communication",
                "body": "Clear communication and timely delivery.",
                "anonymise_client": "on",
            },
        )

        self.assertRedirects(response, reverse("orders:detail", args=[self.completed_order.order_number]), fetch_redirect_response=False)
        review = Review.objects.get(order=self.completed_order)
        self.assertEqual(review.client, self.client_user)
        self.assertEqual(review.status, Review.Status.APPROVED)
        self.assertEqual(review.feedback_title, "Clear communication")
        self.assertTrue(review.anonymise_client)

        incomplete = self.client.get(reverse("content:submit_review", args=[self.incomplete_order.order_number]))
        other_client = self.client.get(reverse("content:submit_review", args=[self.other_completed_order.order_number]))
        self.assertEqual(incomplete.status_code, 404)
        self.assertEqual(other_client.status_code, 404)

    def test_opening_the_review_form_does_not_create_a_review(self):
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("content:submit_review", args=[self.completed_order.order_number]))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Review.objects.filter(order=self.completed_order).exists())

    def test_client_review_uses_five_clickable_stars_and_accepts_boundary_ratings(self):
        self.client.force_login(self.client_user)
        review_url = reverse("content:submit_review", args=[self.completed_order.order_number])

        response = self.client.get(review_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-star-rating")
        self.assertContains(response, "data-rating-value=", count=5)
        self.assertContains(response, 'type="hidden" name="rating"')

        response = self.client.post(
            review_url,
            {
                "rating": 1,
                "feedback_title": "Boundary rating",
                "body": "One star is a valid review rating.",
            },
        )
        self.assertRedirects(response, reverse("orders:detail", args=[self.completed_order.order_number]), fetch_redirect_response=False)
        self.assertEqual(Review.objects.get(order=self.completed_order).rating, 1)

        Review.objects.filter(order=self.completed_order).delete()
        response = self.client.post(
            review_url,
            {
                "rating": 5,
                "feedback_title": "Top boundary rating",
                "body": "Five stars is a valid review rating.",
            },
        )
        self.assertRedirects(response, reverse("orders:detail", args=[self.completed_order.order_number]), fetch_redirect_response=False)
        self.assertEqual(Review.objects.get(order=self.completed_order).rating, 5)

    def test_client_review_rejects_ratings_outside_one_to_five(self):
        self.client.force_login(self.client_user)
        review_url = reverse("content:submit_review", args=[self.completed_order.order_number])

        for rating in (0, 6):
            with self.subTest(rating=rating):
                response = self.client.post(
                    review_url,
                    {
                        "rating": rating,
                        "feedback_title": "Invalid rating",
                        "body": "This value must not be accepted.",
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertIn("rating", response.context["form"].errors)
                self.assertFalse(Review.objects.filter(order=self.completed_order).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class ReviewRatingConstraintTests(TestCase):
    def test_database_rejects_ratings_outside_one_to_five(self):
        for rating in (0, 6):
            with self.subTest(rating=rating):
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        Review.objects.create(
                            country=Country.UNITED_KINGDOM,
                            rating=rating,
                            body="Invalid stored rating.",
                        )


@override_settings(SECURE_SSL_REDIRECT=False)
class PublicContentTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_superuser(
            email="public-content-admin@example.test",
            password="Strong!Pass123",
            first_name="Public",
            last_name="Author",
            phone_number="+447700903003",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=3)

    def test_published_blog_posts_use_public_detail_links_and_no_placeholder_links(self):
        earlier = BlogPost.objects.create(
            title="Earlier guidance",
            slug="earlier-guidance",
            body="Earlier published article.",
            status=PublicationStatus.PUBLISHED,
            author=self.author,
            course_level=self.level,
            published_at=timezone.now() - timedelta(days=1),
        )
        latest = BlogPost.objects.create(
            title="Latest guidance",
            slug="latest-guidance",
            body="Latest published article.",
            status=PublicationStatus.PUBLISHED,
            author=self.author,
            course_level=self.level,
            published_at=timezone.now(),
        )
        BlogPost.objects.create(
            title="Draft guidance",
            slug="draft-guidance",
            body="This must stay private.",
            status=PublicationStatus.DRAFT,
            author=self.author,
        )

        response = self.client.get(reverse("blog"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["featured_post"], latest)
        self.assertEqual(list(response.context["posts"]), [earlier])
        self.assertContains(response, reverse("blog_detail", kwargs={"slug": latest.slug}))
        self.assertContains(response, reverse("blog_detail", kwargs={"slug": earlier.slug}))
        self.assertNotContains(response, "/content/blogs/")
        self.assertNotContains(response, "/blog/preparing-an-assignment-brief/")
        self.assertNotContains(response, "Draft guidance")

    def test_empty_blog_has_an_honest_empty_state_without_fake_detail_link(self):
        response = self.client.get(reverse("blog"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No Articles Published Yet")
        self.assertNotContains(response, "/blog/preparing-an-assignment-brief/")

    def test_published_blog_artwork_uses_a_controlled_public_endpoint(self):
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            post = BlogPost.objects.create(
                title="Artwork guidance",
                slug="artwork-guidance",
                body="Published guidance.",
                status=PublicationStatus.PUBLISHED,
                author=self.author,
                featured_image=SimpleUploadedFile("guide.png", b"image-bytes", content_type="image/png"),
            )

            response = self.client.get(reverse("blog"))
            image_response = self.client.get(reverse("blog_featured_image", kwargs={"slug": post.slug}))
            image_bytes = b"".join(image_response.streaming_content)

        self.assertContains(response, reverse("blog_featured_image", kwargs={"slug": post.slug}))
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_bytes, b"image-bytes")

    def test_public_review_context_uses_only_approved_reviews(self):
        featured = Review.objects.create(
            country=Country.UNITED_KINGDOM,
            rating=5,
            body="Approved featured review.",
            status=Review.Status.APPROVED,
            featured=True,
        )
        approved = Review.objects.create(
            country=Country.UNITED_KINGDOM,
            rating=3,
            body="Approved standard review.",
            status=Review.Status.APPROVED,
        )
        Review.objects.create(
            country=Country.UNITED_KINGDOM,
            rating=1,
            body="Pending review that must not be public.",
            status=Review.Status.PENDING,
            featured=True,
        )

        reviews_response = self.client.get(reverse("reviews"))
        home_response = self.client.get(reverse("home"))

        for response in (reviews_response, home_response):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["review_count"], 2)
            self.assertEqual(float(response.context["average_rating"]), 4.0)
            self.assertEqual(response.context["featured_reviews"], [featured])
            self.assertContains(response, featured.body)
            self.assertNotContains(response, "Pending review that must not be public.")
        self.assertContains(reviews_response, approved.body)

    def test_public_reviews_show_name_rating_title_feedback_country_flag_and_posted_date(self):
        learner = User.objects.create_user(
            email="public-reviewer@example.test",
            password="Strong!Pass123",
            first_name="Amina",
            last_name="Khan",
            phone_number="+447700903004",
            country=Country.UNITED_KINGDOM,
            role=UserRole.CLIENT,
            is_email_verified=True,
        )
        review = Review.objects.create(
            client=learner,
            country=Country.UNITED_KINGDOM,
            rating=4,
            feedback_title="Helpful guidance",
            body="The order process was clear and well organised.",
            status=Review.Status.APPROVED,
        )
        posted_at = timezone.make_aware(datetime(2026, 8, 29, 9, 30))
        Review.objects.filter(pk=review.pk).update(created_at=posted_at)
        review.refresh_from_db()

        for response in (self.client.get(reverse("reviews")), self.client.get(reverse("home"))):
            self.assertContains(response, learner.full_name)
            self.assertContains(response, review.feedback_title)
            self.assertContains(response, review.body)
            self.assertContains(response, review.get_country_display())
            self.assertContains(response, review.country_flag)
            self.assertContains(response, 'class="review-country__name"')
            self.assertContains(response, 'data-lucide="map-pin"')
            self.assertContains(response, 'class="review-country__date"')
            self.assertContains(response, "Posted 29 August 2026")
        self.assertContains(self.client.get(reverse("reviews")), 'class="stars__empty"', count=2)


@override_settings(SECURE_SSL_REDIRECT=False)
class TwoWayReviewWorkflowTests(TestCase):
    """Learner reviews publish at once and are permanent; writers rate back afterwards."""

    def setUp(self):
        cache.clear()
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(course_level=self.level, code="5CO01", name="Organisational performance")
        self.learner = self.make_user("learner@example.test", "+447700904001", UserRole.CLIENT)
        self.writer = self.make_user("writer@example.test", "+447700904002", UserRole.WRITER)
        self.other_writer = self.make_user("other-writer@example.test", "+447700904003", UserRole.WRITER)
        self.admin = self.make_user("admin@example.test", "+447700904004", UserRole.ADMIN)
        self.order = self.make_order()

    def make_user(self, email, phone_number, role):
        return User.objects.create_user(
            email=email,
            password="Strong!Pass123",
            first_name="Test",
            last_name=role.label,
            phone_number=phone_number,
            country=Country.UNITED_KINGDOM,
            role=role,
            is_email_verified=True,
            is_staff=role == UserRole.ADMIN,
        )

    def make_order(self, *, status=Order.Status.COMPLETED, writer=None):
        writer = writer or self.writer
        return Order.objects.create(
            client=self.learner,
            assigned_writer=writer,
            course_level=self.level,
            unit=self.unit,
            assignment_title="Performance report",
            assignment_description="A detailed assessment brief.",
            word_count=275,
            referencing_style="Harvard",
            deadline=timezone.now() + timedelta(days=5),
            payment_status=Order.PaymentStatus.PAID,
            status=status,
            completed_at=timezone.now() if status == Order.Status.COMPLETED else None,
        )

    def submit_review(self, order=None, rating=5):
        order = order or self.order
        self.client.force_login(self.learner)
        return self.client.post(
            reverse("content:submit_review", args=[order.order_number]),
            {"rating": rating, "feedback_title": "Excellent work", "body": "Clear, well referenced and on time."},
        )

    def test_learner_review_publishes_immediately_and_names_the_writer(self):
        response = self.submit_review()

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        review = Review.objects.get(order=self.order)
        self.assertEqual(review.status, Review.Status.APPROVED)
        self.assertEqual(review.writer, self.writer)
        self.client.logout()
        public = self.client.get(reverse("reviews"))
        self.assertContains(public, "Clear, well referenced and on time.")

    def test_review_goes_live_without_admin_approval_and_prompts_the_writer(self):
        mail.outbox.clear()
        self.submit_review(rating=4)
        review = Review.objects.get(order=self.order)
        self.assertEqual(review.status, Review.Status.APPROVED)
        self.assertEqual(Review._meta.get_field("status").default, Review.Status.APPROVED)

        rate_url = reverse("content:writer_feedback", args=[self.order.order_number])
        notice = AppNotification.objects.get(recipient=self.writer, kind=AppNotification.Kind.CLIENT_REVIEW)
        self.assertEqual(notice.link, rate_url)
        self.assertIn("rate the learner", notice.title)
        writer_mail = [m for m in mail.outbox if self.writer.email in m.to]
        self.assertEqual(len(writer_mail), 1)
        self.assertIn(rate_url, writer_mail[0].body)

        # The admin sidebar no longer asks for approval.
        self.client.force_login(self.admin)
        admin_page = self.client.get(reverse("dashboard:admin"))
        self.assertNotContains(admin_page, "awaiting approval")
        self.assertNotContains(admin_page, "Reviews to approve")

        # The writer sees a badge until they rate the learner; opening the page reads the notice.
        self.client.force_login(self.writer)
        dashboard = self.client.get(reverse("dashboard:writer"))
        self.assertEqual(dashboard.context["writer_nav"]["counts"]["to_rate"], 1)
        self.assertContains(dashboard, 'aria-label="Completed orders, 1 to rate the learner"')
        self.client.get(rate_url)
        notice.refresh_from_db()
        self.assertIsNotNone(notice.read_at)
        self.client.post(rate_url, {"rating": 5, "body": "Clear brief and quick replies."})
        self.assertEqual(self.client.get(reverse("dashboard:writer")).context["writer_nav"]["counts"]["to_rate"], 0)

    def test_learner_cannot_change_a_submitted_review(self):
        self.submit_review(rating=5)
        review_url = reverse("content:submit_review", args=[self.order.order_number])

        page = self.client.get(review_url)
        repeat = self.client.post(review_url, {"rating": 1, "feedback_title": "Changed", "body": "Trying to change it."})

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="rating"')
        self.assertRedirects(repeat, review_url, fetch_redirect_response=False)
        review = Review.objects.get(order=self.order)
        self.assertEqual(review.rating, 5)
        self.assertEqual(review.feedback_title, "Excellent work")
        self.assertEqual(Review.objects.filter(order=self.order).count(), 1)

    def test_review_is_kept_when_the_learner_later_asks_for_a_revision(self):
        self.submit_review(rating=4)
        Order.objects.filter(pk=self.order.pk).update(status=Order.Status.REVISION)

        self.client.post(
            reverse("content:submit_review", args=[self.order.order_number]),
            {"rating": 1, "feedback_title": "Changed", "body": "Trying to change it."},
        )

        review = Review.objects.get(order=self.order)
        self.assertEqual(review.rating, 4)
        review.full_clean()

    def test_writer_cannot_rate_the_learner_before_the_learner_review(self):
        self.client.force_login(self.writer)
        url = reverse("content:writer_feedback", args=[self.order.order_number])

        response = self.client.post(url, {"rating": 5, "body": "Great learner."})

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        self.assertFalse(WriterFeedback.objects.exists())

    def test_learner_review_notifies_the_writer_who_then_rates_the_learner_once(self):
        from communications.models import AppNotification

        self.submit_review()
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.writer, kind=AppNotification.Kind.CLIENT_REVIEW).exists()
        )

        self.client.force_login(self.writer)
        url = reverse("content:writer_feedback", args=[self.order.order_number])
        form_page = self.client.get(url)
        self.assertContains(form_page, "data-star-rating")
        response = self.client.post(url, {"rating": 4, "body": "Clear brief and quick replies."})

        self.assertRedirects(response, reverse("orders:detail", args=[self.order.order_number]), fetch_redirect_response=False)
        feedback = WriterFeedback.objects.get(order=self.order)
        self.assertEqual((feedback.writer, feedback.client, feedback.rating), (self.writer, self.learner, 4))
        self.assertTrue(
            AppNotification.objects.filter(recipient=self.learner, kind=AppNotification.Kind.WRITER_FEEDBACK).exists()
        )

        self.client.post(url, {"rating": 1, "body": "Changed my mind."})
        feedback.refresh_from_db()
        self.assertEqual(feedback.rating, 4)
        self.assertEqual(WriterFeedback.objects.count(), 1)

    def test_writer_feedback_is_private_to_the_order_and_admins(self):
        self.submit_review()
        WriterFeedback.objects.create(order=self.order, writer=self.writer, client=self.learner, rating=5, body="Private note for the learner.")

        self.client.logout()
        self.assertNotContains(self.client.get(reverse("reviews")), "Private note for the learner.")
        self.client.force_login(self.learner)
        self.assertContains(self.client.get(reverse("orders:detail", args=[self.order.order_number])), "Private note for the learner.")

    def test_only_the_delivering_writer_can_rate_the_learner(self):
        self.submit_review()
        self.client.force_login(self.other_writer)

        response = self.client.get(reverse("content:writer_feedback", args=[self.order.order_number]))

        self.assertEqual(response.status_code, 404)

    def test_admin_can_edit_and_remove_reviews_without_changing_the_order(self):
        self.submit_review(rating=5)
        review = Review.objects.get(order=self.order)
        self.client.force_login(self.admin)

        edit = self.client.post(
            reverse("content:admin_review_edit", args=[review.pk]),
            {
                "client_name": "Learner",
                "country": Country.UNITED_KINGDOM,
                "rating": 3,
                "feedback_title": "Edited by admin",
                "body": "Edited for a policy reason.",
                "status": Review.Status.APPROVED,
            },
        )
        self.assertEqual(edit.status_code, 302)
        review.refresh_from_db()
        self.assertEqual(review.rating, 3)

        self.client.post(reverse("content:admin_review_delete", args=[review.pk]))

        self.assertFalse(Review.objects.filter(pk=review.pk).exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)

    def test_learner_without_a_country_sees_a_form_error_not_a_server_error(self):
        User.objects.filter(pk=self.learner.pk).update(country="")

        response = self.submit_review()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Add your country in Profile settings")
        self.assertFalse(Review.objects.filter(order=self.order).exists())

    def test_completed_order_stays_completed_without_a_review(self):
        self.assertFalse(Review.objects.filter(order=self.order).exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.COMPLETED)


class WriterRatingTests(TestCase):
    def setUp(self):
        helper = TwoWayReviewWorkflowTests()
        helper.setUp()
        self.helper = helper

    def review(self, order, rating):
        return Review.objects.create(
            order=order, client=self.helper.learner, writer=self.helper.writer,
            country=Country.UNITED_KINGDOM, rating=rating, body="Review.", status=Review.Status.APPROVED,
        )

    def test_new_writer_has_no_rating_rather_than_zero(self):
        from .ratings import writer_rating

        rating = writer_rating(self.helper.writer)

        self.assertIsNone(rating.score)
        self.assertEqual(rating.display, "No rating yet")

    def test_five_stars_with_no_revisions_or_cancellations_is_one_hundred_percent(self):
        from .ratings import writer_rating

        self.review(self.helper.order, 5)

        self.assertEqual(writer_rating(self.helper.writer).score, 100)

    def test_revisions_cancellations_and_lower_stars_reduce_the_rating(self):
        from orders.models import RevisionRequest

        from .ratings import writer_rating

        second = self.helper.make_order()
        self.review(self.helper.order, 5)
        self.review(second, 4)
        RevisionRequest.objects.create(order=second, requested_by=self.helper.learner, details="Please expand section 2.")
        self.helper.make_order(status=Order.Status.CANCELLED)

        rating = writer_rating(self.helper.writer)

        # Satisfaction 4.5/5 = 90%; right first time 1/2 = 50%; completion 2/3 = 66.7%.
        self.assertEqual(rating.satisfaction_percent, 90)
        self.assertEqual(rating.first_time_percent, 50)
        self.assertEqual(rating.completion_percent, 67)
        self.assertEqual(rating.score, round(0.7 * 90 + 0.15 * 50 + 0.15 * (200 / 3)))

    def test_declined_revision_requests_do_not_count_against_the_writer(self):
        from orders.models import RevisionRequest

        from .ratings import writer_rating

        self.review(self.helper.order, 5)
        RevisionRequest.objects.create(
            order=self.helper.order, requested_by=self.helper.learner, details="Not needed.",
            status=RevisionRequest.Status.DECLINED,
        )

        self.assertEqual(writer_rating(self.helper.writer).score, 100)


@override_settings(SECURE_SSL_REDIRECT=False)
class PublishedContentHelpActionTests(TestCase):
    """Every published article and portfolio example offers Order Now and Contact for help."""

    def setUp(self):
        self.media_root = TemporaryDirectory()
        self.media_override = override_settings(MEDIA_ROOT=self.media_root.name)
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(self.media_root.cleanup)
        self.admin = User.objects.create_superuser(
            email="help-actions-admin@example.test",
            password="Strong!Pass123",
            first_name="Help",
            last_name="Admin",
            phone_number="+447700903101",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(
            course_level=self.level, code="5CO01", name="Organisational performance and culture in practice"
        )
        self.item = PortfolioItem.objects.create(
            course_level=self.level,
            unit=self.unit,
            assignment_title="Evidence-based practice report",
            description="An anonymised report example.",
            document=make_pdf_upload(),
            status=PublicationStatus.PUBLISHED,
            created_by=self.admin,
        )
        self.post = BlogPost.objects.create(
            course_level=self.level,
            unit=self.unit,
            title="Planning a Level 5 assignment",
            slug="planning-a-level-5-assignment",
            excerpt="Plan before you write.",
            body=" ".join(["word"] * 450),
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )

    def test_order_url_preselects_the_same_course_and_unit(self):
        url = self.item.similar_work_order_url()
        self.assertTrue(url.startswith(reverse("place_order") + "?"))
        for fragment in ("provider=CIPD", "level=5", "unit=5CO01", "unit_name=Organisational+performance"):
            self.assertIn(fragment, url)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "5CO01")

    def test_order_url_without_a_course_opens_the_plain_order_form(self):
        post = BlogPost.objects.create(
            title="General study tips",
            slug="general-study-tips",
            body="Plan your week.",
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        self.assertEqual(post.similar_work_order_url(), reverse("place_order"))

    def test_manual_unit_is_carried_into_the_order_url(self):
        cmi = CourseLevel.objects.create(provider="CMI", level=5)
        item = PortfolioItem.objects.create(
            course_level=cmi,
            manual_unit_code="CMI 501",
            manual_unit_name="Principles of management",
            assignment_title="Leadership reflection",
            description="Reflective account.",
            document=make_pdf_upload(),
            status=PublicationStatus.PUBLISHED,
            created_by=self.admin,
        )
        url = item.similar_work_order_url()
        self.assertIn("provider=CMI", url)
        self.assertIn("unit=CMI+501", url)
        self.assertIn("unit_name=Principles+of+management", url)

    def test_blog_detail_shows_both_actions_in_every_placement(self):
        response = self.client.get(reverse("blog_detail", kwargs={"slug": self.post.slug}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        order_url = self.post.similar_work_order_url().replace("&", "&amp;")
        self.assertEqual(html.count(order_url), 4)  # hero, aside, closing panel, phone bar
        self.assertEqual(html.count(self.post.help_contact_url()), 4)
        self.assertContains(response, "data-help-hero")
        self.assertContains(response, "data-help-panel")
        self.assertContains(response, "data-help-bar")
        self.assertContains(response, "Order Now")
        self.assertContains(response, "Contact for Help")
        self.assertContains(response, "2 min read")
        self.assertNotContains(response, 'href="#main-content">Course reference')

    def test_portfolio_detail_shows_both_actions_in_every_placement(self):
        response = self.client.get(reverse("portfolio_detail", kwargs={"pk": self.item.pk}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertEqual(html.count(self.item.similar_work_order_url().replace("&", "&amp;")), 4)
        self.assertEqual(html.count(self.item.help_contact_url()), 4)
        self.assertContains(response, "Get help with work like this")

    def test_list_pages_offer_order_similar_and_a_help_panel(self):
        for name in ("blog", "portfolio"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, 'class="card-order-link"')
                self.assertContains(response, "Get help with your own assignment")

    def test_contact_form_is_prefilled_from_a_published_item(self):
        response = self.client.get(self.post.help_contact_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="contact-topic"')
        self.assertContains(response, 'name="about" value="blog-planning-a-level-5-assignment"')
        self.assertContains(response, "Planning a Level 5 assignment")
        self.assertContains(response, "would like help with similar work")
        self.assertContains(response, '<option value="Quote question" selected>')

        response = self.client.get(self.item.help_contact_url())
        self.assertContains(response, "Evidence-based practice report")
        self.assertContains(response, "published example")

    def test_contact_prefill_ignores_unknown_and_unpublished_items(self):
        draft = BlogPost.objects.create(
            title="Draft guidance",
            slug="draft-guidance",
            body="Not yet public.",
            status=PublicationStatus.DRAFT,
            author=self.admin,
        )
        for about in ("blog-missing", draft.contact_reference(), "portfolio-abc", "orders-1", "<script>"):
            with self.subTest(about=about):
                response = self.client.get(reverse("contact"), {"about": about})
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'class="contact-topic"')
                self.assertNotContains(response, "Draft guidance")


class DocumentLabelTests(TestCase):
    def test_sentence_case_keeps_codes_and_acronyms(self):
        self.assertEqual(
            sentence_case("Professional Behaviours and Valuing People"),
            "Professional behaviours and valuing people",
        )
        self.assertEqual(sentence_case("Managing HR in Practice"), "Managing HR in practice")
        self.assertEqual(sentence_case("LEADING CHANGE"), "Leading change")
        self.assertEqual(sentence_case(""), "")


@override_settings(SECURE_SSL_REDIRECT=False)
class PublishedDocumentHeadingTests(TestCase):
    def setUp(self):
        self.media_root = TemporaryDirectory()
        self.media_override = override_settings(MEDIA_ROOT=self.media_root.name)
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(self.media_root.cleanup)
        self.admin = User.objects.create_superuser(
            email="document-label-admin@example.test",
            password="Strong!Pass123",
            first_name="Doc",
            last_name="Admin",
            phone_number="+447700903201",
            country=Country.UNITED_KINGDOM,
        )
        self.level = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(
            course_level=self.level, code="5CO03", name="Professional Behaviours and Valuing People"
        )

    def test_portfolio_document_heading_names_course_unit_code_and_unit_name(self):
        item = PortfolioItem.objects.create(
            course_level=self.level,
            unit=self.unit,
            assignment_title="Professional behaviours report",
            description="Example.",
            document=make_pdf_upload(),
            status=PublicationStatus.PUBLISHED,
            created_by=self.admin,
        )
        self.assertEqual(item.document_label(), "CIPD 5CO03 Professional behaviours and valuing people")
        response = self.client.get(reverse("portfolio_detail", kwargs={"pk": item.pk}))
        self.assertContains(
            response,
            '<h2 id="portfolio-document-heading" data-keep-case>CIPD 5CO03 Professional behaviours and valuing people</h2>',
            html=True,
        )
        self.assertContains(
            response,
            "Read the CIPD 5CO03 Professional behaviours and valuing people Document Below",
        )
        self.assertNotContains(response, "Read the published document")
        self.assertContains(
            response, "<span data-keep-case>Read CIPD 5CO03 Professional behaviours and valuing people</span>"
        )
        self.assertNotContains(response, "Read document <i")

    def test_blog_document_heading_uses_manual_unit_and_falls_back_without_a_course(self):
        post = BlogPost.objects.create(
            course_level=self.level,
            manual_unit_code="5CO03",
            manual_unit_name="Professional Behaviours and Valuing People",
            title="Valuing people",
            slug="valuing-people",
            body="Guidance.",
            document=make_pdf_upload(),
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        response = self.client.get(reverse("blog_detail", kwargs={"slug": post.slug}))
        self.assertContains(response, "CIPD 5CO03 Professional behaviours and valuing people</h2>")
        self.assertContains(response, "Read the CIPD 5CO03 Professional behaviours and valuing people Document Below")

        general = BlogPost.objects.create(
            title="General guidance",
            slug="general-guidance",
            body="Guidance.",
            document=make_pdf_upload(),
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        self.assertEqual(general.document_label(), "")
        response = self.client.get(reverse("blog_detail", kwargs={"slug": general.slug}))
        self.assertContains(response, ">Read the published document</h2>")
        self.assertContains(response, "Read the published document below")


@override_settings(SECURE_SSL_REDIRECT=False)
class LearningHubUnitExplorerTests(TestCase):
    """The Learning Hub lists every CIPD, CMI and CIPS unit and filters articles by unit."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            email="hub-admin@example.test",
            password="Strong!Pass123",
            first_name="Hub",
            last_name="Admin",
            phone_number="+447700903201",
            country=Country.UNITED_KINGDOM,
        )
        self.cipd5 = CourseLevel.objects.create(provider="CIPD", level=5)
        self.unit = CourseUnit.objects.create(
            course_level=self.cipd5, code="5CO03", name="Professional behaviours and valuing people"
        )
        self.cmi5 = CourseLevel.objects.create(provider="CMI", level=5)
        self.linked = BlogPost.objects.create(
            course_level=self.cipd5,
            unit=self.unit,
            title="Planning 5CO03",
            slug="planning-5co03",
            body="Plan your answer.",
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        self.manual = BlogPost.objects.create(
            course_level=self.cmi5,
            manual_unit_code="CMI 502",
            title="Leading teams in CMI 502",
            slug="leading-teams-cmi-502",
            body="Lead well.",
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        self.general = BlogPost.objects.create(
            title="Managing deadlines",
            slug="managing-deadlines",
            body="Plan your week.",
            status=PublicationStatus.PUBLISHED,
            author=self.admin,
        )
        self.draft = BlogPost.objects.create(
            course_level=self.cipd5,
            unit=self.unit,
            title="Draft 5CO03 notes",
            slug="draft-5co03-notes",
            body="Not ready.",
            status=PublicationStatus.DRAFT,
            author=self.admin,
        )

    def test_find_unit_matches_codes_case_and_space_insensitively(self):
        from .unit_explorer import find_unit

        guide, level, entry = find_unit("cipd", " 5co03 ")
        self.assertEqual((guide["provider"], level["level"], entry["code"]), ("CIPD", 5, "5CO03"))
        self.assertEqual(find_unit("CIPS", "L4M1")[2]["code"], "L4M1")
        self.assertIsNone(find_unit("CIPD", "L4M1"))
        self.assertIsNone(find_unit("", "5CO03"))
        self.assertIsNone(find_unit("CIPD", "X" * 40))

    def test_posts_for_unit_matches_linked_and_manual_unit_codes(self):
        from .unit_explorer import posts_for_unit

        published = BlogPost.objects.filter(status=PublicationStatus.PUBLISHED)
        self.assertEqual(list(posts_for_unit(published, "CIPD", "5CO03")), [self.linked])
        self.assertEqual(list(posts_for_unit(published, "CMI", "502")), [self.manual])
        self.assertFalse(posts_for_unit(published, "CMI", "5CO03").exists())

    def test_explorer_lists_every_unit_with_counts_and_selection(self):
        from config.qualification_guides import QUALIFICATION_GUIDES

        from .unit_explorer import VISIBLE_ROWS, article_counts, build_unit_explorer, find_unit

        published = BlogPost.objects.filter(status=PublicationStatus.PUBLISHED)
        courses = build_unit_explorer(counts=article_counts(published), selected=find_unit("CMI", "502"))
        self.assertEqual([course["provider"] for course in courses], ["CIPD", "CMI", "CIPS"])
        expected = {
            guide["provider"]: sum(len(level["entries"]) for level in guide["levels"])
            for guide in QUALIFICATION_GUIDES
        }
        for course in courses:
            self.assertEqual(course["total"], expected[course["provider"]])
            for level in course["levels"]:
                self.assertEqual(
                    [entry["is_extra"] for entry in level["entries"]],
                    [index >= VISIBLE_ROWS for index in range(level["count"])],
                )
        entries = {
            (course["provider"], entry["code"]): entry
            for course in courses
            for level in course["levels"]
            for entry in level["entries"]
        }
        self.assertEqual(entries[("CIPD", "5CO03")]["article_count"], 1)
        self.assertEqual(entries[("CMI", "502")]["article_count"], 1)
        self.assertTrue(entries[("CMI", "502")]["is_selected"])
        self.assertFalse(entries[("CIPD", "5CO03")]["is_selected"])
        by_provider = {course["provider"]: course for course in courses}
        self.assertEqual(by_provider["CMI"]["active_level"], 5)
        self.assertEqual(by_provider["CIPS"]["active_level"], 4)

    def test_learning_hub_shows_three_course_columns_with_unit_links(self):
        response = self.client.get(reverse("blog"))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("X-Robots-Tag", response.headers)
        for provider in ("cipd", "cmi", "cips"):
            self.assertContains(response, f"hub-course--{provider}")
        self.assertContains(response, 'href="/blog/?provider=CIPD&amp;unit=5CO03#articles"')
        self.assertContains(response, 'href="/blog/?provider=CIPS&amp;unit=L4M1#articles"')
        self.assertContains(response, "data-hub-search")
        self.assertContains(response, "Managing deadlines")
        self.assertNotContains(response, "Draft 5CO03 notes")

    def test_unit_filter_shows_only_that_units_articles_and_is_noindex(self):
        response = self.client.get(reverse("blog"), {"provider": "CIPD", "unit": "5CO03"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("X-Robots-Tag"), "noindex, follow")
        self.assertContains(response, "Planning 5CO03")
        self.assertNotContains(response, "Managing deadlines")
        self.assertNotContains(response, "Leading teams in CMI 502")
        self.assertNotContains(response, "Draft 5CO03 notes")
        self.assertContains(response, "hub-filter-heading")

    def test_unit_without_articles_offers_order_and_contact(self):
        response = self.client.get(reverse("blog"), {"provider": "CIPS", "unit": "L4M1"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "hub-unit-empty")
        self.assertContains(response, "/place-order/?provider=CIPS&amp;level=4&amp;unit=L4M1")
        self.assertContains(response, reverse("contact"))

    def test_unknown_unit_filter_is_ignored(self):
        for params in ({"provider": "CIPD", "unit": "NOPE"}, {"provider": "XYZ", "unit": "5CO03"}, {"unit": "5CO03"}):
            response = self.client.get(reverse("blog"), params)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "hub-filter-heading")
            self.assertContains(response, "Managing deadlines")
            self.assertContains(response, "Planning 5CO03")
