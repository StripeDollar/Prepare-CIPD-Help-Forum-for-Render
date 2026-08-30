from django.contrib import admin

from .models import BlogPost, FAQ, PortfolioItem, Review, SiteSettings


@admin.register(PortfolioItem)
class PortfolioItemAdmin(admin.ModelAdmin):
    list_display = ("assignment_title", "course_level", "unit_display", "status", "published_at", "sort_order")
    list_filter = ("status", "course_level__provider")
    search_fields = ("assignment_title", "description", "unit__code", "unit__name", "manual_unit_code", "manual_unit_name")


@admin.register(BlogPost)
class BlogPostAdmin(admin.ModelAdmin):
    list_display = ("title", "status", "author", "course_level", "published_at")
    list_filter = ("status", "course_level__provider")
    search_fields = ("title", "excerpt", "body", "unit__code", "unit__name", "manual_unit_code", "manual_unit_name")
    prepopulated_fields = {"slug": ("title",)}


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("display_name", "rating", "feedback_title", "country", "status", "featured", "created_at")
    list_filter = ("status", "featured", "rating", "country")
    search_fields = ("client_name", "feedback_title", "body", "client__email")


@admin.register(FAQ)
class FAQAdmin(admin.ModelAdmin):
    list_display = ("question", "sort_order", "is_published")


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    list_display = ("business_name", "contact_email", "phone_number", "updated_at")

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()
