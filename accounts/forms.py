from __future__ import annotations

from django import forms
from django.contrib.auth import authenticate, password_validation
from django.contrib.auth.forms import ReadOnlyPasswordHashField
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import AccountStatus, Country, Profile, User, UserRole
from .validators import APPROVED_EMAIL_FORMAT_MESSAGE, validate_allowed_account_email


class EmailAuthenticationForm(forms.Form):
    email = forms.EmailField(error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE})
    password = forms.CharField(widget=forms.PasswordInput)

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user_cache = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = cleaned.get("email")
        password = cleaned.get("password")
        if email and password:
            self.user_cache = authenticate(self.request, username=email, password=password)
            if self.user_cache is None:
                raise ValidationError("Invalid email or password.")
            if not self.user_cache.is_active:
                raise ValidationError("This account is not active.")
        return cleaned

    def get_user(self):
        return self.user_cache


class RegistrationForm(forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField(error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE})
    phone_number = forms.CharField(
        max_length=20,
        help_text="Use international E.164 format with no spaces, for example +447700900000.",
    )
    country = forms.ChoiceField(choices=Country.choices)
    password1 = forms.CharField(widget=forms.PasswordInput)
    password2 = forms.CharField(widget=forms.PasswordInput)

    role = UserRole.CLIENT

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        validate_allowed_account_email(email)
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account already uses this email address.")
        return email

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"].strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format with no spaces, for example +447700900000.")
        return value

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Passwords do not match.")
        if password1:
            candidate = User(
                email=cleaned.get("email", ""),
                first_name=cleaned.get("first_name", ""),
                last_name=cleaned.get("last_name", ""),
            )
            password_validation.validate_password(password1, candidate)
        return cleaned

    def save(self):
        return User.objects.create_user(
            email=self.cleaned_data["email"],
            password=self.cleaned_data["password1"],
            first_name=self.cleaned_data["first_name"],
            last_name=self.cleaned_data["last_name"],
            phone_number=self.cleaned_data["phone_number"],
            country=self.cleaned_data["country"],
            role=self.role,
        )


class ClientRegistrationForm(RegistrationForm):
    role = UserRole.CLIENT


class WriterRegistrationForm(RegistrationForm):
    role = UserRole.WRITER


class ProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    country = forms.ChoiceField(choices=Country.choices)

    class Meta:
        model = Profile
        fields = [
            "address_line_1",
            "address_line_2",
            "city",
            "postal_code",
            "bio",
            "submission_workflow",
            "notification_email",
            "notification_messages",
        ]

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        for name in ("first_name", "last_name", "country"):
            self.fields[name].initial = getattr(user, name)
        if user.role != UserRole.WRITER:
            self.fields.pop("submission_workflow")

    def save(self, commit=True):
        profile = super().save(commit=False)
        for field in ("first_name", "last_name", "country"):
            setattr(self.user, field, self.cleaned_data[field])
        if commit:
            self.user.save()
            profile.save()
        return profile


class CloseAccountForm(forms.Form):
    confirmation = forms.CharField(max_length=12)

    def clean_confirmation(self):
        if self.cleaned_data["confirmation"].strip().upper() != "CLOSE":
            raise ValidationError("Enter CLOSE to confirm.")
        return "CLOSE"


class CurrentPasswordChangeForm(forms.Form):
    """Password change form that requires proof of the current credential."""

    current_password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    new_password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    confirm_password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise ValidationError("Your current password is incorrect.")
        return password

    def clean_new_password(self):
        password = self.cleaned_data["new_password"]
        password_validation.validate_password(password, self.user)
        return password

    def clean(self):
        cleaned = super().clean()
        new_password = cleaned.get("new_password")
        confirm_password = cleaned.get("confirm_password")
        if new_password and confirm_password and new_password != confirm_password:
            self.add_error("confirm_password", "The new passwords do not match.")
        return cleaned

    def save(self):
        self.user.set_password(self.cleaned_data["new_password"])
        self.user.save(update_fields=["password"])
        return self.user


class WriterTwoFactorSettingsForm(forms.Form):
    """Enable or disable writer email two-factor authentication deliberately."""

    enabled = forms.BooleanField(required=False, label="Require an email code after password sign-in")
    current_password = forms.CharField(
        label="Current password",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["enabled"].initial = user.profile.two_factor_enabled

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise ValidationError("Your current password is incorrect.")
        return password


class WriterTwoFactorCodeForm(forms.Form):
    code = forms.RegexField(
        regex=r"^\d{6}$",
        max_length=6,
        min_length=6,
        label="Authentication code",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
            }
        ),
        error_messages={"invalid": "Enter the six-digit authentication code."},
    )


class PhoneChangeRequestForm(forms.Form):
    """Collect proof of account ownership before issuing a phone-change code."""

    current_phone_number = forms.CharField(
        max_length=20,
        label="Current phone number",
        widget=forms.TextInput(attrs={"autocomplete": "tel"}),
    )
    new_phone_number = forms.CharField(
        max_length=20,
        label="New phone number",
        widget=forms.TextInput(attrs={"autocomplete": "tel"}),
        help_text="Use international E.164 format with no spaces, for example +447700900000.",
    )
    confirm_phone_number = forms.CharField(
        max_length=20,
        label="Confirm new phone number",
        widget=forms.TextInput(attrs={"autocomplete": "tel"}),
    )
    current_password = forms.CharField(
        label="Current password",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["current_phone_number"].initial = user.phone_number

    @staticmethod
    def _clean_e164(value):
        value = value.strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format with no spaces, for example +447700900000.")
        return value

    def clean_current_phone_number(self):
        value = self._clean_e164(self.cleaned_data["current_phone_number"])
        if value != self.user.phone_number:
            raise ValidationError("Enter the phone number currently saved on your account.")
        return value

    def clean_new_phone_number(self):
        value = self._clean_e164(self.cleaned_data["new_phone_number"])
        if value == self.user.phone_number:
            raise ValidationError("Choose a different phone number.")
        return value

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise ValidationError("Your current password is incorrect.")
        return password

    def clean(self):
        cleaned = super().clean()
        new_phone_number = cleaned.get("new_phone_number")
        confirm_phone_number = cleaned.get("confirm_phone_number")
        if new_phone_number and confirm_phone_number and new_phone_number != confirm_phone_number.strip():
            self.add_error("confirm_phone_number", "The new phone numbers do not match.")
        return cleaned


class PhoneChangeConfirmationForm(forms.Form):
    code = forms.RegexField(
        regex=r"^\d{6}$",
        max_length=6,
        min_length=6,
        label="Authentication code",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
            }
        ),
        error_messages={"invalid": "Enter the six-digit authentication code."},
    )


class EmailChangeRequestForm(forms.Form):
    """Require current account knowledge before sending a new-email challenge."""

    current_email = forms.EmailField(
        label="Current email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE},
    )
    new_email = forms.EmailField(
        label="New email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE},
    )
    confirm_new_email = forms.EmailField(
        label="Confirm new email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE},
    )
    current_password = forms.CharField(
        label="Current password", widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["current_email"].initial = user.email

    def clean_current_email(self):
        email = User.objects.normalize_email(self.cleaned_data["current_email"])
        if email.lower() != self.user.email.lower():
            raise ValidationError("Enter the email address currently saved on your account.")
        return email

    def clean_new_email(self):
        email = User.objects.normalize_email(self.cleaned_data["new_email"])
        validate_allowed_account_email(email)
        if email.lower() == self.user.email.lower():
            raise ValidationError("Choose a different email address.")
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise ValidationError("An account already uses this email address.")
        return email

    def clean_current_password(self):
        password = self.cleaned_data["current_password"]
        if not self.user.check_password(password):
            raise ValidationError("Your current password is incorrect.")
        return password

    def clean(self):
        cleaned = super().clean()
        new_email = cleaned.get("new_email")
        confirm_new_email = cleaned.get("confirm_new_email")
        if new_email and confirm_new_email and new_email.lower() != User.objects.normalize_email(confirm_new_email).lower():
            self.add_error("confirm_new_email", "The new email addresses do not match.")
        return cleaned


class EmailChangeConfirmationForm(forms.Form):
    code = forms.RegexField(
        regex=r"^\d{6}$",
        max_length=6,
        min_length=6,
        label="Authentication code",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
            }
        ),
        error_messages={"invalid": "Enter the six-digit authentication code."},
    )


class AdminDeleteWriterForm(forms.Form):
    confirmation = forms.CharField(max_length=12, help_text="Enter DELETE to permanently remove this unused writer account.")

    def clean_confirmation(self):
        if self.cleaned_data["confirmation"].strip().upper() != "DELETE":
            raise ValidationError("Enter DELETE to confirm.")
        return "DELETE"


class AdminWriterCreateForm(forms.Form):
    """Provision a writer account without allowing the administrator role to vary."""

    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField(error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE})
    phone_number = forms.CharField(max_length=20, help_text="Use international E.164 format with no spaces, for example +447700900000.")
    country = forms.ChoiceField(choices=Country.choices)
    password1 = forms.CharField(label="Temporary password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    password2 = forms.CharField(label="Confirm temporary password", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    status = forms.ChoiceField(choices=AccountStatus.choices, initial=AccountStatus.ACTIVE)
    is_email_verified = forms.BooleanField(required=False, label="Email address is verified")
    is_writer_approved = forms.BooleanField(required=False, label="Approve writer for assignments")

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        validate_allowed_account_email(email)
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account already uses this email address.")
        return email

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"].strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format with no spaces, for example +447700900000.")
        return value

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Passwords do not match.")
        if password1:
            candidate = User(
                email=cleaned.get("email", ""),
                first_name=cleaned.get("first_name", ""),
                last_name=cleaned.get("last_name", ""),
            )
            password_validation.validate_password(password1, candidate)
        if cleaned.get("is_writer_approved") and not cleaned.get("is_email_verified"):
            self.add_error("is_writer_approved", "Verify the email address before approving a writer.")
        return cleaned

    def save(self):
        status = self.cleaned_data["status"]
        approved = self.cleaned_data["is_writer_approved"]
        return User.objects.create_user(
            email=self.cleaned_data["email"],
            password=self.cleaned_data["password1"],
            first_name=self.cleaned_data["first_name"],
            last_name=self.cleaned_data["last_name"],
            phone_number=self.cleaned_data["phone_number"],
            country=self.cleaned_data["country"],
            role=UserRole.WRITER,
            status=status,
            is_active=status == AccountStatus.ACTIVE,
            is_email_verified=self.cleaned_data["is_email_verified"],
            is_writer_approved=approved,
            writer_approved_at=timezone.now() if approved else None,
        )


class AdminUserProfileForm(forms.ModelForm):
    """Administrator-facing identity, access, and profile editor for clients and writers."""

    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField(
        help_text=(
            "Approved formats include Gmail, Yahoo, Microsoft or Apple addresses, "
            "a business .com address, or an educational address."
        ),
        error_messages={"invalid": APPROVED_EMAIL_FORMAT_MESSAGE},
    )
    phone_number = forms.CharField(
        max_length=20,
        help_text="Use international E.164 format with no spaces, for example +447700900000.",
    )
    country = forms.ChoiceField(choices=Country.choices)
    status = forms.ChoiceField(choices=AccountStatus.choices)
    is_email_verified = forms.BooleanField(required=False, label="Email address is verified")
    is_writer_approved = forms.BooleanField(required=False, label="Approved for assignments")

    class Meta:
        model = Profile
        fields = [
            "address_line_1",
            "address_line_2",
            "city",
            "postal_code",
            "bio",
            "submission_workflow",
            "notification_email",
            "notification_messages",
        ]

    def __init__(self, *args, user, **kwargs):
        self.user = user
        self.email_changed = False
        super().__init__(*args, **kwargs)
        for name in ("first_name", "last_name", "email", "phone_number", "country", "status", "is_email_verified"):
            self.fields[name].initial = getattr(user, name)
        if user.role == UserRole.WRITER:
            self.fields["is_writer_approved"].initial = user.is_writer_approved
        else:
            self.fields.pop("is_writer_approved")
            self.fields.pop("submission_workflow")

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        current_email = self.user.email if self.user and self.user.pk else ""
        if email.lower() != current_email.lower():
            validate_allowed_account_email(email)
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise ValidationError("An account already uses this email address.")
        return email

    def clean_phone_number(self):
        value = self.cleaned_data["phone_number"].strip()
        if not value.startswith("+") or not value[1:].isdigit() or not 8 <= len(value) <= 15:
            raise ValidationError("Use international E.164 format with no spaces, for example +447700900000.")
        return value

    def clean(self):
        cleaned = super().clean()
        if (
            self.user.role == UserRole.WRITER
            and cleaned.get("is_writer_approved")
            and not cleaned.get("is_email_verified")
        ):
            self.add_error("is_writer_approved", "Verify the email address before approving a writer.")
        return cleaned

    def save(self, commit=True):
        profile = super().save(commit=False)
        self.email_changed = self.cleaned_data["email"].lower() != self.user.email.lower()
        for field in ("first_name", "last_name", "email", "phone_number", "country", "status"):
            setattr(self.user, field, self.cleaned_data[field])
        self.user.is_active = self.user.status == AccountStatus.ACTIVE
        # A replacement mailbox must prove ownership before it is trusted.
        self.user.is_email_verified = False if self.email_changed else self.cleaned_data["is_email_verified"]
        if self.user.role == UserRole.WRITER:
            approved = self.cleaned_data["is_writer_approved"]
            if approved and not self.user.is_writer_approved:
                self.user.writer_approved_at = timezone.now()
            elif not approved:
                self.user.writer_approved_at = None
            self.user.is_writer_approved = approved
        if commit:
            self.user.save()
            profile.save()
        return profile


class AdminUserCreateForm(forms.ModelForm):
    password1 = forms.CharField(widget=forms.PasswordInput)
    password2 = forms.CharField(widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ["email", "first_name", "last_name", "phone_number", "country", "role"]

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        validate_allowed_account_email(email)
        return email

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password1") != cleaned.get("password2"):
            self.add_error("password2", "Passwords do not match.")
        if cleaned.get("password1"):
            password_validation.validate_password(cleaned["password1"], self.instance)
        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class AdminUserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField(label="Password")

    class Meta:
        model = User
        fields = "__all__"

    def clean_password(self):
        return self.initial["password"]

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        current_email = self.instance.email if self.instance and self.instance.pk else ""
        if email.lower() != current_email.lower():
            validate_allowed_account_email(email)
        return email
