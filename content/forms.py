from django import forms
from django.core.exceptions import ValidationError

from catalog.course_picker import CourseUnitSelectionMixin

from .document_previews import DocumentPreviewError, preview_page_count
from .models import BlogPost, FAQ, PortfolioItem, RetiredSlug, Review, SiteSettings, WriterFeedback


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


class PublicAddressMixin:
    """Shared check for the editable part of a blog or portfolio web address."""

    def clean_slug(self):
        slug = (self.cleaned_data.get("slug") or "").strip().lower()
        if not slug:
            return slug
        model = self._meta.model
        retired = RetiredSlug.objects.filter(kind=model.slug_kind, slug=slug)
        if self.instance.pk:
            retired = retired.exclude(object_id=self.instance.pk)
        if retired.exists():
            raise ValidationError("This web address was used by another page before. Choose a different one.")
        return slug


SLUG_HELP = (
    "Optional. Leave blank to build it from the course, unit code and title. "
    "When published, the next number is added at the start automatically, in posting order "
    "(1 for the first, 2 for the next), so every post keeps its own address even on the same unit. "
    "If you change it later, the old address keeps working and sends visitors here."
)


class PortfolioItemForm(PublicAddressMixin, ContentCourseUnitSelectionForm):
    class Meta:
        model = PortfolioItem
        fields = [
            "course_level",
            "unit",
            "manual_unit_code",
            "manual_unit_name",
            "assignment_title",
            "slug",
            "description",
            "document",
            "status",
            "sort_order",
        ]
        labels = {"slug": "Web address ending"}
        help_texts = {"slug": SLUG_HELP}
        widgets = {"slug": forms.TextInput(attrs={"placeholder": "cipd-5co01-people-practice-report"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False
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


class BlogPostForm(PublicAddressMixin, ContentCourseUnitSelectionForm):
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
            "body",
            "featured_image",
            "document",
            "status",
        ]
        # Labels, examples and guidance only: validation and saving are unchanged.
        labels = {
            "course_level": "Course level",
            "title": "Post title",
            "slug": "Web address ending",
            "body": "Article text",
            "featured_image": "Cover image",
            "document": "Attached document",
            "status": "Visibility",
        }
        help_texts = {
            "title": "The headline readers see on the Blog page and in search results.",
            "slug": (
                "The last part of the post's link, e.g. cipdhelpforum.com/blog/12-cipd-5co01-how-to-plan/. "
                + SLUG_HELP
            ),
            "body": "Write the full article. Leave a blank line between paragraphs; single line breaks are kept.",
            "featured_image": "Optional picture shown on the post's card on the Blog page. A landscape JPG or PNG, about 1200 × 675 pixels, works best.",
            "document": "Optional PDF or DOCX. Published documents are displayed as watermarked image pages instead of source documents.",
            "status": (
                "Draft keeps the post private. Published shows it on the public Blog page. "
                "Archived removes it from public view without deleting it."
            ),
        }
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "e.g. How to plan your CIPD 5CO01 assignment"}),
            "slug": forms.TextInput(attrs={"placeholder": "cipd-5co01-how-to-plan-your-assignment"}),
            "body": forms.Textarea(
                attrs={"rows": 14, "placeholder": "Start with a short introduction, then cover each point in its own paragraph."}
            ),
        }

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)
        # The model generates a collision-safe slug when the field is blank.
        self.fields["slug"].required = False
        if "course_level" in self.fields:
            self.fields["course_level"].empty_label = "General post (no course level)"
        self.fields["featured_image"].widget.attrs.setdefault("accept", "image/*")
        self.fields["document"].widget.attrs.setdefault(
            "accept",
            ".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        for name, field in self.fields.items():
            if field.help_text and name in self.Meta.help_texts:
                field.widget.attrs["aria-describedby"] = f"id_{name}_help"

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
        error_messages={"required": "Choose a star rating from 1 to 5."},
    )

    class Meta:
        model = Review
        fields = ["rating", "feedback_title", "body", "anonymise_client"]
        labels = {
            "feedback_title": "Review headline",
            "body": "Your feedback",
        }
        help_texts = {
            "feedback_title": "A short summary, for example \"Clear, well-referenced work\".",
            "body": "What went well, and what could be better? Please do not include personal details.",
        }
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}


class WriterFeedbackForm(forms.ModelForm):
    rating = forms.IntegerField(
        min_value=1,
        max_value=5,
        label="Your rating of the learner",
        widget=forms.HiddenInput(),
        error_messages={"required": "Choose a star rating from 1 to 5."},
    )

    class Meta:
        model = WriterFeedback
        fields = ["rating", "body"]
        labels = {"body": "Your feedback"}
        help_texts = {
            "body": "For example: how clear the brief was, how quickly questions were answered, and how easy the learner was to work with.",
        }
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}


class AdminWriterFeedbackForm(forms.ModelForm):
    class Meta:
        model = WriterFeedback
        fields = ["rating", "body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}


class AdminReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ["client_name", "country", "rating", "feedback_title", "body", "anonymise_client", "status", "featured"]
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("featured") and cleaned.get("status") != Review.Status.APPROVED:
            self.add_error("featured", "Only published reviews can be featured.")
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
        # Labels, examples and guidance only: field names, limits and saving are unchanged.
        labels = {
            "business_name": "Business name",
            "homepage_hero_title": "Homepage main headline",
            "homepage_hero_copy": "Homepage introduction text",
            "services_intro_title": "Services page headline",
            "services_intro_copy": "Services page introduction text",
            "contact_email": "Support email address",
            "phone_number": "Support phone number",
            "whatsapp_number": "WhatsApp number",
            "facebook_url": "Facebook page link",
            "linkedin_url": "LinkedIn page link",
            "x_url": "X (Twitter) profile link",
        }
        help_texts = {
            "business_name": "Your trading name, for example CIPD Help Forum. Up to 150 characters.",
            "homepage_hero_title": (
                "The large heading visitors see first at the top of the home page. Up to 220 characters. "
                "Leave blank to keep the standard headline shown in the box."
            ),
            "homepage_hero_copy": (
                "One or two sentences shown under the homepage headline. Up to 700 characters. "
                "Leave blank to keep the standard text shown in the box."
            ),
            "services_intro_title": (
                "The main heading at the top of the Services page. Up to 220 characters. "
                "Leave blank to keep the standard heading shown in the box."
            ),
            "services_intro_copy": (
                "A short paragraph under the Services page heading. Up to 700 characters. "
                "Leave blank to keep the standard text shown in the box."
            ),
            "contact_email": (
                "Shown in the website header, on the Contact page and in the policies. "
                "Leave blank to use support@cipdhelpforum.com."
            ),
            "phone_number": (
                "Shown in the website footer. Start with the country code, for example +44 7446 981582. "
                "Up to 20 characters."
            ),
            "whatsapp_number": (
                "Every WhatsApp button on the website opens a chat with this number. Start with the country code, "
                "for example +447446981582. Up to 20 characters."
            ),
            "facebook_url": "The full web address of your Facebook page, starting with https://",
            "linkedin_url": "The full web address of your LinkedIn page, starting with https://",
            "x_url": "The full web address of your X profile, starting with https://",
        }
        widgets = {
            "business_name": forms.TextInput(attrs={"placeholder": "CIPD Help Forum"}),
            "homepage_hero_title": forms.TextInput(
                attrs={"placeholder": "CIPD, CMI and CIPS assignment support for professional learners."}
            ),
            "homepage_hero_copy": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": (
                        "Specialist writing support for CIPD, CMI and CIPS learners. Get a transparent quote, "
                        "share your brief securely, and keep every stage of your order in view."
                    ),
                }
            ),
            "services_intro_title": forms.TextInput(
                attrs={"placeholder": "Course-aware writing support, from quotation to delivery."}
            ),
            "services_intro_copy": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": (
                        "A practical service for CIPD, CMI and CIPS learners who need an organised, "
                        "confidential way to scope and manage academic work."
                    ),
                }
            ),
            "contact_email": forms.EmailInput(
                attrs={"placeholder": "support@cipdhelpforum.com", "autocomplete": "email"}
            ),
            "phone_number": forms.TextInput(
                attrs={"placeholder": "+44 7446 981582", "inputmode": "tel", "autocomplete": "tel"}
            ),
            "whatsapp_number": forms.TextInput(
                attrs={"placeholder": "+447446981582", "inputmode": "tel", "autocomplete": "tel"}
            ),
            "facebook_url": forms.URLInput(attrs={"placeholder": "https://www.facebook.com/your-page"}),
            "linkedin_url": forms.URLInput(attrs={"placeholder": "https://www.linkedin.com/company/your-page"}),
            "x_url": forms.URLInput(attrs={"placeholder": "https://x.com/your-profile"}),
        }

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)
        for name, field in self.fields.items():
            if field.help_text:
                field.widget.attrs["aria-describedby"] = f"id_{name}_help"
