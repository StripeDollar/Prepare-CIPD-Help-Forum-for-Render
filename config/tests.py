import json
import re
import xml.etree.ElementTree as ElementTree
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Country, User
from communications.models import ContactRequest
from communications.models import QuoteRequest
from catalog.models import CourseLevel, CourseUnit
from config.environment import database_settings_from_environment, media_root_from_environment
from config.learning_centres import CENTRES, provider_directory
from config.qualification_guides import QUALIFICATION_GUIDES
from content.models import BlogPost, PortfolioItem, PublicationStatus
from orders.models import PUBLIC_ORDER_UPLOAD_SESSION_KEY, PublicOrderUpload, PublicOrderUploadBatch


class DeploymentConfigurationTests(SimpleTestCase):
    def test_database_url_overrides_split_database_settings(self):
        configuration = database_settings_from_environment(
            {
                "DATABASE_URL": "postgresql://writer%40user:pass%2Fword@db.internal:5432/cipd?sslmode=require",
                "DB_CONN_MAX_AGE": "120",
            },
            {"ENGINE": "django.db.backends.sqlite3", "NAME": "ignored.sqlite3"},
        )

        self.assertEqual(configuration["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(configuration["NAME"], "cipd")
        self.assertEqual(configuration["USER"], "writer@user")
        self.assertEqual(configuration["PASSWORD"], "pass/word")
        self.assertEqual(configuration["HOST"], "db.internal")
        self.assertEqual(configuration["PORT"], "5432")
        self.assertEqual(configuration["OPTIONS"], {"sslmode": "require"})
        self.assertEqual(configuration["CONN_MAX_AGE"], 120)

    def test_database_helper_keeps_local_fallback_without_database_url(self):
        fallback = {"ENGINE": "django.db.backends.sqlite3", "NAME": "local.sqlite3"}

        configuration = database_settings_from_environment({}, fallback)

        self.assertEqual(configuration, fallback)
        self.assertIsNot(configuration, fallback)
        self.assertEqual(media_root_from_environment({}, Path("project")), Path("project") / "media")
        self.assertEqual(media_root_from_environment({"DJANGO_MEDIA_ROOT": ""}, Path("project")), Path("project") / "media")

    def test_vps_compose_keeps_database_and_media_private_and_persistent(self):
        project_root = Path(__file__).resolve().parent.parent
        compose = (project_root / "docker-compose.yml").read_text(encoding="utf-8")
        caddyfile = (project_root / "deploy" / "Caddyfile").read_text(encoding="utf-8")

        self.assertIn("postgres:18-alpine", compose)
        self.assertIn("postgres_data:/var/lib/postgresql", compose)
        self.assertIn("media_data:/app/media", compose)
        self.assertIn('"443:443"', compose)
        self.assertNotIn('"5432:5432"', compose)
        self.assertNotIn('"8000:8000"', compose)
        self.assertIn("reverse_proxy web:8000", caddyfile)

    def test_docker_image_collects_static_files_and_repairs_media_ownership_at_runtime(self):
        project_root = Path(__file__).resolve().parent.parent
        dockerfile = (project_root / "Dockerfile").read_text(encoding="utf-8")
        entrypoint = (project_root / "scripts" / "docker-entrypoint.sh").read_text(encoding="utf-8")

        self.assertIn('ENTRYPOINT ["/usr/local/bin/docker-entrypoint"]', dockerfile)
        self.assertIn("EXPOSE 8000", dockerfile)
        self.assertIn("python manage.py collectstatic --noinput", (project_root / "scripts" / "start-web.sh").read_text(encoding="utf-8"))
        self.assertIn('media_root="${DJANGO_MEDIA_ROOT:-/app/media}"', entrypoint)
        self.assertIn('static_root="/app/staticfiles"', entrypoint)
        self.assertIn('chown app:app "$media_root" "$static_root"', entrypoint)
        self.assertIn('exec gosu app "$@"', entrypoint)


@override_settings(SECURE_SSL_REDIRECT=False)
class PublicWorkflowTests(TestCase):
    def test_health_check_is_public_and_dependency_free(self):
        response = self.client.get(reverse("healthz"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")

    def test_public_order_brief_is_saved_before_account_choice(self):
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(
            course_level=level,
            code="5CO01",
            name="Organisational performance and culture in practice",
        )
        response = self.client.post(
            reverse("place_order"),
            {
                "course_type": "CIPD",
                "course_level": level.pk,
                "unit": unit.pk,
                "manual_unit_code": "",
                "manual_unit_name": "",
                "assignment_title": "People practice assessment",
                "assignment_description": "A detailed assessment brief.",
                "word_count": "1500",
                "deadline": "2030-01-10",
                "referencing_style": "Harvard",
                "priority": "standard",
                "terms_accepted": "on",
            },
        )

        expected_url = f"{reverse('register')}?next={reverse('orders:create')}"
        self.assertRedirects(response, expected_url, fetch_redirect_response=False)
        draft = self.client.session["pending_order_draft"]
        self.assertEqual(draft["assignment_title"], "People practice assessment")
        self.assertEqual(draft["word_count"], "1500")
        self.assertEqual(draft["course_level"], str(level.pk))
        self.assertEqual(draft["unit"], str(unit.pk))

        choice_response = self.client.get(expected_url)
        login_url = f"{reverse('login')}?{urlencode({'next': reverse('orders:create')})}"
        client_registration_url = f"{reverse('accounts:register_client')}?{urlencode({'next': reverse('orders:create')})}"
        self.assertContains(choice_response, "Continue with your learner account")
        self.assertContains(choice_response, "Log in and continue")
        self.assertContains(choice_response, f'href="{login_url}"')
        self.assertContains(choice_response, f'href="{client_registration_url}"')

    def test_public_order_page_prefills_a_guide_selection_when_the_level_exists(self):
        level = CourseLevel.objects.create(provider="CIPS", level=4)

        response = self.client.get(
            reverse("place_order"),
            {
                "provider": "CIPS",
                "level": "4",
                "unit": "L4M1",
                "unit_name": "Scope and Influence of Procurement and Supply",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<option value="CIPS" selected>CIPS</option>')
        self.assertContains(response, f'value="{level.pk}" data-provider="CIPS" selected')
        self.assertContains(response, 'value="Scope and Influence of Procurement and Supply"')
        self.assertContains(response, 'value="L4M1"')

    def test_public_order_stages_multiple_files_before_account_creation(self):
        level = CourseLevel.objects.create(provider="CIPD", level=5)
        unit = CourseUnit.objects.create(
            course_level=level,
            code="5CO01",
            name="Organisational performance and culture in practice",
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("place_order"),
                {
                    "course_type": "CIPD",
                    "course_level": level.pk,
                    "unit": unit.pk,
                    "manual_unit_code": "",
                    "manual_unit_name": "",
                    "assignment_title": "Public file brief",
                    "assignment_description": "A detailed assessment brief with supporting files.",
                    "word_count": "1500",
                    "deadline": "2030-01-10T12:00",
                    "referencing_style": "Harvard",
                    "priority": "standard",
                    "terms_accepted": "on",
                    "attachments": [
                        SimpleUploadedFile("brief.pages", b"pages document", content_type="application/octet-stream"),
                        SimpleUploadedFile("evidence.pdf", b"%PDF-1.4 evidence", content_type="application/pdf"),
                    ],
                },
            )

            expected_url = f"{reverse('register')}?next={reverse('orders:create')}"
            self.assertRedirects(response, expected_url, fetch_redirect_response=False)
            token = self.client.session[PUBLIC_ORDER_UPLOAD_SESSION_KEY]
            batch = PublicOrderUploadBatch.objects.get(token=token)
            self.assertEqual(PublicOrderUpload.objects.filter(batch=batch).count(), 2)
            self.assertEqual(
                set(batch.uploads.values_list("original_filename", flat=True)),
                {"brief.pages", "evidence.pdf"},
            )
            stored_files = [path for path in Path(media_root).rglob("*") if path.is_file()]

        self.assertEqual(len(stored_files), 2)

    def test_public_order_rejects_mixed_unsafe_file_batch_without_staging(self):
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(
            course_level=level,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("place_order"),
                {
                    "course_type": "CIPD",
                    "course_level": level.pk,
                    "unit": unit.pk,
                    "manual_unit_code": "",
                    "manual_unit_name": "",
                    "assignment_title": "Rejected public file brief",
                    "assignment_description": "This batch must not be stored.",
                    "word_count": "1500",
                    "deadline": "2030-01-10T12:00",
                    "referencing_style": "Harvard",
                    "priority": "standard",
                    "attachments": [
                        SimpleUploadedFile("brief.pdf", b"valid brief", content_type="application/pdf"),
                        SimpleUploadedFile("unsafe.exe", b"not allowed", content_type="application/octet-stream"),
                    ],
                },
            )
            stored_files = [path for path in Path(media_root).rglob("*") if path.is_file()]

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "unsafe.exe: Executable and web-code files cannot be uploaded.")
        self.assertEqual(PublicOrderUploadBatch.objects.count(), 0)
        self.assertEqual(stored_files, [])
        self.assertNotIn(PUBLIC_ORDER_UPLOAD_SESSION_KEY, self.client.session)

    def test_registration_choice_exposes_distinct_learner_and_writer_routes(self):
        response = self.client.get(reverse("register"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose how you want to use CIPD Help Forum")
        self.assertContains(response, "Create an account for orders")
        self.assertContains(response, "Create a writer account")
        self.assertContains(response, reverse("accounts:register_client"))
        self.assertContains(response, reverse("accounts:register_writer"))

    def test_public_order_rejects_an_unsupported_referencing_style(self):
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(
            course_level=level,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )

        response = self.client.post(
            reverse("place_order"),
            {
                "course_type": "CIPD",
                "course_level": level.pk,
                "unit": unit.pk,
                "manual_unit_code": "",
                "manual_unit_name": "",
                "assignment_title": "Unsupported reference style",
                "assignment_description": "A detailed assignment brief.",
                "word_count": "1500",
                "deadline": "2030-01-10T12:00",
                "referencing_style": "MHRA",
                "priority": "standard",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose Harvard, APA, MLA, or Others")
        self.assertNotIn("pending_order_draft", self.client.session)

    def test_public_order_requires_terms_with_an_accessible_field_error(self):
        level = CourseLevel.objects.create(provider="CIPD", level=3)
        unit = CourseUnit.objects.create(
            course_level=level,
            code="3CO01",
            name="Business, Culture and Change in Context",
        )

        response = self.client.post(
            reverse("place_order"),
            {
                "course_type": "CIPD",
                "course_level": level.pk,
                "unit": unit.pk,
                "manual_unit_code": "",
                "manual_unit_name": "",
                "assignment_title": "Terms confirmation test",
                "assignment_description": "A detailed assignment brief.",
                "word_count": "1500",
                "deadline": "2030-01-10T12:00",
                "referencing_style": "Harvard",
                "priority": "standard",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Accept the Terms &amp; Conditions and Refund Policy")
        self.assertContains(response, 'id="order-terms-errors"')
        self.assertContains(response, 'aria-describedby="order-terms-errors"')
        self.assertNotIn("pending_order_draft", self.client.session)

    def test_contact_request_is_persisted(self):
        response = self.client.post(
            reverse("contact"),
            {
                "name": "Jordan Taylor",
                "email": "jordan@example.test",
                "phone_number": "+447700900000",
                "country": "GB",
                "subject": "Account question",
                "order_number": "#000123",
                "message": "Please advise on the next step for this order.",
            },
        )

        self.assertRedirects(response, reverse("contact"), fetch_redirect_response=False)
        enquiry = ContactRequest.objects.get(email="jordan@example.test")
        self.assertEqual(enquiry.subject, "Account question")
        self.assertEqual(enquiry.phone_number, "+447700900000")
        self.assertEqual(enquiry.country, "GB")

    def test_contact_request_requires_country_and_valid_international_phone_number(self):
        payload = {
            "name": "Jordan Taylor",
            "email": "jordan@example.test",
            "phone_number": "+447700900000",
            "country": "GB",
            "subject": "Account question",
            "message": "Please advise on the next step for this order.",
        }

        for missing_field, error_id in (("phone_number", "contact-phone-errors"), ("country", "contact-country-errors")):
            with self.subTest(missing_field=missing_field):
                invalid_payload = payload.copy()
                invalid_payload[missing_field] = ""
                response = self.client.post(reverse("contact"), invalid_payload)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'id="{error_id}"')
                self.assertFalse(ContactRequest.objects.filter(email="jordan@example.test").exists())

        payload["phone_number"] = "07700900000"
        response = self.client.post(reverse("contact"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Use international E.164 format")
        self.assertFalse(ContactRequest.objects.filter(email="jordan@example.test").exists())

    def test_quote_request_accepts_country_outside_the_original_list(self):
        response = self.client.post(
            reverse("quote"),
            {
                "first_name": "Amina",
                "last_name": "Njoroge",
                "email": "amina@example.test",
                "phone_number": "+254712345678",
                "country": "KE",
                "word_count": "1000",
                "requested_pages": "",
                "course_interest": "CIPD",
                "message": "Please provide a quotation for this assessment.",
            },
        )

        self.assertRedirects(response, reverse("communications:quote_request"), fetch_redirect_response=False)
        self.assertEqual(QuoteRequest.objects.get(email="amina@example.test").country, "KE")


@override_settings(SECURE_SSL_REDIRECT=False, PUBLIC_SITE_URL="http://testserver")
class PublicSeoPageTests(TestCase):
    page_expectations = (
        ("cipd_assignment_support", "CIPD", "CIPD Assignment Support | CIPD Help Forum"),
        ("cmi_assignment_support", "CMI", "CMI Assignment Support | CIPD Help Forum"),
        ("cips_assignment_support", "CIPS", "CIPS Assignment Support | CIPD Help Forum"),
    )
    qualification_guide_expectations = (
        ("cipd_assessment_units", "CIPD", "CIPD Assessment Units | CIPD Help Forum", "3CO01"),
        ("cmi_assessment_units", "CMI", "CMI Assessment Units | CIPD Help Forum", "301"),
        ("cips_assignment_modules", "CIPS", "CIPS Assignment Modules | CIPD Help Forum", "L2M1"),
    )

    def test_assignment_support_pages_have_unique_metadata_and_schema(self):
        for route_name, provider, title in self.page_expectations:
            with self.subTest(provider=provider):
                url = reverse(route_name)
                response = self.client.get(url)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f"<title>{title}</title>", html=True)
                self.assertContains(response, f'<link rel="canonical" href="http://testserver{url}">', html=True)
                self.assertContains(response, 'type="application/ld+json"')
                self.assertContains(response, f"{provider} assignment support")
                self.assertContains(response, "independent support service")

                schema_match = re.search(
                    r'<script type="application/ld\+json">\s*(?P<payload>.*?)\s*</script>',
                    response.content.decode(),
                    re.DOTALL,
                )
                self.assertIsNotNone(schema_match)
                schema = json.loads(schema_match.group("payload"))
                self.assertEqual(schema["@graph"][0]["url"], f"http://testserver{url}")
                self.assertEqual(schema["@graph"][1]["itemListElement"][0]["item"], "http://testserver/")

    def test_assignment_support_pages_show_active_provider_levels(self):
        level = CourseLevel.objects.create(
            provider="CIPD",
            level=5,
            title="Associate Diploma",
        )

        response = self.client.get(reverse("cipd_assignment_support"))

        self.assertContains(response, level.display_name)
        self.assertContains(response, level.get_absolute_url())

    def test_provider_routes_render_separate_course_homes_with_all_requested_levels(self):
        expectations = {
            "cipd": ("course_landing_cipd.html", "cipd-course-home", (3, 5, 7)),
            "cmi": ("course_landing_cmi.html", "cmi-course-home", (2, 3, 4, 5, 6, 7, 8)),
            "cips": ("course_landing_cips.html", "cips-course-home", (2, 3, 4, 5, 6)),
        }

        for provider, (template_name, page_class, levels) in expectations.items():
            with self.subTest(provider=provider):
                response = self.client.get(reverse(f"{provider}_assignment_support"))

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, template_name)
                self.assertContains(response, f'class="{page_class}"')
                for level in levels:
                    self.assertContains(response, f"{provider.upper()} Level {level}")

    def test_learning_centres_page_has_canonical_metadata_and_separate_provider_tabs(self):
        url = reverse("learning_centres")
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "learning_centres.html")
        self.assertEqual(response["Cache-Control"], "public, max-age=0, s-maxage=3600")
        self.assertNotIn("cookie", response.get("Vary", "").lower())
        self.assertContains(response, "Find a CIPD, CMI or CIPS course provider.")
        self.assertContains(response, f'<link rel="canonical" href="http://testserver{url}">', html=True)
        self.assertContains(response, 'role="tablist" aria-label="Choose an awarding body"')
        self.assertContains(response, 'data-centre-tab="cipd"')
        self.assertContains(response, 'data-centre-tab="cmi"')
        self.assertContains(response, 'data-centre-tab="cips"')
        self.assertContains(response, 'data-centre-panel="cipd"')
        self.assertContains(response, 'data-centre-panel="cmi"')
        self.assertContains(response, 'data-centre-panel="cips"')
        self.assertContains(response, 'images/flags/sa.svg')
        self.assertContains(response, 'images/flags/ae.svg')
        self.assertContains(response, "ICS Learn (Dubai)")
        self.assertContains(response, "Qatar Skills Training Centre")
        self.assertContains(response, "Listed CMI centre")
        self.assertContains(response, "confirm the centre on the official finder")
        self.assertContains(response, "Management Training and Consultancy Ltd")

        schema_match = re.search(
            r'<script type="application/ld\+json">\s*(?P<payload>.*?)\s*</script>',
            response.content.decode(),
            re.DOTALL,
        )
        self.assertIsNotNone(schema_match)
        schema = json.loads(schema_match.group("payload"))
        self.assertEqual(schema["@graph"][0]["url"], f"http://testserver{url}")
        self.assertEqual(schema["@graph"][1]["itemListElement"][1]["item"], f"http://testserver{url}")

    def test_learning_centres_list_uses_neutral_cmi_labels_and_country_groups(self):
        cmi_entries = {centre["slug"]: centre for centre in CENTRES["cmi"]}

        for slug in (
            "university-of-dubai",
            "qatar-skills-training-centre",
            "saudi-water-academy",
            "management-training-and-consultancy",
        ):
            self.assertEqual(cmi_entries[slug]["status"], "Listed CMI centre")
        self.assertEqual(cmi_entries["management-training-and-consultancy"]["country"], "qa")

        grouped = {body["key"]: body for body in provider_directory()}
        for body in ("cipd", "cmi", "cips"):
            self.assertTrue(grouped[body]["country_groups"])
        self.assertEqual(grouped["cmi"]["centre_count"], len(CENTRES["cmi"]))

    def test_learning_centres_are_discoverable_from_homepage_and_sitemap(self):
        home = self.client.get(reverse("home"))
        sitemap = self.client.get(reverse("sitemap"))
        url = reverse("learning_centres")

        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'class="provider-card provider-card--cipd"')
        self.assertContains(home, 'class="provider-card provider-card--cmi"')
        self.assertContains(home, 'class="provider-card provider-card--cips"')
        for body in ("cipd", "cmi", "cips"):
            self.assertContains(home, f"{url}#{body}")
        self.assertContains(sitemap, f"http://testserver{url}")

    def test_homepage_hero_includes_the_updated_image_and_video_slides(self):
        response = self.client.get(reverse("home"))
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(re.findall(r'data-hero-slide(?:\s|>)', html)), 7)
        self.assertEqual(html.count('data-hero-label'), 7)
        self.assertContains(response, 'aria-label="Show slide 7 of 7"')
        self.assertContains(response, "graduation-moments")
        self.assertContains(response, 'data-hero-video muted loop playsinline preload="none"')

    def test_homepage_and_sitemap_link_to_assignment_support_pages(self):
        home = self.client.get(reverse("home"))
        sitemap = self.client.get(reverse("sitemap"))

        for route_name, _, _ in self.page_expectations:
            url = reverse(route_name)
            self.assertContains(home, url)
            self.assertContains(sitemap, url)

    def test_what_we_do_page_links_to_independent_qualification_guides(self):
        url = reverse("what_we_do")
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "<title>What We Do | CIPD, CMI and CIPS Assignment Guides | CIPD Help Forum</title>",
            html=True,
        )
        self.assertContains(response, f'<link rel="canonical" href="http://testserver{url}">', html=True)
        self.assertNotContains(response, 'data-guide-provider-select')
        self.assertNotContains(response, 'data-guide-level-select')
        self.assertNotContains(response, 'class="qualification-table__action"')
        self.assertContains(response, "Independent learning guidance only.")
        for route_name, _, _, _ in self.qualification_guide_expectations:
            self.assertContains(response, reverse(route_name))

        schema_match = re.search(
            r'<script type="application/ld\+json">\s*(?P<payload>.*?)\s*</script>',
            response.content.decode(),
            re.DOTALL,
        )
        self.assertIsNotNone(schema_match)
        schema = json.loads(schema_match.group("payload"))
        self.assertEqual(schema["@graph"][0]["url"], f"http://testserver{url}")
        self.assertEqual(schema["@graph"][2]["itemListElement"][1]["item"], f"http://testserver{url}")

        sitemap = self.client.get(reverse("sitemap"))
        self.assertContains(sitemap, url)
        for route_name, _, _, _ in self.qualification_guide_expectations:
            self.assertContains(sitemap, reverse(route_name))

    def test_independent_qualification_guides_have_unique_metadata_and_order_prefills(self):
        for route_name, provider, title, first_entry_code in self.qualification_guide_expectations:
            with self.subTest(provider=provider):
                url = reverse(route_name)
                response = self.client.get(url)
                source_guide = next(guide for guide in QUALIFICATION_GUIDES if guide["provider"] == provider)
                first_level = source_guide["levels"][0]
                first_entry = first_level["entries"][0]
                expected_entry_count = sum(len(level["entries"]) for level in source_guide["levels"])
                order_query = urlencode(
                    {
                        "provider": provider,
                        "level": first_level["level"],
                        "unit": first_entry["code"],
                        "unit_name": first_entry["title"],
                    }
                )

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "qualification_guide.html")
                self.assertContains(response, f"<title>{title}</title>", html=True)
                self.assertContains(response, f'<link rel="canonical" href="http://testserver{url}">', html=True)
                self.assertContains(response, source_guide["label"])
                self.assertContains(response, first_entry_code)
                self.assertContains(response, "Study focus")
                self.assertContains(response, f"{reverse('place_order')}?{order_query}".replace("&", "&amp;"))
                self.assertEqual(
                    response.content.decode().count('class="qualification-table__action"'),
                    expected_entry_count,
                )

                schema_match = re.search(
                    r'<script type="application/ld\+json">\s*(?P<payload>.*?)\s*</script>',
                    response.content.decode(),
                    re.DOTALL,
                )
                self.assertIsNotNone(schema_match)
                schema = json.loads(schema_match.group("payload"))
                self.assertEqual(schema["@graph"][0]["url"], f"http://testserver{url}")
                self.assertEqual(
                    schema["@graph"][2]["itemListElement"][1]["item"],
                    f"http://testserver{reverse('what_we_do')}",
                )

    def test_homepage_has_responsive_media_interactive_course_content_and_metadata(self):
        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "<title>CIPD Help Forum | Get Expert CIPD, CIPS, CMI Assignment Help &amp; Support</title>",
            html=True,
        )
        self.assertContains(
            response,
            'rel="icon" type="image/png" sizes="512x512" href="/static/images/brand/cipd-help-forum-favicon.png"',
        )
        self.assertContains(response, '<link rel="canonical" href="http://testserver/">', html=True)
        self.assertContains(
            response,
            'property="og:image" content="http://testserver/static/images/home/learner-study.jpg"',
        )
        self.assertContains(response, 'name="twitter:card" content="summary_large_image"')
        self.assertContains(response, 'type="application/ld+json"')
        self.assertContains(response, 'data-home-course-carousel')
        self.assertContains(response, 'data-course-carousel-viewport')
        self.assertContains(response, 'data-course-carousel-track')
        self.assertContains(response, 'aria-roledescription="carousel"')
        self.assertContains(response, 'data-course-slide', count=3)
        self.assertContains(response, 'data-course-carousel-prev')
        self.assertContains(response, 'data-course-carousel-next')
        self.assertContains(response, 'data-course-carousel-toggle')
        self.assertContains(response, '<figcaption>', count=3)
        self.assertContains(response, 'class="home-assignment-alert"')
        self.assertContains(response, "Pass Your CIPD, CIPS &amp; CMI Assignments")
        self.assertContains(response, 'aria-label="Alerts and banners"')
        for provider in ("cipd", "cmi", "cips"):
            route_name = f"{provider}_assignment_support"
            self.assertContains(response, reverse(route_name))
        about_url = reverse("about")
        register_url = reverse("register")
        pricing_url = reverse("orders:quote")
        self.assertContains(response, f'href="{about_url}"')
        self.assertContains(response, f'href="{register_url}"')
        self.assertContains(response, f'href="{pricing_url}"')
        self.assertContains(response, 'learner-study-720.webp')
        self.assertContains(response, 'fetchpriority="high"')
        self.assertContains(response, 'loading="lazy"', count=4)

        schema_match = re.search(
            r'<script type="application/ld\+json">\s*(?P<payload>.*?)\s*</script>',
            response.content.decode(),
            re.DOTALL,
        )
        self.assertIsNotNone(schema_match)
        schema = json.loads(schema_match.group("payload"))
        self.assertEqual(schema["@graph"][0]["url"], "http://testserver/")
        self.assertEqual(
            schema["@graph"][2]["primaryImageOfPage"]["url"],
            "http://testserver/static/images/home/learner-study.jpg",
        )

    def test_robots_file_points_search_engines_to_the_sitemap(self):
        response = self.client.get(reverse("robots"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(response["Cache-Control"], "public, max-age=3600")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertContains(response, "User-agent: *")
        self.assertContains(response, "Allow: /")
        self.assertContains(response, "Private and transactional routes carry noindex response headers.")
        self.assertContains(response, reverse("sitemap"))
        self.assertNotContains(response, "Disallow:")

    def test_sitemap_includes_only_public_content_and_active_course_pages(self):
        author = User.objects.create_superuser(
            email="seo-author@example.test",
            password="Strong!Pass123",
            first_name="Seo",
            last_name="Author",
            phone_number="+447700900001",
            country=Country.UNITED_KINGDOM,
        )
        level_five = CourseLevel.objects.create(provider="CMI", level=5, title="Management Practice")
        level_six = CourseLevel.objects.create(provider="CMI", level=6, title="Strategic Management")
        cips_level_without_units = CourseLevel.objects.create(provider="CIPS", level=5, title="Procurement Practice")
        CourseUnit.objects.create(course_level=level_five, code="501", name="Management Practice")
        CourseUnit.objects.create(course_level=level_six, code="601", name="Strategic Management")
        inactive_level = CourseLevel.objects.create(provider="CIPS", level=6, is_active=False)
        now = timezone.now().replace(microsecond=0)
        level_five_updated_at = now - timedelta(days=8)
        level_six_updated_at = now - timedelta(days=2)
        CourseLevel.objects.filter(pk=level_five.pk).update(updated_at=level_five_updated_at)
        CourseLevel.objects.filter(pk=level_six.pk).update(updated_at=level_six_updated_at)

        published_post = BlogPost.objects.create(
            title="CMI planning guidance",
            slug="cmi-planning-guidance",
            excerpt="Practical CMI planning guidance.",
            body="Helpful planning guidance for CMI learners.",
            status=PublicationStatus.PUBLISHED,
            author=author,
            course_level=level_five,
        )
        draft_post = BlogPost.objects.create(
            title="Draft CMI planning guidance",
            slug="draft-cmi-planning-guidance",
            body="This draft must not be indexed.",
            status=PublicationStatus.DRAFT,
            author=author,
        )
        published_item = PortfolioItem.objects.create(
            course_level=level_six,
            assignment_title="CMI management example",
            description="An anonymised management example.",
            document="portfolio/cmi-management-example.pdf",
            status=PublicationStatus.PUBLISHED,
            created_by=author,
        )
        draft_item = PortfolioItem.objects.create(
            course_level=level_five,
            assignment_title="Draft CMI management example",
            description="This draft must not be indexed.",
            document="portfolio/draft-cmi-management-example.pdf",
            status=PublicationStatus.DRAFT,
            created_by=author,
        )
        post_updated_at = now - timedelta(days=5)
        item_updated_at = now - timedelta(days=3)
        BlogPost.objects.filter(pk=published_post.pk).update(updated_at=post_updated_at)
        PortfolioItem.objects.filter(pk=published_item.pk).update(updated_at=item_updated_at)

        response = self.client.get(reverse("sitemap"))

        self.assertEqual(response.status_code, 200)
        document = ElementTree.fromstring(response.content)
        namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        entries = {
            url.find("s:loc", namespace).text: url.findtext(
                "s:lastmod",
                default="",
                namespaces=namespace,
            )
            for url in document.findall("s:url", namespace)
        }
        published_post_url = f"http://testserver{reverse('blog_detail', args=[published_post.slug])}"
        draft_post_url = f"http://testserver{reverse('blog_detail', args=[draft_post.slug])}"
        published_item_url = f"http://testserver{reverse('portfolio_detail', args=[published_item.pk])}"
        draft_item_url = f"http://testserver{reverse('portfolio_detail', args=[draft_item.pk])}"
        provider_url = f"http://testserver{reverse('catalog:provider', kwargs={'provider': 'cmi'})}"
        cips_provider_url = f"http://testserver{reverse('catalog:provider', kwargs={'provider': 'cips'})}"
        active_level_url = f"http://testserver{level_five.get_absolute_url()}"
        level_without_units_url = f"http://testserver{cips_level_without_units.get_absolute_url()}"
        inactive_level_url = f"http://testserver{inactive_level.get_absolute_url()}"

        self.assertIn(published_post_url, entries)
        self.assertNotIn(draft_post_url, entries)
        self.assertIn(published_item_url, entries)
        self.assertNotIn(draft_item_url, entries)
        self.assertIn(provider_url, entries)
        self.assertIn(cips_provider_url, entries)
        self.assertIn(active_level_url, entries)
        self.assertIn(level_without_units_url, entries)
        self.assertNotIn(inactive_level_url, entries)
        for route_name in ("privacy_policy", "terms_and_conditions", "refund_policy"):
            self.assertIn(f"http://testserver{reverse(route_name)}", entries)
        self.assertIn(f"http://testserver{reverse('orders:quote')}", entries)
        self.assertEqual(entries[published_post_url][:10], timezone.localdate(post_updated_at).isoformat())
        self.assertEqual(entries[published_item_url][:10], timezone.localdate(item_updated_at).isoformat())
        self.assertEqual(entries[provider_url][:10], timezone.localdate(level_six_updated_at).isoformat())


@override_settings(
    SECURE_SSL_REDIRECT=False,
    PUBLIC_SITE_URL="https://cipdhelpforum.com",
    ALLOWED_HOSTS=["testserver", "cipdhelpforum.com"],
)
class PublicDomainConfigurationTests(TestCase):
    def test_public_pages_use_the_configured_canonical_domain(self):
        response = self.client.get(
            reverse("cipd_assignment_support"),
            HTTP_HOST="cipdhelpforum.com",
        )

        self.assertContains(
            response,
            '<link rel="canonical" href="https://cipdhelpforum.com/cipd-assignment-support/">',
            html=True,
        )

    def test_sitemap_and_robots_use_the_configured_public_domain(self):
        sitemap = self.client.get(reverse("sitemap"), HTTP_HOST="cipdhelpforum.com")
        robots = self.client.get(reverse("robots"), HTTP_HOST="cipdhelpforum.com")

        self.assertContains(sitemap, "https://cipdhelpforum.com/cmi-assignment-support/")
        self.assertContains(robots, "Sitemap: https://cipdhelpforum.com/sitemap.xml")
