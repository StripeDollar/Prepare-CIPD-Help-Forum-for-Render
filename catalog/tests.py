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
        self.assertContains(detail, f"{reverse('quote')}?unit={self.active_unit.pk}")

    def test_empty_cmi_and_cips_level_pages_are_indexable_and_in_the_sitemap(self):
        cips_level = CourseLevel.objects.create(provider="CIPS", level=5, title="Procurement Practice")

        for level in (self.cmi_level, cips_level):
            with self.subTest(level=level.display_name):
                response = self.client.get(level.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("noindex", response.headers.get("X-Robots-Tag", "").lower())
                self.assertContains(response, "No unit list is published for this level yet.")

        sitemap = self.client.get(reverse("sitemap"))
        self.assertContains(sitemap, self.cmi_level.get_absolute_url())
        self.assertContains(sitemap, cips_level.get_absolute_url())
        self.assertContains(sitemap, reverse("catalog:provider", kwargs={"provider": "cmi"}))
        self.assertContains(sitemap, reverse("catalog:provider", kwargs={"provider": "cips"}))
