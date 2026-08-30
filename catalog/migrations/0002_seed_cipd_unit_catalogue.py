from django.db import migrations


CIPD_UNITS = {
    3: (
        ("3CO01", "Business, Culture and Change in Context"),
        ("3CO02", "Principles of Analytics"),
        ("3CO03", "Core Behaviours for People Professionals"),
        ("3CO04", "Essentials of People Practice"),
    ),
    5: (
        ("5CO01", "Organisational performance and culture in practice"),
        ("5CO02", "Evidence-based practice"),
        ("5CO03", "Professional behaviours and valuing people"),
        ("5HR01", "Employment Relationship Management"),
        ("5HR02", "Talent Management and Workforce Planning"),
        ("5HR03", "Reward for Performance and Contribution"),
        ("5LD01", "Support informal and self-directed learning"),
        ("5LD02", "Design learning and development programmes to create value"),
        ("5LD03", "Facilitate structured learning and development activities for groups"),
        ("5OS01", "Specialist employment law"),
        ("5OS02", "Advances in digital learning and development"),
        ("5OS04", "People management in an international context"),
        ("5OS05", "Equality, diversity and inclusion"),
        ("5OS06", "Leadership and management development"),
        ("5OS07", "Wellbeing at work"),
    ),
    7: (
        ("7C001", "Work and working lives in a changing business environment"),
        ("7C002", "People management and development strategies for performance"),
        ("7C003", "Personal effectiveness, ethics and business acumen"),
        ("7C004", "Business research in people practice"),
        ("7HR01", "Strategic employment relations"),
        ("7HR02", "Resourcing and talent management to sustain success"),
        ("7HR03", "Strategic reward management"),
        ("7LD01", "Organisational design and development"),
        ("7LD02", "Leadership and management development in context"),
        ("7LD03", "Designing learning to improve performance"),
        ("7OS01", "Advanced employment law in practice"),
        ("7OS02", "Learning and development practice"),
        ("7OS03", "Technology enhanced learning"),
        ("7OS04", "Advanced equality, diversity and inclusion"),
        ("7OS05", "Managing people in an international context"),
        ("7OS06", "Wellbeing at work"),
    ),
}


LEGACY_LEVEL_7_CODES = {
    "7CO01": "7C001",
    "7CO02": "7C002",
    "7CO03": "7C003",
}


def seed_cipd_units(apps, schema_editor):
    CourseLevel = apps.get_model("catalog", "CourseLevel")
    CourseUnit = apps.get_model("catalog", "CourseUnit")

    for level_number, entries in CIPD_UNITS.items():
        # The catalogue is provisioned explicitly by ``seed_catalogue``.
        # This migration only upgrades installations that already had CIPD
        # levels, avoiding surprise reference data in otherwise empty test or
        # freshly installed databases.
        course_level = CourseLevel.objects.filter(
            provider="CIPD",
            level=level_number,
        ).first()
        if course_level is None:
            continue
        expected_names = dict(entries)

        # Older local seed data used 7CO01-style codes. Preserve any related
        # records by renaming the row when possible; otherwise hide the legacy
        # duplicate from the curated picker instead of deleting it.
        if level_number == 7:
            for old_code, new_code in LEGACY_LEVEL_7_CODES.items():
                legacy = CourseUnit.objects.filter(course_level=course_level, code=old_code).first()
                if not legacy:
                    continue
                canonical = CourseUnit.objects.filter(course_level=course_level, code=new_code).first()
                if canonical:
                    legacy.is_active = False
                    legacy.save(update_fields=["is_active"])
                else:
                    legacy.code = new_code
                    legacy.name = expected_names[new_code]
                    legacy.is_active = True
                    legacy.save(update_fields=["code", "name", "is_active"])

        for code, name in entries:
            CourseUnit.objects.update_or_create(
                course_level=course_level,
                code=code,
                defaults={"name": name, "is_active": True},
            )


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_cipd_units, migrations.RunPython.noop),
    ]
