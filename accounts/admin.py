from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .forms import AdminUserChangeForm, AdminUserCreateForm
from .models import EmailChangeRequest, EmailVerificationToken, PhoneChangeRequest, Profile, User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    model = User
    add_form = AdminUserCreateForm
    form = AdminUserChangeForm
    ordering = ("email",)
    list_display = (
        "email",
        "full_name",
        "role",
        "account_code",
        "presence",
        "status",
        "is_email_verified",
        "is_writer_approved",
    )
    list_filter = ("role", "status", "is_email_verified", "is_writer_approved", "is_staff")
    search_fields = ("email", "first_name", "last_name", "account_code")
    fieldsets = (
        (None, {"fields": ("email", "password")} ),
        ("Personal information", {"fields": ("first_name", "last_name", "phone_number", "country", "account_code")} ),
        ("Access", {"fields": ("role", "status", "is_email_verified", "is_writer_approved", "writer_approved_at", "is_active", "is_staff", "is_superuser", "groups", "user_permissions")} ),
        ("Dates", {"fields": ("last_login", "last_seen_at", "date_joined", "updated_at")} ),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email", "first_name", "last_name", "phone_number", "country", "role", "password1", "password2")} ),)
    readonly_fields = ("account_code", "last_seen_at", "date_joined", "updated_at")

    @admin.display(description="Presence", ordering="last_seen_at")
    def presence(self, obj):
        return "Online" if obj.is_online else "Offline"

    def get_readonly_fields(self, request, obj=None):
        if obj is not None:
            return (*self.readonly_fields, "email", "phone_number")
        return self.readonly_fields


admin.site.register(Profile)
admin.site.register(EmailVerificationToken)


@admin.register(PhoneChangeRequest)
class PhoneChangeRequestAdmin(admin.ModelAdmin):
    list_display = ("user", "new_phone_number", "expires_at", "consumed_at", "created_at")
    list_filter = ("consumed_at",)
    search_fields = ("user__email", "new_phone_number")
    readonly_fields = ("user", "new_phone_number", "code_hash", "expires_at", "consumed_at", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(EmailChangeRequest)
class EmailChangeRequestAdmin(admin.ModelAdmin):
    list_display = ("user", "new_email", "expires_at", "consumed_at", "failed_attempts", "created_at")
    list_filter = ("consumed_at",)
    search_fields = ("user__email", "new_email")
    readonly_fields = ("user", "new_email", "code_hash", "expires_at", "consumed_at", "failed_attempts", "created_at")

    def has_add_permission(self, request):
        return False
