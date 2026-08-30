from django.core.management.base import BaseCommand

from catalog.data import CIPD_UNITS
from catalog.models import CourseLevel, CourseProvider, CourseUnit, VALID_LEVELS


class Command(BaseCommand):
    help = "Create the supported CIPD, CMI, and CIPS course levels and core CIPD units."

    def handle(self, *args, **options):
        level_count = 0
        unit_count = 0
        for provider, levels in VALID_LEVELS.items():
            for number in sorted(levels):
                level, created = CourseLevel.objects.get_or_create(
                    provider=provider,
                    level=number,
                    defaults={"title": f"{provider} Level {number}"},
                )
                level_count += int(created)
                units = CIPD_UNITS.get(number, ()) if provider == CourseProvider.CIPD else ()
                for code, name in units:
                    _, unit_created = CourseUnit.objects.update_or_create(
                        course_level=level,
                        code=code,
                        defaults={"name": name, "is_active": True},
                    )
                    unit_count += int(unit_created)
        self.stdout.write(self.style.SUCCESS(f"Catalogue ready: {level_count} levels and {unit_count} new units."))
