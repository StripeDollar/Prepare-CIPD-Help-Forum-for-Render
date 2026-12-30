from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from rest_framework_simplejwt.views import TokenRefreshView
from accounts import views as account_views
from accounts.jwt import VerifiedTokenObtainPairView
from catalog import views as catalog_views
from communications import views as communications_views
from content import views as content_views

from . import public_views
from .seo import public_sitemap
from .sitemaps import (
    BlogPostSitemap,
    CourseLevelSitemap,
    CourseProviderSitemap,
    PortfolioItemSitemap,
    PublicPageSitemap,
)


urlpatterns = [
    path("healthz/", public_views.healthz, name="healthz"),
    path("robots.txt", public_views.robots, name="robots"),
    path("favicon.ico", public_views.favicon, name="favicon"),
    path("llms.txt", public_views.llms_txt, name="llms_txt"),
    path(
        "sitemap.xml",
        public_sitemap,
        {
            "sitemaps": {
                "public": PublicPageSitemap,
                "blogs": BlogPostSitemap,
                "portfolio": PortfolioItemSitemap,
                "course-providers": CourseProviderSitemap,
                "course-levels": CourseLevelSitemap,
            },
            "template_name": "seo/sitemap.xml",
        },
        name="sitemap",
    ),
    path("django-admin/", admin.site.urls),
    path("", public_views.home, name="home"),
    path("about/", lambda request: public_views.static_page(request, "about.html"), name="about"),
    path("services/", lambda request: public_views.static_page(request, "services.html"), name="services"),
    path("contact/", public_views.contact, name="contact"),
    path("privacy-policy/", lambda request: public_views.static_page(request, "privacy_policy.html"), name="privacy_policy"),
    path("terms-and-conditions/", lambda request: public_views.static_page(request, "terms_and_conditions.html"), name="terms_and_conditions"),
    path("refund-policy/", lambda request: public_views.static_page(request, "refund_policy.html"), name="refund_policy"),
    path(
        "cipd-assignment-support/",
        public_views.course_assignment_support,
        {"provider": "cipd"},
        name="cipd_assignment_support",
    ),
    path(
        "cmi-assignment-support/",
        public_views.course_assignment_support,
        {"provider": "cmi"},
        name="cmi_assignment_support",
    ),
    path(
        "cips-assignment-support/",
        public_views.course_assignment_support,
        {"provider": "cips"},
        name="cips_assignment_support",
    ),
    path(
        "international-assignment-support/",
        public_views.international_assignment_support,
        name="international_assignment_support",
    ),
    path(
        "what-we-do/cipd-assessment-units/",
        public_views.qualification_guide,
        {"provider": "cipd"},
        name="cipd_assessment_units",
    ),
    path(
        "what-we-do/cmi-assessment-units/",
        public_views.qualification_guide,
        {"provider": "cmi"},
        name="cmi_assessment_units",
    ),
    path(
        "what-we-do/cips-assignment-modules/",
        public_views.qualification_guide,
        {"provider": "cips"},
        name="cips_assignment_modules",
    ),
    path("what-we-do/", public_views.what_we_do, name="what_we_do"),
    path("learning-centres/", public_views.learning_centres, name="learning_centres"),
    path("courses/", catalog_views.course_list, name="courses"),
    path("portfolio/", content_views.portfolio_list, name="portfolio"),
    path("portfolio/<int:pk>/preview/<int:page>/", content_views.portfolio_preview_image, name="portfolio_preview_image"),
    # Numeric addresses come first: they only redirect to the readable address.
    path("portfolio/<int:pk>/", content_views.portfolio_detail_by_id, name="portfolio_detail_by_id"),
    path("portfolio/<slug:slug>/", content_views.portfolio_detail, name="portfolio_detail"),
    path("reviews/", content_views.review_list, name="reviews"),
    path("blog/", content_views.blog_list, name="blog"),
    path("blog/<slug:slug>/image/", content_views.blog_featured_image, name="blog_featured_image"),
    path("blog/<slug:slug>/preview/<int:page>/", content_views.blog_preview_image, name="blog_preview_image"),
    path("blog/<slug:slug>/", content_views.blog_detail, name="blog_detail"),
    path("faq/", content_views.faq_list, name="faq"),
    path("quote/", communications_views.quote_request, name="quote"),
    path("order-request/", communications_views.quote_request, name="order_request"),
    path("place-order/", public_views.place_order, name="place_order"),
    path("login/", account_views.login_view, name="login"),
    path("register/", account_views.registration_start, name="register"),
    path("register/writer/", account_views.register_writer, name="register_writer"),
    path("forgot-password/", account_views.AccountPasswordResetView.as_view(), name="forgot_password"),
    path("dashboard/", account_views.dashboard, name="dashboard"),
    path("dashboard/", include("accounts.dashboard_urls", namespace="dashboard")),
    path("accounts/", include("accounts.urls", namespace="accounts")),
    path("courses/", include("catalog.urls", namespace="catalog")),
    path("orders/", include("orders.urls", namespace="orders")),
    path("messages/", include("communications.urls", namespace="communications")),
    path("content/", include("content.urls", namespace="content")),
    path("payments/", include("payments.urls", namespace="payments")),
    path("api/token/", VerifiedTokenObtainPairView.as_view(), name="token_obtain_pair"),
    path("api/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
