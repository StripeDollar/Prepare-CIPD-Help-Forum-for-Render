from django import forms

from .models import CourseLevel, CourseUnit


class CourseUnitForm(forms.ModelForm):
    class Meta:
        model = CourseUnit
        fields = ["course_level", "code", "name", "description", "is_active"]
        widgets = {"name": forms.TextInput(attrs={"data-title-case-value": ""})}


class CourseLevelForm(forms.ModelForm):
    class Meta:
        model = CourseLevel
        fields = ["provider", "level", "title", "description", "is_active"]
        widgets = {"title": forms.TextInput(attrs={"data-title-case-value": ""})}

