from datetime import datetime, timedelta
from tempfile import TemporaryDirectory

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User, UserRole
from catalog.models import CourseLevel, CourseUnit
from orders.models import Order

from .models import BlogPost, FAQ, PortfolioItem, PublicationStatus, Review, SiteSettings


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
                    "document": SimpleUploadedFile("sample.pdf", b"%PDF-1.4", content_type="application/pdf"),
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
                    "document": SimpleUploadedFile("manual-cmi.pdf", b"%PDF-1.4", content_type="application/pdf"),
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
            document=SimpleUploadedFile("sample.pdf", b"%PDF-1.7\nportfolio preview", content_type="application/pdf"),
            status=status,
            created_by=self.admin,
        )

    def test_visitor_can_list_open_and_preview_a_published_portfolio_item(self):
        item = self.create_portfolio_item(title="Published portfolio example")

        list_response = self.client.get(reverse("portfolio"))
        detail_response = self.client.get(reverse("portfolio_detail", args=[item.pk]))
        document_response = self.client.get(reverse("content:portfolio_document", args=[item.pk]))

        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, item.assignment_title)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, item.assignment_title)
        self.assertContains(detail_response, item.description)
        self.assertEqual(document_response.status_code, 200)
        self.assertEqual(document_response["Content-Type"], "application/pdf")
        self.assertEqual(document_response["Content-Disposition"], 'inline; filename="portfolio-preview.pdf"')
        self.assertEqual(document_response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(document_response["X-Robots-Tag"], "noindex, noarchive")
        self.assertEqual(b"".join(document_response.streaming_content), b"%PDF-1.7\nportfolio preview")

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
                ("document", reverse("content:portfolio_document", args=[item.pk])),
            ):
                with self.subTest(item=item.assignment_title, access=f"anonymous {name}"):
                    self.assertEqual(self.client.get(url).status_code, 404)

        self.client.force_login(self.visitor)
        for item in private_items:
            for name, url in (
                ("detail", reverse("portfolio_detail", args=[item.pk])),
                ("document", reverse("content:portfolio_document", args=[item.pk])),
            ):
                with self.subTest(item=item.assignment_title, access=f"visitor {name}"):
                    self.assertEqual(self.client.get(url).status_code, 404)

    def test_administrator_can_preview_a_draft_portfolio_item(self):
        item = self.create_portfolio_item(title="Draft administrator preview", status=PublicationStatus.DRAFT)
        self.client.force_login(self.admin)

        detail_response = self.client.get(reverse("portfolio_detail", args=[item.pk]))
        document_response = self.client.get(reverse("content:portfolio_document", args=[item.pk]))

        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, item.assignment_title)
        self.assertEqual(document_response.status_code, 200)
        self.assertEqual(b"".join(document_response.streaming_content), b"%PDF-1.7\nportfolio preview")

    def test_missing_published_portfolio_document_returns_not_found(self):
        item = self.create_portfolio_item(title="Missing document example")
        item.document.storage.delete(item.document.name)

        response = self.client.get(reverse("content:portfolio_document", args=[item.pk]))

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
        self.assertEqual(review.status, Review.Status.PENDING)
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

        response = self.client.post(
            review_url,
            {
                "rating": 5,
                "feedback_title": "Updated boundary rating",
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
        self.assertContains(response, "No articles published yet")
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
