from django import forms
from django.core.exceptions import ValidationError

from catalog.course_picker import CourseUnitSelectionMixin

from .document_previews import DocumentPreviewError, preview_page_count
from .models import BlogPost, FAQ, PortfolioItem, Review, SiteSettings


class ContentCourseUnitSelectionForm(CourseUnitSelectionMixin, forms.ModelForm):
    manual_unit_code = forms.CharField(
        max_length=32,
        required=False,
        label="Manual unit code",
        help_text="Optional when your course materials do not provide a unit code.",
    )
    manual_unit_name = forms.CharField(
        max_length=255,
        required=False,
        label="Manual unit name",
        help_text="Enter the unit title exactly as shown in your course materials.",
    )
    allow_uncategorized = False

    class Meta:
        model = PortfolioItem
        fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._initialize_course_unit_picker()

    def clean(self):
        cleaned = super().clean()
        return self._clean_course_unit_selection(
            cleaned,
            allow_uncategorized=self.allow_uncategorized,
        )


class PortfolioItemForm(ContentCourseUnitSelectionForm):
    class Meta:
        model = PortfolioItem
        fields = [
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "assignment_title",
            "description",
            "document",
            "status",
            "sort_order",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["document"].widget.attrs["accept"] = (
            ".pdf,.docx,application/pdf,"
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        # An existing file remains valid when an administrator changes metadata.
        if self.instance and self.instance.pk and self.instance.document:
            self.fields["document"].required = False

    def clean_document(self):
        document = self.cleaned_data.get("document")
        if document and "document" in self.changed_data:
            try:
                preview_page_count(document)
            except DocumentPreviewError as error:
                raise ValidationError(str(error)) from error
        return document


class BlogPostForm(ContentCourseUnitSelectionForm):
    allow_uncategorized = True

    class Meta:
        model = BlogPost
        fields = [
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "title",
            "slug",
            "excerpt",
            "body",
            "featured_image",
            "document",
            "status",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The model generates a collision-safe slug when the field is blank.
        self.fields["slug"].required = False

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("slug") and cleaned.get("title"):
            cleaned["slug"] = BlogPost.generated_slug(cleaned["title"], self.instance.pk)
        return cleaned

    def clean_document(self):
        document = self.cleaned_data.get("document")
        if document and "document" in self.changed_data:
            try:
                preview_page_count(document)
            except DocumentPreviewError as error:
                raise ValidationError(str(error)) from error
        return document


class ReviewForm(forms.ModelForm):
    rating = forms.IntegerField(
        min_value=1,
        max_value=5,
        label="Your rating",
        widget=forms.HiddenInput(),
    )

    class Meta:
        model = Review
        fields = ["rating", "feedback_title", "body", "anonymise_client"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}


class AdminReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ["client_name", "country", "rating", "feedback_title", "body", "anonymise_client", "status", "featured"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("featured") and cleaned.get("status") != Review.Status.APPROVED:
            self.add_error("featured", "Only approved reviews can be featured publicly.")
        return cleaned


class FAQForm(forms.ModelForm):
    class Meta:
        model = FAQ
        fields = ["question", "answer", "sort_order", "is_published"]
        widgets = {"answer": forms.Textarea(attrs={"rows": 6})}


class SiteSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            "business_name",
            "homepage_hero_title",
            "homepage_hero_copy",
            "services_intro_title",
            "services_intro_copy",
            "contact_email",
            "phone_number",
            "whatsapp_number",
            "facebook_url",
            "linkedin_url",
            "x_url",
        ]
