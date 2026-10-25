"""Shared course-unit picker rules for forms that support course content."""

from django.db.models import Q

from .data import CIPD_UNITS
from .models import CourseLevel, CourseProvider, CourseUnit


def curated_cipd_units():
    """Return active units that belong to the supported CIPD catalogue."""

    listed_units_query = Q()
    for level_number, entries in CIPD_UNITS.items():
        listed_units_query |= Q(
            course_level__provider=CourseProvider.CIPD,
            course_level__level=level_number,
            code__in=[code for code, _ in entries],
        )
    return (
        CourseUnit.objects.filter(is_active=True)
        .filter(listed_units_query)
        .select_related("course_level")
    )


def is_listed_cipd_unit(unit):
    """Return whether a unit is one of the curated CIPD suggestions."""

    return bool(
        unit
        and unit.course_level.provider == CourseProvider.CIPD
        and unit.code.upper() in {code for code, _ in CIPD_UNITS.get(unit.course_level.level, ())}
    )


def course_unit_picker_data(course_levels, units=None):
    """Return the small catalogue payload consumed by the shared picker script."""

    units = curated_cipd_units() if units is None else units
    units_by_level = {
        level: {code.upper() for code, _ in entries}
        for level, entries in CIPD_UNITS.items()
    }
    return {
        "levels": [
            {
                "id": str(level.pk),
                "provider": level.provider,
                "level": level.level,
            }
            for level in course_levels
        ],
        "units": [
            {
                "id": str(unit.pk),
                "course_level_id": str(unit.course_level_id),
                "provider": unit.course_level.provider,
                "level": unit.course_level.level,
                "code": unit.code,
                "name": unit.name,
            }
            for unit in units
            if unit.course_level.provider == CourseProvider.CIPD
            and unit.code.upper() in units_by_level.get(unit.course_level.level, set())
        ],
    }


class CourseUnitSelectionMixin:
    """Attach the common suggested-or-manual unit behavior to a ModelForm."""

    def _initialize_course_unit_picker(self):
        if "course_level" not in self.fields or "unit" not in self.fields:
            return

        course_levels = CourseLevel.objects.filter(is_active=True).order_by("provider", "level")
        units = curated_cipd_units()
        self.fields["course_level"].queryset = course_levels
        self.fields["unit"].queryset = units
        self.fields["unit"].required = False
        self.fields["unit"].label = "Course unit"
        self.fields["unit"].help_text = "Choose a suggested unit or enter the unit manually."
        self.fields["course_level"].widget.attrs["data-course-level-select"] = ""
        self.fields["unit"].widget.attrs["data-course-unit-select"] = ""
        self.fields["manual_unit_code"].widget.attrs["data-manual-unit-code"] = ""
        self.fields["manual_unit_name"].widget.attrs["data-manual-unit-name"] = ""
        self.fields["manual_unit_name"].widget.attrs["data-title-case-value"] = ""

        self.course_unit_picker_data = course_unit_picker_data(course_levels, units)

        if self.instance.pk and not self.is_bound:
            if self.instance.unit_id and not is_listed_cipd_unit(self.instance.unit):
                self.initial["unit"] = ""
                self.initial.setdefault("manual_unit_code", self.instance.unit.code)
                self.initial.setdefault("manual_unit_name", self.instance.unit.name)
            elif not self.instance.unit_id:
                self.initial.setdefault("manual_unit_code", self.instance.manual_unit_code)
                self.initial.setdefault("manual_unit_name", self.instance.manual_unit_name)

    @staticmethod
    def _is_listed_unit(unit):
        return is_listed_cipd_unit(unit)

    @staticmethod
    def _course_unit_picker_data(course_levels, units):
        return course_unit_picker_data(course_levels, units)

    def _clean_course_unit_selection(self, cleaned, *, allow_uncategorized=False):
        course_level = cleaned.get("course_level")
        unit = cleaned.get("unit")
        manual_code = (cleaned.get("manual_unit_code") or "").strip().upper()
        manual_name = (cleaned.get("manual_unit_name") or "").strip()
        manual_entered = bool(manual_code or manual_name)

        cleaned["manual_unit_code"] = manual_code
        cleaned["manual_unit_name"] = manual_name
        if not course_level:
            if unit or manual_entered:
                self.add_error("course_level", "Choose a course level before entering a unit.")
            return cleaned

        listed_codes = {code.upper() for code, _ in CIPD_UNITS.get(course_level.level, ())}
        is_listed_cipd_level = course_level.provider == CourseProvider.CIPD and bool(listed_codes)

        if unit and unit.course_level_id != course_level.pk:
            self.add_error("unit", "Choose a unit from the selected course level.")
            return cleaned

        if unit and is_listed_cipd_unit(unit):
            if manual_entered:
                self.add_error("unit", "Choose a suggested unit or enter a unit manually, not both.")
            else:
                cleaned["manual_unit_code"] = ""
                cleaned["manual_unit_name"] = ""
            return cleaned

        if unit and not manual_entered:
            self.add_error("unit", "Choose a suggested unit or type the unit manually.")
            return cleaned

        if manual_entered:
            if not manual_name:
                self.add_error("manual_unit_name", "Enter the unit name when using a manual unit.")
            cleaned["unit"] = None
            return cleaned

        if is_listed_cipd_level:
            self.add_error("unit", "Select a suggested unit or enter a unit manually.")
        else:
            self.add_error("manual_unit_name", "Enter the unit manually for the selected course level.")
        return cleaned
