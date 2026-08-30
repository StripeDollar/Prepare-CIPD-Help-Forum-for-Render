from __future__ import annotations

from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse


def _client_identifier(request):
    if getattr(settings, "TRUST_X_FORWARDED_FOR", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",", 1)[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def rate_limit(bucket, limit, window_seconds, methods=("POST",)):
    """A cache-backed, IP-scoped guard for sensitive browser endpoints.

    Production deployments should configure a shared cache backend so limits are
    consistent across workers. The local-memory default remains useful locally.
    """

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                return view_func(request, *args, **kwargs)
            cache_key = f"rate-limit:{bucket}:{_client_identifier(request)}"
            attempts = cache.get(cache_key)
            if attempts is not None and int(attempts) >= limit:
                response = HttpResponse("Too many requests. Please try again later.", status=429)
                response["Retry-After"] = str(window_seconds)
                return response
            if not cache.add(cache_key, 1, timeout=window_seconds):
                try:
                    cache.incr(cache_key)
                except ValueError:
                    cache.set(cache_key, 1, timeout=window_seconds)
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator

