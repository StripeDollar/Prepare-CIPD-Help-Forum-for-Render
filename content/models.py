from __future__ import annotations

from pathlib import Path
import re

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import IntegrityError, models, transaction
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


PUBLIC_SLUG_MAX_LENGTH = 90


def public_slug_base(*, provider="", code="", title="", fallback="post"):
    """A short, readable web-address ending: provider, unit code, then the title.

    "CIPD", "5CO01" and "How to plan your assignment" become
    "cipd-5co01-how-to-plan-your-assignment". A word the title already
    contains is not repeated, and the result is cut at a word boundary so the
    address stays short and readable in search results.
    """

    title_slug = slugify(title or "")
    padded = f"-{title_slug}-"
    prefix = []
    provider_slug, code_slug = slugify(provider or ""), slugify(code or "")
    if provider_slug and code_slug.startswith(f"{provider_slug}-"):
        provider_slug = ""  # "CMI 501" already names the provider.
    for token_slug in (provider_slug, code_slug):
        if token_slug and f"-{token_slug}-" not in padded and token_slug not in prefix:
            prefix.append(token_slug)
    base = "-".join(part for part in (*prefix, title_slug) if part) or fallback
    if len(base) > PUBLIC_SLUG_MAX_LENGTH:
        base = base[:PUBLIC_SLUG_MAX_LENGTH].rsplit("-", 1)[0] or base[:PUBLIC_SLUG_MAX_LENGTH]
    return base.strip("-") or fallback


def unique_public_slug(model, kind, base, pk=None):
    """Add -2, -3 ... in posting order until the address is free.

    Addresses that once belonged to another published piece stay reserved, so
    an old link can never start pointing at different content.
    """

    def taken(candidate):
        if model.objects.exclude(pk=pk).filter(slug=candidate).exists():
            return True
        retired = RetiredSlug.objects.filter(kind=kind, slug=candidate)
        if pk is not None:
            retired = retired.exclude(object_id=pk)
        return retired.exists()

    candidate = base
    counter = 2
    while taken(candidate):
        suffix = f"-{counter}"
        candidate = f"{base[: PUBLIC_SLUG_MAX_LENGTH - len(suffix)].rstrip('-')}{suffix}"
        counter += 1
    return candidate


def _remember_retired_slug(instance, kind):
    """Keep a changed address working: the old one redirects to the new one."""

    if instance.pk is None:
        return
    previous = type(instance).objects.filter(pk=instance.pk).values_list("slug", flat=True).first()
    if previous and previous != instance.slug:
        RetiredSlug.objects.update_or_create(kind=kind, slug=previous, defaults={"object_id": instance.pk})
    # An item that takes back one of its own earlier addresses no longer needs the redirect.
    RetiredSlug.objects.filter(kind=kind, slug=instance.slug, object_id=instance.pk).delete()


def numbered_slug(number, words, max_length):
    """Put the publication number first: 12 and "cipd-5co01-plan" give "12-cipd-5co01-plan"."""

    prefix = f"{number}-"
    words = (words or "").strip("-")
    room = max_length - len(prefix)
    if len(words) > room:
        words = words[:room].rsplit("-", 1)[0] or words[:room]
    return f"{prefix}{words.strip('-')}" if words else str(number)


def _slug_words(instance, base):
    """The words after the number, dropping an automatic -2/-3 a draft may carry."""

    slug = instance.slug or ""
    if instance.public_number and slug.startswith(f"{instance.public_number}-"):
        slug = slug[len(f"{instance.public_number}-"):]
    if slug == base or re.fullmatch(re.escape(base) + r"-\d+", slug or ""):
        # The number already makes the address unique, so the dedupe suffix goes.
        return base
    return slug or base


def _assign_public_number(instance):
    """Give a piece the next number the first time it is published. It never changes."""

    if instance.public_number or instance.status != PublicationStatus.PUBLISHED:
        return
    highest = type(instance).objects.aggregate(models.Max("public_number"))["public_number__max"] or 0
    instance.public_number = highest + 1


def _save_with_public_number(instance, save, base, max_length, *args, **kwargs):
    """Save, numbering on first publication; retry if two publish at the same moment."""

    update_fields = kwargs.get("update_fields")
    if update_fields is not None:
        # Publishing views use update_fields. Persist generated numbers and URL
        # slugs together with status, or the redirect immediately points at a
        # URL that is not yet stored in the database.
        kwargs["update_fields"] = set(update_fields) | {"slug", "public_number"}

    for attempt in range(5):
        had_number = instance.public_number
        _assign_public_number(instance)
        if instance.public_number:
            instance.slug = numbered_slug(instance.public_number, _slug_words(instance, base), max_length)
        try:
            with transaction.atomic():
                _remember_retired_slug(instance, instance.slug_kind)
                return save(*args, **kwargs)
        except IntegrityError:
            if had_number or attempt == 4:
                raise
            instance.public_number = None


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

    def _same_unit_filter(self):
        """Lookup for other pieces on the same course unit, or None without a unit."""

        if self.unit_id:
            return {"unit_id": self.unit_id}
        code, name = self.unit_parts()
        if not self.course_level_id or not (code or name):
            return None
        lookup = {"course_level_id": self.course_level_id, "unit__isnull": True}
        if code:
            lookup["manual_unit_code__iexact"] = code
        else:
            lookup["manual_unit_name__iexact"] = name
        return lookup

    def published_on_same_unit(self, model=None):
        """Published pieces on this unit, oldest first, in the order they went live."""

        model = model or type(self)
        lookup = self._same_unit_filter()
        if lookup is None:
            return model.objects.none()
        return (
            model.objects.filter(status=PublicationStatus.PUBLISHED, **lookup)
            .select_related("course_level", "unit")
            .order_by("published_at", "pk")
        )

    def unit_sequence(self):
        """(position, total) of this piece among published pieces on its unit.

        The second article on 5CO01 is (2, 3) when three are live. Returns None
        when the piece has no unit or is not published.
        """

        if self.status != PublicationStatus.PUBLISHED or not self.pk:
            return None
        ordered = list(self.published_on_same_unit().values_list("pk", flat=True))
        if self.pk not in ordered:
            return None
        return ordered.index(self.pk) + 1, len(ordered)

    def public_page_title(self):
        """A browser and search-result title that differs between repeated pieces.

        Adds the unit code when the title does not show it, and a running
        number when an earlier published piece has exactly the same title, so
        search engines do not treat repeats of a unit as one duplicate page.
        """

        title = self.public_title()
        code, _ = self.unit_parts()
        if self.course_level_id and code and code.lower() not in title.lower():
            title = f"{title} ({self.course_level.provider} {code})"
        if self.pk and self.status == PublicationStatus.PUBLISHED and self.published_at:
            earlier = (
                type(self).objects.filter(status=PublicationStatus.PUBLISHED, **{self.title_field + "__iexact": self.public_title()})
                .exclude(pk=self.pk)
                .filter(models.Q(published_at__lt=self.published_at) | models.Q(published_at=self.published_at, pk__lt=self.pk))
                .count()
            )
            if earlier:
                title = f"{title} – {earlier + 1}"
        return title

    def help_contact_url(self):
        return f"{reverse('contact')}?{urlencode({'about': self.contact_reference()})}"


class PortfolioItem(PublicHelpLinksMixin, models.Model):
    course_level = models.ForeignKey(CourseLevel, on_delete=models.PROTECT, related_name="portfolio_items")
    unit = models.ForeignKey(CourseUnit, on_delete=models.PROTECT, null=True, blank=True, related_name="portfolio_items")
    manual_unit_code = models.CharField(max_length=32, blank=True)
    manual_unit_name = models.CharField(max_length=255, blank=True)
    assignment_title = models.CharField(max_length=255)
    # Keep the database column nullable so its unique index can be created
    # before the data migration fills every existing row. Model saves always
    # generate a slug before persisting an item.
    slug = models.SlugField(max_length=PUBLIC_SLUG_MAX_LENGTH, unique=True, blank=True, null=True)
    # 1 for the first example published, 2 for the next, and so on; shown at
    # the start of the web address and never reused or changed.
    public_number = models.PositiveIntegerField(null=True, blank=True, unique=True, editable=False)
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
    slug_kind = "portfolio"
    title_field = "assignment_title"

    def contact_reference_key(self):
        return self.pk

    def public_title(self):
        return self.assignment_title

    def get_absolute_url(self):
        return reverse("portfolio_detail", kwargs={"slug": self.slug})

    @property
    def unit_display(self):
        return _display_unit(self.unit, self.manual_unit_code, self.manual_unit_name)

    def slug_base(self):
        code, _ = self.unit_parts()
        provider = self.course_level.provider if self.course_level_id else ""
        return public_slug_base(provider=provider, code=code, title=self.assignment_title, fallback="example")

    def generated_slug(self):
        return unique_public_slug(type(self), self.slug_kind, self.slug_base(), self.pk)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.generated_slug()
        if self.status == PublicationStatus.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()
        return _save_with_public_number(
            self, super().save, self.slug_base(), PUBLIC_SLUG_MAX_LENGTH, *args, **kwargs
        )


class BlogPost(PublicHelpLinksMixin, models.Model):
    course_level = models.ForeignKey(CourseLevel, on_delete=models.SET_NULL, null=True, blank=True, related_name="blog_posts")
    unit = models.ForeignKey(CourseUnit, on_delete=models.SET_NULL, null=True, blank=True, related_name="blog_posts")
    manual_unit_code = models.CharField(max_length=32, blank=True)
    manual_unit_name = models.CharField(max_length=255, blank=True)
    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=280, unique=True)
    # 1 for the first article published, 2 for the next, and so on; shown at
    # the start of the web address and never reused or changed.
    public_number = models.PositiveIntegerField(null=True, blank=True, unique=True, editable=False)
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
    slug_kind = "blog"
    title_field = "title"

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
    def generated_slug(cls, title, pk=None, *, provider="", code=""):
        base = public_slug_base(provider=provider, code=code, title=title, fallback="post")
        return unique_public_slug(cls, cls.slug_kind, base, pk)

    def slug_base(self):
        code, _ = self.unit_parts()
        provider = self.course_level.provider if self.course_level_id else ""
        return public_slug_base(provider=provider, code=code, title=self.title, fallback="post")

    def save(self, *args, **kwargs):
        if not self.slug:
            code, _ = self.unit_parts()
            provider = self.course_level.provider if self.course_level_id else ""
            self.slug = self.generated_slug(self.title, self.pk, provider=provider, code=code)
        if self.status == PublicationStatus.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()
        return _save_with_public_number(self, super().save, self.slug_base(), 280, *args, **kwargs)


class RetiredSlug(models.Model):
    """A blog or portfolio web address that was replaced by a newer one.

    Visitors and search engines that follow the old address are sent to the
    current page with a permanent redirect, so its ranking carries over.
    """

    class Kind(models.TextChoices):
        BLOG = "blog", "Blog post"
        PORTFOLIO = "portfolio", "Portfolio example"

    kind = models.CharField(max_length=12, choices=Kind.choices)
    slug = models.SlugField(max_length=280)
    object_id = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "slug"], name="unique_retired_content_slug")]

    def __str__(self):
        return f"{self.kind}: {self.slug}"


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
