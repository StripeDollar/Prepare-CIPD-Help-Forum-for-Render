"""Settings for CIPD Help Forum.

Secrets are deliberately supplied through environment variables; nothing in this
module contains production credentials.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from datetime import timedelta
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .environment import database_settings_from_environment, media_root_from_environment


BASE_DIR = Path(__file__).resolve().parent.parent


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "unsafe-development-key-change-before-production")
DEBUG = os.environ.get("DJANGO_DEBUG", "0").lower() in {"1", "true", "yes", "on"}
PUBLIC_SITE_URL = os.environ.get("PUBLIC_SITE_URL", "https://cipdhelpforum.com").strip().rstrip("/")
_public_site_parts = urlsplit(PUBLIC_SITE_URL)
if _public_site_parts.scheme not in {"http", "https"} or not _public_site_parts.netloc:
    raise ImproperlyConfigured("PUBLIC_SITE_URL must be a complete http:// or https:// URL.")

ALLOWED_HOSTS = env_list(
    "DJANGO_ALLOWED_HOSTS",
    "localhost,127.0.0.1,cipdhelpforum.com,www.cipdhelpforum.com",
)
CSRF_TRUSTED_ORIGINS = env_list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "https://cipdhelpforum.com,https://www.cipdhelpforum.com",
)
TRUST_X_FORWARDED_FOR = os.environ.get("TRUST_X_FORWARDED_FOR", "0").lower() in {"1", "true", "yes", "on"}
TRUST_PROXY_SSL = os.environ.get("DJANGO_TRUST_PROXY_SSL", "0").lower() in {"1", "true", "yes", "on"}

CACHES = {
    "default": {
        "BACKEND": os.environ.get("DJANGO_CACHE_BACKEND", "django.core.cache.backends.locmem.LocMemCache"),
        "LOCATION": os.environ.get("DJANGO_CACHE_LOCATION", "cipd-help-forum"),
    }
}
PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS = 600

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.sitemaps",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "accounts",
    "catalog",
    "orders",
    "communications",
    "content",
    "payments",
    "audit",
]

MIDDLEWARE = [
    "config.seo.CanonicalHostRedirectMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "config.public_cache.PublicCacheMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.ActiveUserTrackingMiddleware",
    "communications.middleware.OpenedLinkReadMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "config.seo.PrivateRouteNoIndexMiddleware",
    "config.seo.SocialMetaFallbackMiddleware",
    "config.seo.CrawlHintLinkMiddleware",
    "audit.middleware.AuditMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context_processors.current_profile",
                "accounts.context_processors.admin_navigation",
                "accounts.context_processors.writer_navigation",
                "accounts.context_processors.client_navigation",
                "content.context_processors.public_site_settings",
                "content.context_processors.brand_assets",
                "config.seo.seo_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": database_settings_from_environment(
        os.environ,
        {
            "ENGINE": os.environ.get("DB_ENGINE", "django.db.backends.sqlite3"),
            "NAME": os.environ.get("DB_NAME", str(BASE_DIR / "db.sqlite3")),
            "USER": os.environ.get("DB_USER", ""),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", ""),
            "PORT": os.environ.get("DB_PORT", ""),
            "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
            "CONN_HEALTH_CHECKS": True,
        },
    )
}
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["django.contrib.auth.backends.ModelBackend"]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "home"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "accounts.validators.UppercaseAndSymbolPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "Europe/London")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
MEDIA_URL = "/media/"
MEDIA_ROOT = media_root_from_environment(os.environ, BASE_DIR)
RUNNING_TESTS = "test" in sys.argv or "pytest" in sys.modules
if RUNNING_TESTS:
    # Test data never leaves the temporary test database.
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if RUNNING_TESTS
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "no-reply@cipdhelpforum.example")
SERVER_EMAIL = os.environ.get("SERVER_EMAIL", DEFAULT_FROM_EMAIL)
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1").lower() in {"1", "true", "yes", "on"}
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "0").lower() in {"1", "true", "yes", "on"}

# Used only by the explicit bootstrap_admin management command.
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "")
ADMIN_INITIAL_PASSWORD = os.environ.get("ADMIN_INITIAL_PASSWORD", "")
EMAIL_VERIFICATION_TTL_HOURS = int(os.environ.get("EMAIL_VERIFICATION_TTL_HOURS", "24"))
EMAIL_CHANGE_CODE_TTL_MINUTES = int(os.environ.get("EMAIL_CHANGE_CODE_TTL_MINUTES", "15"))
EMAIL_CHANGE_CODE_MAX_ATTEMPTS = int(os.environ.get("EMAIL_CHANGE_CODE_MAX_ATTEMPTS", "5"))
PHONE_CHANGE_CODE_TTL_MINUTES = int(os.environ.get("PHONE_CHANGE_CODE_TTL_MINUTES", "15"))
PHONE_CHANGE_CODE_MAX_ATTEMPTS = int(os.environ.get("PHONE_CHANGE_CODE_MAX_ATTEMPTS", "5"))
WRITER_TWO_FACTOR_CODE_TTL_MINUTES = int(os.environ.get("WRITER_TWO_FACTOR_CODE_TTL_MINUTES", "10"))
WRITER_TWO_FACTOR_CODE_MAX_ATTEMPTS = int(os.environ.get("WRITER_TWO_FACTOR_CODE_MAX_ATTEMPTS", "5"))
USER_PRESENCE_TIMEOUT_SECONDS = int(os.environ.get("USER_PRESENCE_TIMEOUT_SECONDS", "300"))
USER_PRESENCE_UPDATE_INTERVAL_SECONDS = int(os.environ.get("USER_PRESENCE_UPDATE_INTERVAL_SECONDS", "60"))

STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")
PAYSTACK_SECRET_KEY = os.environ.get("PAYSTACK_SECRET_KEY", "")
PAYSTACK_API_BASE_URL = os.environ.get("PAYSTACK_API_BASE_URL", "https://api.paystack.co")
PAYSTACK_API_TIMEOUT_SECONDS = int(os.environ.get("PAYSTACK_API_TIMEOUT_SECONDS", "10"))

FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("FILE_UPLOAD_MAX_MEMORY_SIZE", str(10 * 1024 * 1024)))
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("DATA_UPLOAD_MAX_MEMORY_SIZE", str(12 * 1024 * 1024)))
MAX_UPLOAD_SIZE = int(os.environ.get("MAX_UPLOAD_SIZE", str(25 * 1024 * 1024)))
PUBLIC_DOCUMENT_PREVIEW_MAX_PAGES = int(os.environ.get("PUBLIC_DOCUMENT_PREVIEW_MAX_PAGES", "60"))
PUBLIC_DOCUMENT_PREVIEW_MAX_CHARACTERS = int(os.environ.get("PUBLIC_DOCUMENT_PREVIEW_MAX_CHARACTERS", "250000"))
PUBLIC_DOCUMENT_PREVIEW_MAX_WIDTH = int(os.environ.get("PUBLIC_DOCUMENT_PREVIEW_MAX_WIDTH", "1800"))
PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS = int(os.environ.get("PUBLIC_DOCUMENT_PREVIEW_CACHE_SECONDS", "600"))
PUBLIC_CACHE_EDGE_TTL = int(os.environ.get("PUBLIC_CACHE_EDGE_TTL", "3600"))
PUBLIC_ORDER_UPLOAD_MAX_FILES = int(os.environ.get("PUBLIC_ORDER_UPLOAD_MAX_FILES", "20"))
PUBLIC_ORDER_UPLOAD_MAX_TOTAL_SIZE = int(
    os.environ.get("PUBLIC_ORDER_UPLOAD_MAX_TOTAL_SIZE", str(100 * 1024 * 1024))
)
PUBLIC_ORDER_UPLOAD_TTL_HOURS = int(os.environ.get("PUBLIC_ORDER_UPLOAD_TTL_HOURS", "72"))

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {"anon": "60/hour", "user": "600/hour"},
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=int(os.environ.get("JWT_ACCESS_MINUTES", "15"))),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=int(os.environ.get("JWT_REFRESH_DAYS", "7"))),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"

if TRUST_PROXY_SSL:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "1").lower() in {"1", "true", "yes", "on"}
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get(
        "DJANGO_HSTS_INCLUDE_SUBDOMAINS", "0"
    ).lower() in {"1", "true", "yes", "on"}
    SECURE_HSTS_PRELOAD = os.environ.get("DJANGO_HSTS_PRELOAD", "0").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
