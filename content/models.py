from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.text import slugify

from accounts.models import Country
from catalog.course_picker import is_listed_cipd_unit
from catalog.models import CourseLevel, CourseUnit
from orders.models import Order


def validate_portfolio_document(upload):
    if upload.size > settings.MAX_UPLOAD_SIZE:
        raise ValidationError("This document is too large.")
    if Path(upload.name).suffix.lower() not in {".pdf", ".docx"}:
        raise ValidationError("Portfolio previews accept PDF or DOCX documents only.")
    return upload


def validate_blog_document(upload):
    if upload.size > settings.MAX_UPLOAD_SIZE:
        raise ValidationError("This document is too large.")
    if Path(upload.name).suffix.lower() not in {".pdf", ".docx"}:
        raise ValidationError("Blog document previews accept PDF or DOCX files only.")
    return upload


class PublicationStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    PUBLISHED = "published", "Published"
    ARCHIVED = "archived", "Archived"


def _display_unit(unit, manual_code, manual_name):
    if unit:
        return f"{unit.code} - {unit.name}"
    if manual_code and manual_name:
        return f"{manual_code} - {manual_name}"
    return manual_name or manual_code


def _validate_course_unit_selection(instance, *, allow_uncategorized):
    errors = {}
    manual_code = (instance.manual_unit_code or "").strip().upper()
    manual_name = (instance.manual_unit_name or "").strip()
    manual_entered = bool(manual_code or manual_name)

    if instance.course_level_id:
        if instance.unit_id:
            if instance.unit.course_level_id != instance.course_level_id:
                errors["unit"] = "The unit must belong to the selected course level."
            elif not is_listed_cipd_unit(instance.unit):
                errors["unit"] = "Choose a suggested unit or enter the unit manually."
            elif manual_entered:
                errors["unit"] = "Choose a suggested unit or enter a unit manually, not both."
        elif not manual_name:
            errors["manual_unit_name"] = "Enter a unit for the selected course level."
    elif instance.unit_id or manual_entered:
        errors["course_level"] = "Choose a course level before entering a unit."
    elif not allow_uncategorized:
        errors["course_level"] = "Choose a course level."

    if manual_code and not manual_name:
        errors["manual_unit_name"] = "Enter the unit name when using a manual unit."

    if errors:
        raise ValidationError(errors)


def sentence_case(text):
    """Capitalise only the first word; keep acronyms and codes ("HR", "5CO03") as written."""

    words = (text or "").split()
    if not words:
        return ""
    shouting = all(not any(ch.islower() for ch in word) for word in words)
    result = []
    for index, word in enumerate(words):
        letters = [ch for ch in word if ch.isalpha()]
        is_code = any(ch.isdigit() for ch in word)
        is_acronym = not shouting and len(letters) >= 2 and all(ch.isupper() for ch in letters)
        if is_code or is_acronym:
            result.append(word)
        elif index == 0:
            result.append(word[:1].upper() + word[1:].lower())
        else:
            result.append(word.lower())
    return " ".join(result)


class PublicHelpLinksMixin:
    """Links that turn a published article or example into a next step.

    "Order Now" opens the public order form with the same provider, level and
    unit already chosen; "Contact for help" opens the contact form with a short,
    editable message that names the published piece. Both only ever carry
    catalogue values, never free text from the request.
    """

    contact_reference_kind = ""

    def course_label(self):
        if not self.course_level_id:
            return ""
        return f"{self.course_level.provider} Level {self.course_level.level}"

    def unit_parts(self):
        if self.unit_id:
            return self.unit.code, self.unit.name
        return (self.manual_unit_code or "").strip(), (self.manual_unit_name or "").strip()

    def similar_work_order_url(self):
        url = reverse("place_order")
        if not self.course_level_id:
            return url
        params = {"provider": self.course_level.provider, "level": self.course_level.level}
        code, name = self.unit_parts()
        if code:
            params["unit"] = code
        if name:
            params["unit_name"] = name
        return f"{url}?{urlencode(params)}"

    def document_label(self):
        """Course, unit code and unit name, e.g. "CIPD 5CO03 Professional behaviours and valuing people".

        Falls back to "CIPD Level 5" without a unit, and to "" without a course.
        """

        if not self.course_level_id:
            return ""
        code, name = self.unit_parts()
        if not (code or name):
            return self.course_label()
        return " ".join(part for part in (self.course_level.provider, code, sentence_case(name)) if part)

    def contact_reference(self):
        return f"{self.contact_reference_kind}-{self.contact_reference_key()}"

    def help_contact_url(self):
        return f"{reverse('contact')}?{urlencode({'about': self.contact_reference()})}"


class PortfolioItem(PublicHelpLinksMixin, models.Model):
    course_level = models.ForeignKey(CourseLevel, on_delete=models.PROTECT, related_name="portfolio_items")
    unit = models.ForeignKey(CourseUnit, on_delete=models.PROTECT, null=True, blank=True, related_name="portfolio_items")
    manual_unit_code = models.CharField(max_length=32, blank=True)
    manual_unit_name = models.CharField(max_length=255, blank=True)
    assignment_title = models.CharField(max_length=255)
    description = models.TextField(max_length=5000)
    document = models.FileField(upload_to="portfolio/%Y/%m/", validators=[validate_portfolio_document])
    status = models.CharField(max_length=12, choices=PublicationStatus.choices, default=PublicationStatus.DRAFT)
    sort_order = models.PositiveIntegerField(default=0)
    published_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="portfolio_items")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "-published_at", "-created_at"]

    def __str__(self):
        return self.assignment_title

    def clean(self):
        _validate_course_unit_selection(self, allow_uncategorized=False)

    contact_reference_kind = "portfolio"

    def contact_reference_key(self):
        return self.pk

    def public_title(self):
        return self.assignment_title

    def get_absolute_url(self):
        return reverse("portfolio_detail", kwargs={"pk": self.pk})

    @property
    def unit_display(self):
        return _display_unit(self.unit, self.manual_unit_code, self.manual_unit_name)

    def save(self, *args, **kwargs):
        if self.status == PublicationStatus.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()
        super().save(*args, **kwargs)


class BlogPost(PublicHelpLinksMixin, models.Model):
    course_level = models.ForeignKey(CourseLevel, on_delete=models.SET_NULL, null=True, blank=True, related_name="blog_posts")
    unit = models.ForeignKey(CourseUnit, on_delete=models.SET_NULL, null=True, blank=True, related_name="blog_posts")
    manual_unit_code = models.CharField(max_length=32, blank=True)
    manual_unit_name = models.CharField(max_length=255, blank=True)
    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=280, unique=True)
    excerpt = models.CharField(max_length=500, blank=True)
    body = models.TextField()
    featured_image = models.ImageField(upload_to="blogs/%Y/%m/", blank=True)
    document = models.FileField(
        upload_to="blog-documents/%Y/%m/",
        blank=True,
        validators=[validate_blog_document],
    )
    status = models.CharField(max_length=12, choices=PublicationStatus.choices, default=PublicationStatus.DRAFT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="blog_posts")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-published_at", "-created_at"]
        indexes = [models.Index(fields=["status", "published_at"])]

    def __str__(self):
        return self.title

    def clean(self):
        _validate_course_unit_selection(self, allow_uncategorized=True)

    contact_reference_kind = "blog"

    def contact_reference_key(self):
        return self.slug

    def public_title(self):
        return self.title

    def get_absolute_url(self):
        return reverse("blog_detail", kwargs={"slug": self.slug})

    @property
    def unit_display(self):
        return _display_unit(self.unit, self.manual_unit_code, self.manual_unit_name)

    @classmethod
    def generated_slug(cls, title, pk=None):
        base_slug = slugify(title)[:260] or "post"
        candidate = base_slug
        counter = 2
        existing = cls.objects.exclude(pk=pk)
        while existing.filter(slug=candidate).exists():
            candidate = f"{base_slug[:250]}-{counter}"
            counter += 1
        return candidate

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.generated_slug(self.title, self.pk)
        if self.status == PublicationStatus.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()
        super().save(*args, **kwargs)


class Review(models.Model):
    """A learner's star rating and feedback for one completed order.

    A learner's review is published as soon as it is submitted; no administrator
    approval is needed. The learner cannot change it afterwards. Administrators
    may still edit, hide or remove it; the order itself is never changed by a
    review.
    """

    class Status(models.TextChoices):
        # "pending" is kept as the stored value for older rows; it now only
        # means an administrator chose to hide the review.
        PENDING = "pending", "Hidden"
        APPROVED = "approved", "Published"
        REJECTED = "rejected", "Rejected"

    order = models.OneToOneField(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name="review")
    client = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="reviews")
    # The writer who delivered the order when the review was written. Kept on
    # the review so a later reassignment cannot move the rating to someone else.
    writer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_reviews",
    )
    client_name = models.CharField(max_length=305, blank=True)
    country = models.CharField(max_length=2, choices=Country.choices)
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    feedback_title = models.CharField(max_length=180, default="Learner feedback")
    body = models.TextField(max_length=3000)
    anonymise_client = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.APPROVED)
    featured = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-featured", "-created_at"]
        indexes = [models.Index(fields=["status", "featured"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name="review_rating_between_1_and_5",
            )
        ]

    def __str__(self):
        return f"{self.rating}/5 review"

    @property
    def display_name(self):
        if self.anonymise_client:
            return "Verified client"
        return self.client_name or (self.client.full_name if self.client else "Client")

    @property
    def display_initials(self):
        return "".join(part[:1].upper() for part in self.display_name.split()[:2]) or "LC"

    @property
    def country_flag(self):
        code = (self.country or "").upper()
        if len(code) != 2 or not code.isalpha():
            return ""
        return "".join(chr(127397 + ord(letter)) for letter in code)

    @property
    def filled_star_range(self):
        return range(min(max(int(self.rating or 0), 0), 5))

    @property
    def empty_star_range(self):
        return range(5 - len(self.filled_star_range))

    def clean(self):
        if self.order_id and self.client_id and self.order.client_id != self.client_id:
            raise ValidationError({"client": "The review client must own the related order."})
        # Only a new review needs a completed order. A later revision request
        # moves the order back into progress but never changes the review, and
        # administrators must still be able to edit it.
        if self._state.adding and self.order_id and self.order.status != Order.Status.COMPLETED:
            raise ValidationError({"order": "Reviews can only be submitted for completed orders."})

    def save(self, *args, **kwargs):
        if self.client_id:
            self.client_name = self.client.full_name
            self.country = self.client.country
        super().save(*args, **kwargs)


class WriterFeedback(models.Model):
    """The writer's star rating and feedback for the learner on one order.

    A writer can only leave this after the learner has reviewed the order, and
    cannot change it afterwards. It is shown to the learner and to
    administrators; it is never published on the public website.
    """

    order = models.OneToOneField(Order, on_delete=models.SET_NULL, null=True, blank=True, related_name="writer_feedback")
    writer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="given_client_feedback",
    )
    client = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_writer_feedback",
    )
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name="writer_feedback_rating_between_1_and_5",
            )
        ]

    def __str__(self):
        return f"{self.rating}/5 writer feedback"

    @property
    def filled_star_range(self):
        return range(min(max(int(self.rating or 0), 0), 5))

    @property
    def empty_star_range(self):
        return range(5 - len(self.filled_star_range))


class FAQ(models.Model):
    question = models.CharField(max_length=255)
    answer = models.TextField()
    sort_order = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "question"]

    def __str__(self):
        return self.question


class SiteSettings(models.Model):
    """Single record for public contact and social-media details."""

    business_name = models.CharField(max_length=150, default="CIPD Help Forum")
    homepage_hero_title = models.CharField(max_length=220, blank=True)
    homepage_hero_copy = models.TextField(max_length=700, blank=True)
    services_intro_title = models.CharField(max_length=220, blank=True)
    services_intro_copy = models.TextField(max_length=700, blank=True)
    contact_email = models.EmailField(blank=True)
    phone_number = models.CharField(max_length=20, blank=True)
    whatsapp_number = models.CharField(max_length=20, blank=True)
    facebook_url = models.URLField(blank=True)
    linkedin_url = models.URLField(blank=True)
    x_url = models.URLField(blank=True, verbose_name="X profile URL")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "site settings"

    @classmethod
    def current(cls):
        settings, _ = cls.objects.get_or_create(pk=1)
        return settings

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        cache.delete("content.public-site-context:v1")
