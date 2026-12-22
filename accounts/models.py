from __future__ import annotations

import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.utils import timezone
import pycountry


class Country:
    """ISO 3166-1 alpha-2 countries used consistently across the platform."""

    UNITED_KINGDOM = "GB"
    UNITED_ARAB_EMIRATES = "AE"
    SAUDI_ARABIA = "SA"
    QATAR = "QA"
    BAHRAIN = "BH"
    JORDAN = "JO"
    OMAN = "OM"
    IRELAND = "IE"
    EGYPT = "EG"
    KUWAIT = "KW"

    choices = tuple(sorted(((country.alpha_2, country.name) for country in pycountry.countries), key=lambda item: item[1]))
    values = tuple(code for code, _ in choices)


class UserRole(models.TextChoices):
    ADMIN = "admin", "Administrator"
    WRITER = "writer", "Writer"
    CLIENT = "client", "Client"


class AccountStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    SUSPENDED = "suspended", "Suspended"
    CLOSED = "closed", "Closed"


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        extra_fields.setdefault("role", UserRole.CLIENT)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", UserRole.ADMIN)
        extra_fields.setdefault("is_email_verified", True)
        if not extra_fields.get("is_staff"):
            raise ValueError("Superuser must have is_staff=True.")
        if not extra_fields.get("is_superuser"):
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Email-first account shared by administrators, writers, and clients."""

    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=150)
    last_name = models.CharField(max_length=150)
    phone_number = models.CharField(
        max_length=20,
        validators=[RegexValidator(r"^\+[1-9]\d{7,14}$", "Use international E.164 format with no spaces, for example +447700900000.")],
    )
    country = models.CharField(max_length=2, choices=Country.choices)
    role = models.CharField(max_length=12, choices=UserRole.choices, default=UserRole.CLIENT)
    status = models.CharField(max_length=12, choices=AccountStatus.choices, default=AccountStatus.ACTIVE)
    account_code = models.CharField(max_length=16, unique=True, null=True, blank=True, editable=False)
    is_email_verified = models.BooleanField(default=False)
    is_writer_approved = models.BooleanField(default=False)
    writer_approved_at = models.DateTimeField(null=True, blank=True)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now)
    # Updated by middleware at a short, configurable interval instead of on
    # every request. It is an operational presence signal, not an audit log.
    last_seen_at = models.DateTimeField(null=True, blank=True, db_index=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name", "phone_number", "country"]

    class Meta:
        ordering = ["-date_joined"]
        indexes = [models.Index(fields=["role", "status"]), models.Index(fields=["country"])]

    def __str__(self):
        return self.email

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def country_flag_code(self):
        """A stable ISO code the presentation layer can map to a flag asset."""
        return self.country.lower()

    @property
    def is_administrator(self):
        return self.role == UserRole.ADMIN or self.is_superuser

    @property
    def can_work_on_orders(self):
        """Whether this writer may see, bid for, take or be given open orders.

        One rule shared by every page and action, so a writer whose approval
        was removed, whose replacement email is not yet verified, or whose
        account is suspended loses marketplace access everywhere at once.
        """

        return bool(
            self.role == UserRole.WRITER
            and self.is_active
            and self.is_email_verified
            and self.is_writer_approved
        )

    @property
    def is_online(self):
        """Whether this account has used the application within the presence window."""

        if not self.is_active or self.status != AccountStatus.ACTIVE or self.last_seen_at is None:
            return False
        timeout_seconds = max(int(getattr(settings, "USER_PRESENCE_TIMEOUT_SECONDS", 300)), 1)
        return self.last_seen_at >= timezone.now() - timedelta(seconds=timeout_seconds)

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.__class__.objects.normalize_email(self.email)
        is_new = self._state.adding
        super().save(*args, **kwargs)
        if is_new and self.role in {UserRole.WRITER, UserRole.CLIENT} and not self.account_code:
            prefix = "WRT" if self.role == UserRole.WRITER else "CLI"
            self.account_code = f"{prefix}-{self.pk:06d}"
            type(self).objects.filter(pk=self.pk, account_code__isnull=True).update(account_code=self.account_code)

    def suspend(self):
        self.status = AccountStatus.SUSPENDED
        self.is_active = False
        self.save(update_fields=["status", "is_active", "updated_at"])

    def close(self):
        self.status = AccountStatus.CLOSED
        self.is_active = False
        self.save(update_fields=["status", "is_active", "updated_at"])


class Profile(models.Model):
    class SubmissionWorkflow(models.TextChoices):
        ADMIN_REVIEW = "admin_review", "Upload work to Admin"
        DIRECT_CLIENT = "direct_client", "Direct delivery to Client"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    address_line_1 = models.CharField(max_length=255, blank=True)
    address_line_2 = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=24, blank=True)
    bio = models.TextField(blank=True, max_length=1500)
    submission_workflow = models.CharField(
        max_length=20,
        choices=SubmissionWorkflow.choices,
        default=SubmissionWorkflow.ADMIN_REVIEW,
    )
    notification_email = models.BooleanField(default=True)
    notification_messages = models.BooleanField(default=True)
    two_factor_enabled = models.BooleanField(default=False)
    contact_change_verification_requested_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Profile for {self.user.email}"


class WriterTwoFactorChallenge(models.Model):
    """One-time, email-delivered second factor for a writer sign-in.

    Challenges are bound to a server-side nonce kept in the anonymous session;
    the nonce itself is stored only as a hash.  This prevents a code from one
    browser session being replayed from another session.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="writer_two_factor_challenges")
    session_nonce_hash = models.CharField(max_length=128)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "expires_at"], name="accounts_wr_user_id_c33759_idx")]
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, user, session_nonce):
        """Replace prior active challenges and return a new six-digit code."""

        now = timezone.now()
        code = f"{secrets.randbelow(1_000_000):06d}"
        cls.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=now)
        return cls.objects.create(
            user=user,
            session_nonce_hash=make_password(session_nonce),
            code_hash=make_password(code),
            expires_at=now + timedelta(minutes=settings.WRITER_TWO_FACTOR_CODE_TTL_MINUTES),
        ), code

    @classmethod
    @transaction.atomic
    def consume(cls, user, session_nonce, code):
        """Return a status rather than exposing whether a challenge exists."""

        challenge = (
            cls.objects.select_for_update()
            .filter(user=user, consumed_at__isnull=True, expires_at__gt=timezone.now())
            .order_by("-created_at")
            .first()
        )
        if challenge is None:
            return None, "missing"
        if not check_password(session_nonce, challenge.session_nonce_hash) or not check_password(code, challenge.code_hash):
            challenge.failed_attempts += 1
            updates = ["failed_attempts"]
            if challenge.failed_attempts >= settings.WRITER_TWO_FACTOR_CODE_MAX_ATTEMPTS:
                challenge.consumed_at = timezone.now()
                updates.append("consumed_at")
                status = "locked"
            else:
                status = "invalid"
            challenge.save(update_fields=updates)
            return None, status
        challenge.consumed_at = timezone.now()
        challenge.save(update_fields=["consumed_at"])
        return challenge, "confirmed"


class EmailVerificationToken(models.Model):
    """Single-use, hashed verification tokens; raw values are never stored."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="verification_tokens")
    token_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "expires_at"])]

    @classmethod
    def issue(cls, user):
        raw_token = secrets.token_urlsafe(32)
        cls.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=timezone.now())
        record = cls.objects.create(
            user=user,
            token_hash=make_password(raw_token),
            expires_at=timezone.now() + timedelta(hours=settings.EMAIL_VERIFICATION_TTL_HOURS),
        )
        return record, raw_token

    @classmethod
    @transaction.atomic
    def consume(cls, user, raw_token):
        candidates = cls.objects.select_for_update().filter(
            user=user,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        )
        for record in candidates:
            if check_password(raw_token, record.token_hash):
                record.consumed_at = timezone.now()
                record.save(update_fields=["consumed_at"])
                user.is_email_verified = True
                user.save(update_fields=["is_email_verified", "updated_at"])
                return True
        return False


class PhoneChangeRequest(models.Model):
    """A short-lived, single-use challenge before replacing a phone number.

    The challenge is deliberately delivered to the account's existing verified
    email address. We never send an authentication code to the proposed number,
    because that number is not trusted until the change is confirmed.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="phone_change_requests")
    new_phone_number = models.CharField(
        max_length=20,
        validators=[RegexValidator(r"^\+[1-9]\d{7,14}$", "Use international E.164 format with no spaces, for example +447700900000.")],
    )
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "expires_at"], name="accounts_ph_user_id_76caf9_idx")]
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, user, new_phone_number):
        """Issue a code and invalidate every older unconsumed request."""
        now = timezone.now()
        code = f"{secrets.randbelow(1_000_000):06d}"
        cls.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=now)
        request = cls.objects.create(
            user=user,
            new_phone_number=new_phone_number,
            code_hash=make_password(code),
            expires_at=now + timedelta(minutes=settings.PHONE_CHANGE_CODE_TTL_MINUTES),
        )
        return request, code

    @classmethod
    def active_for(cls, user):
        return cls.objects.filter(
            user=user,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()

    @classmethod
    @transaction.atomic
    def consume(cls, user, code):
        """Consume only the active request if its hashed code matches."""
        request = cls.objects.select_for_update().filter(
            user=user,
            consumed_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if request and check_password(code, request.code_hash):
            request.consumed_at = timezone.now()
            request.save(update_fields=["consumed_at"])
            return request
        if request:
            request.failed_attempts += 1
            updates = ["failed_attempts"]
            if request.failed_attempts >= settings.PHONE_CHANGE_CODE_MAX_ATTEMPTS:
                request.consumed_at = timezone.now()
                updates.append("consumed_at")
            request.save(update_fields=updates)
        return None


class EmailChangeRequest(models.Model):
    """A short-lived, single-use challenge before replacing an account email."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="email_change_requests")
    new_email = models.EmailField()
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "expires_at"], name="accounts_em_user_id_0e4f0d_idx"),
            models.Index(fields=["new_email", "expires_at"], name="accounts_em_new_ema_bec65c_idx"),
        ]
        ordering = ["-created_at"]

    @classmethod
    def issue(cls, user, new_email):
        """Issue a code and invalidate all older unconsumed requests for the user."""

        now = timezone.now()
        code = f"{secrets.randbelow(1_000_000):06d}"
        cls.objects.filter(user=user, consumed_at__isnull=True).update(consumed_at=now)
        request = cls.objects.create(
            user=user,
            new_email=new_email,
            code_hash=make_password(code),
            expires_at=now + timedelta(minutes=settings.EMAIL_CHANGE_CODE_TTL_MINUTES),
        )
        return request, code

    @classmethod
    def active_for(cls, user):
        return (
            cls.objects.filter(
                user=user,
                consumed_at__isnull=True,
                expires_at__gt=timezone.now(),
            )
            .order_by("-created_at")
            .first()
        )

    @classmethod
    @transaction.atomic
    def consume(cls, user, code):
        """Validate a code once, applying a small cap to guessing attempts."""

        request = (
            cls.objects.select_for_update()
            .filter(
                user=user,
                consumed_at__isnull=True,
                expires_at__gt=timezone.now(),
            )
            .order_by("-created_at")
            .first()
        )
        if request is None:
            return None, "missing"
        if not check_password(code, request.code_hash):
            request.failed_attempts += 1
            if request.failed_attempts >= settings.EMAIL_CHANGE_CODE_MAX_ATTEMPTS:
                request.consumed_at = timezone.now()
                outcome = "locked"
                request.save(update_fields=["failed_attempts", "consumed_at"])
            else:
                outcome = "invalid"
                request.save(update_fields=["failed_attempts"])
            return None, outcome

        request.consumed_at = timezone.now()
        request.save(update_fields=["consumed_at"])
        return request, "confirmed"
