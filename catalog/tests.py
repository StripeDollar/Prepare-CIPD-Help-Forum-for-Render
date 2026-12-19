from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Country, User, UserRole

from .data import CIPD_UNITS, cipd_unit_codes
from .models import CourseLevel, CourseProvider, CourseUnit, VALID_LEVELS


class CatalogueSeedTests(TestCase):
    def test_seed_catalogue_provisions_the_full_canonical_cipd_unit_list_idempotently(self):
        call_command("seed_catalogue")

        expected_unit_count = sum(len(units) for units in CIPD_UNITS.values())
        self.assertEqual(CourseUnit.objects.count(), expected_unit_count)
        for level_number, expected_units in CIPD_UNITS.items():
            actual_units = list(
                CourseUnit.objects.filter(
                    course_level__provider=CourseProvider.CIPD,
                    course_level__level=level_number,
                )
                .order_by("code")
                .values_list("code", "name")
            )
            self.assertEqual(actual_units, list(expected_units))

        expected_levels = {
            (provider, level)
            for provider, levels in VALID_LEVELS.items()
            for level in levels
        }
        actual_levels = set(CourseLevel.objects.values_list("provider", "level"))
        self.assertEqual(actual_levels, expected_levels)

        call_command("seed_catalogue")

        self.assertEqual(CourseUnit.objects.count(), expected_unit_count)
        self.assertEqual(cipd_unit_codes(7), frozenset(code for code, _ in CIPD_UNITS[7]))

    def test_seed_catalogue_refreshes_an_existing_canonical_unit_without_duplication(self):
        call_command("seed_catalogue")
        level = CourseLevel.objects.get(provider=CourseProvider.CIPD, level=3)
        unit = CourseUnit.objects.get(course_level=level, code="3CO01")
        unit.name = "Outdated name"
        unit.is_active = False
        unit.save(update_fields=["name", "is_active"])

        call_command("seed_catalogue")

        unit.refresh_from_db()
        self.assertEqual(unit.name, "Business, Culture and Change in Context")
        self.assertTrue(unit.is_active)
        self.assertEqual(CourseUnit.objects.filter(course_level=level, code="3CO01").count(), 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class CourseManagementTests(TestCase):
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

    def test_non_admin_cannot_access_course_management(self):
        self.client.force_login(self.client_user)

        response = self.client.get(reverse("catalog:admin_levels"))

        self.assertEqual(response.status_code, 403)

    def test_admin_can_create_edit_toggle_and_delete_level_and_unit(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("catalog:admin_levels"),
            {"provider": "CIPD", "level": 3, "title": "Foundation", "description": "Foundation study.", "is_active": "on"},
        )
        self.assertEqual(response.status_code, 302)
        level = CourseLevel.objects.get(provider="CIPD", level=3)

        response = self.client.post(
            reverse("catalog:admin_units"),
            {"course_level": level.pk, "code": "3CO01", "name": "Business context", "description": "Unit content.", "is_active": "on"},
        )
        self.assertEqual(response.status_code, 302)
        unit = CourseUnit.objects.get(code="3CO01")

        response = self.client.post(reverse("catalog:admin_level_toggle_active", args=[level.pk]))
        self.assertEqual(response.status_code, 302)
        level.refresh_from_db()
        self.assertFalse(level.is_active)

        response = self.client.post(
            reverse("catalog:admin_unit_edit", args=[unit.pk]),
            {"course_level": level.pk, "code": "3CO01", "name": "Updated context", "description": "Updated unit content.", "is_active": "on"},
        )
        self.assertEqual(response.status_code, 302)
        unit.refresh_from_db()
        self.assertEqual(unit.name, "Updated context")

        response = self.client.post(reverse("catalog:admin_unit_delete", args=[unit.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(CourseUnit.objects.filter(pk=unit.pk).exists())

        response = self.client.post(reverse("catalog:admin_level_delete", args=[level.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(CourseLevel.objects.filter(pk=level.pk).exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class PublicCatalogueTests(TestCase):
    def setUp(self):
        self.cipd_level = CourseLevel.objects.create(provider="CIPD", level=3, title="Foundation people practice")
        self.cmi_level = CourseLevel.objects.create(provider="CMI", level=5, title="Management and leadership")
        self.inactive_level = CourseLevel.objects.create(provider="CIPS", level=4, title="Hidden procurement", is_active=False)
        self.active_unit = CourseUnit.objects.create(course_level=self.cipd_level, code="3CO01", name="Business context")
        self.inactive_unit = CourseUnit.objects.create(
            course_level=self.cipd_level,
            code="3CO02",
            name="Hidden unit",
            is_active=False,
        )

    def test_public_catalogue_uses_active_levels_and_named_detail_links(self):
        response = self.client.get(reverse("courses"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.cipd_level.get_absolute_url())
        self.assertContains(response, self.cmi_level.get_absolute_url())
        self.assertContains(response, reverse("catalog:provider", kwargs={"provider": "cipd"}))
        self.assertNotContains(response, self.inactive_level.display_name)
        self.assertContains(response, "/courses/cipd/level-3/")
        self.assertEqual(response.context["course_level_count"], 2)

    def test_provider_catalogue_and_level_detail_exclude_inactive_catalogue_items(self):
        response = self.client.get(reverse("catalog:provider", kwargs={"provider": "cipd"}))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["selected_provider"], "CIPD")
        self.assertContains(response, self.cipd_level.display_name)
        self.assertNotContains(response, self.cmi_level.display_name)

        detail = self.client.get(self.cipd_level.get_absolute_url())
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, self.active_unit.name)
        self.assertNotContains(detail, self.inactive_unit.name)
        self.assertContains(
            detail,
            f"{reverse('place_order')}?provider=CIPD&amp;level=3&amp;unit=3CO01&amp;unit_name=Business+context",
        )
        self.assertNotContains(detail, f"{reverse('quote')}?unit=")

    def test_level_pages_with_a_unit_list_are_indexable_and_empty_ones_are_not(self):
        cips_level = CourseLevel.objects.create(provider="CIPS", level=5, title="Procurement Practice")
        cmi_level_two = CourseLevel.objects.create(provider="CMI", level=2, title="Team leading")

        for level in (self.cmi_level, cips_level):
            with self.subTest(level=level.display_name):
                response = self.client.get(level.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("noindex", response.headers.get("X-Robots-Tag", "").lower())
                self.assertNotContains(response, "No unit list is published for this level yet.")
                self.assertGreater(response.context["unit_total"], 5)

        empty = self.client.get(cmi_level_two.get_absolute_url())
        self.assertEqual(empty.status_code, 200)
        self.assertIn("noindex", empty.headers.get("X-Robots-Tag", ""))
        self.assertContains(empty, "No unit list is published for this level yet.")

        sitemap = self.client.get(reverse("sitemap"))
        self.assertContains(sitemap, self.cmi_level.get_absolute_url())
        self.assertContains(sitemap, cips_level.get_absolute_url())
        self.assertNotContains(sitemap, cmi_level_two.get_absolute_url())
        self.assertContains(sitemap, reverse("catalog:provider", kwargs={"provider": "cmi"}))
        self.assertContains(sitemap, reverse("catalog:provider", kwargs={"provider": "cips"}))

        listing = self.client.get(reverse("courses"))
        self.assertContains(listing, f'href="{cmi_level_two.get_absolute_url()}" rel="nofollow"')
        self.assertNotContains(listing, f'href="{self.cmi_level.get_absolute_url()}" rel="nofollow"')


@override_settings(SECURE_SSL_REDIRECT=False)
class CourseLevelPageContentTests(TestCase):
    """Level pages are distinct, complete and in step with the catalogue."""

    def setUp(self):
        self.cipd_five = CourseLevel.objects.create(provider="CIPD", level=5, title="Associate Diploma")
        self.cipd_seven = CourseLevel.objects.create(provider="CIPD", level=7, title="Advanced Diploma")
        CourseUnit.objects.create(course_level=self.cipd_seven, code="7CO01", name="Work and working lives")

    def test_each_level_page_has_its_own_title_description_and_summary(self):
        five = self.client.get(self.cipd_five.get_absolute_url())
        seven = self.client.get(self.cipd_seven.get_absolute_url())
        for response in (five, seven):
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("X-Robots-Tag", response.headers)
            self.assertNotContains(response, "Use this unit in your quote request.")
            self.assertContains(response, '"@type": "FAQPage"')
            self.assertContains(response, '"@type": "ItemList"')
        self.assertNotEqual(five.context["course_level_meta_title"], seven.context["course_level_meta_title"])
        self.assertNotEqual(
            five.context["course_level_meta_description"], seven.context["course_level_meta_description"]
        )
        self.assertEqual(five.context["unit_total"], 16)
        self.assertContains(five, "5OS03")
        self.assertIn("3 core", five.context["level_summary"])
        self.assertIn("organisational L&amp;D pathway", five.content.decode())

    def test_level_seven_shows_the_official_core_unit_codes(self):
        response = self.client.get(self.cipd_seven.get_absolute_url())
        for code in ("7CO01", "7CO02", "7CO03", "7CO04"):
            self.assertContains(response, code)
        self.assertNotContains(response, "7C001")

    def test_catalogue_names_and_deactivated_units_take_priority(self):
        CourseUnit.objects.create(course_level=self.cipd_five, code="5CO01", name="Renamed by the admin team")
        CourseUnit.objects.create(course_level=self.cipd_five, code="5OS07", name="Wellbeing at work", is_active=False)
        CourseUnit.objects.create(course_level=self.cipd_five, code="5XX01", name="Centre-specific unit")
        response = self.client.get(self.cipd_five.get_absolute_url())
        codes = [row["code"] for row in response.context["unit_rows"]]
        self.assertContains(response, "Renamed by the admin team")
        self.assertNotIn("5OS07", codes)
        self.assertIn("5XX01", codes)

    def test_unit_rows_link_to_a_prefilled_order_and_unit_guide_links_back(self):
        response = self.client.get(self.cipd_five.get_absolute_url())
        self.assertContains(response, "/place-order/?provider=CIPD&amp;level=5&amp;unit=5CO02")
        guide = self.client.get(reverse("cipd_assessment_units"))
        self.assertContains(guide, f'href="{self.cipd_five.get_absolute_url()}"')


class CorrectCipdUnitCodesMigrationTests(TestCase):
    """Migration 0003 renames the Level 7 core codes in place and adds 5OS03."""

    def run_migration(self):
        from importlib import import_module

        from django.apps import apps

        import_module("catalog.migrations.0003_correct_cipd_unit_codes").correct_codes(apps, None)

    def test_wrong_codes_are_renamed_in_place_and_5os03_is_added(self):
        seven = CourseLevel.objects.create(provider="CIPD", level=7)
        five = CourseLevel.objects.create(provider="CIPD", level=5)
        wrong = CourseUnit.objects.create(course_level=seven, code="7C001", name="Old name")
        self.run_migration()
        wrong.refresh_from_db()
        self.assertEqual(wrong.code, "7CO01")
        self.assertTrue(wrong.is_active)
        self.assertTrue(CourseUnit.objects.filter(course_level=five, code="5OS03", is_active=True).exists())
        self.run_migration()  # running twice changes nothing
        self.assertEqual(CourseUnit.objects.filter(course_level=five, code="5OS03").count(), 1)

    def test_when_both_codes_exist_the_wrong_one_is_hidden_not_deleted(self):
        seven = CourseLevel.objects.create(provider="CIPD", level=7)
        wrong = CourseUnit.objects.create(course_level=seven, code="7C002", name="Wrong")
        right = CourseUnit.objects.create(course_level=seven, code="7CO02", name="Right", is_active=False)
        self.run_migration()
        wrong.refresh_from_db()
        right.refresh_from_db()
        self.assertFalse(wrong.is_active)
        self.assertTrue(right.is_active)
