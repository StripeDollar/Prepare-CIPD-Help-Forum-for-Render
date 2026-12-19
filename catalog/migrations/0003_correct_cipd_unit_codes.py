"""Correct CIPD unit codes and add the missing Level 5 optional unit.

CIPD's 2026 specifications write the Level 7 core units with the letters
"CO" (7CO01-7CO04), the same as Levels 3 and 5. Migration 0002 had renamed
them to a digit zero (7C001). Existing orders, articles and portfolio items
keep their link because each row is renamed in place, never deleted.
"""

from django.db import migrations

LEVEL_7_RENAMES = {
    "7C001": ("7CO01", "Work and Working Lives in a Changing Business Environment"),
    "7C002": ("7CO02", "People Management and Development Strategies for Performance"),
    "7C003": ("7CO03", "Personal Effectiveness, Ethics and Business Acumen"),
    "7C004": ("7CO04", "Business Research in People Practice"),
}
LEVEL_5_ADDITIONS = (("5OS03", "Learning and Development Essentials"),)


def correct_codes(apps, schema_editor):
    CourseLevel = apps.get_model("catalog", "CourseLevel")
    CourseUnit = apps.get_model("catalog", "CourseUnit")

    level_7 = CourseLevel.objects.filter(provider="CIPD", level=7).first()
    if level_7 is not None:
        for wrong_code, (right_code, name) in LEVEL_7_RENAMES.items():
            wrong = CourseUnit.objects.filter(course_level=level_7, code=wrong_code).first()
            if wrong is None:
                continue
            right = CourseUnit.objects.filter(course_level=level_7, code=right_code).first()
            if right is None:
                wrong.code = right_code
                wrong.name = name
                wrong.save(update_fields=["code", "name"])
            else:
                # Both exist: keep the correct row in the picker and hide the
                # wrong one without deleting anything linked to it.
                wrong.is_active = False
                wrong.save(update_fields=["is_active"])
                if not right.is_active:
                    right.is_active = True
                    right.save(update_fields=["is_active"])

    level_5 = CourseLevel.objects.filter(provider="CIPD", level=5).first()
    if level_5 is not None:
        for code, name in LEVEL_5_ADDITIONS:
            CourseUnit.objects.get_or_create(
                course_level=level_5,
                code=code,
                defaults={"name": name, "is_active": True},
            )


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_seed_cipd_unit_catalogue")]

    operations = [migrations.RunPython(correct_codes, migrations.RunPython.noop)]
