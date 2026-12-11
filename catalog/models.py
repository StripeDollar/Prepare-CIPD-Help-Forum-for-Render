from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse


class CourseProvider(models.TextChoices):
    CIPD = "CIPD", "Chartered Institute of Personnel and Development"
    CMI = "CMI", "Chartered Management Institute"
    CIPS = "CIPS", "Chartered Institute of Procurement & Supply"


VALID_LEVELS = {
    CourseProvider.CIPD: {3, 5, 7},
    CourseProvider.CMI: {2, 3, 4, 5, 6, 7, 8},
    CourseProvider.CIPS: {2, 3, 4, 5, 6},
}


class CourseLevel(models.Model):
    provider = models.CharField(max_length=4, choices=CourseProvider.choices)
    level = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=160, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["provider", "level"]
        constraints = [models.UniqueConstraint(fields=["provider", "level"], name="unique_provider_level")]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        return self.title or f"{self.provider} Level {self.level}"

    def get_absolute_url(self):
        return reverse(
            "catalog:level_detail",
            kwargs={"provider": self.provider.lower(), "number": self.level},
        )

    def clean(self):
        if self.provider in VALID_LEVELS and self.level not in VALID_LEVELS[self.provider]:
            allowed = ", ".join(str(item) for item in sorted(VALID_LEVELS[self.provider]))
            raise ValidationError({"level": f"{self.provider} supports levels: {allowed}."})


class CourseUnit(models.Model):
    course_level = models.ForeignKey(CourseLevel, on_delete=models.PROTECT, related_name="units")
    code = models.CharField(max_length=32)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["course_level__provider", "course_level__level", "code"]
        constraints = [models.UniqueConstraint(fields=["course_level", "code"], name="unique_unit_per_level")]
        indexes = [models.Index(fields=["code"]), models.Index(fields=["is_active"])]

    def __str__(self):
        return f"{self.course_level.display_name}: {self.code} - {self.name}"

