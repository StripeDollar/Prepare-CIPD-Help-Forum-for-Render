from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "actor", "target_label", "ip_address")
    list_filter = ("action", "created_at")
    search_fields = ("action", "actor__email", "target_label", "ip_address")
    readonly_fields = ("actor", "action", "content_type", "object_id", "target_label", "metadata", "ip_address", "user_agent", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

