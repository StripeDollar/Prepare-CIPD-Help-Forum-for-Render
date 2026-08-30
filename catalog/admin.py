from django.contrib import admin

from .models import CourseLevel, CourseUnit


class CourseUnitInline(admin.TabularInline):
    model = CourseUnit
    extra = 0


@admin.register(CourseLevel)
class CourseLevelAdmin(admin.ModelAdmin):
    list_display = ("display_name", "provider", "level", "is_active")
    list_filter = ("provider", "is_active")
    search_fields = ("title", "description")
    inlines = [CourseUnitInline]


@admin.register(CourseUnit)
class CourseUnitAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "course_level", "is_active")
    list_filter = ("course_level__provider", "is_active")
    search_fields = ("code", "name")

