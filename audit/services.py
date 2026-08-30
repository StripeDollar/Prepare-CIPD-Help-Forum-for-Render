from __future__ import annotations

from django.contrib.contenttypes.models import ContentType

from .models import AuditLog


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.META.get("REMOTE_ADDR") or None


def log_event(request, action, target=None, metadata=None, *, actor=None):
    """Persist a small, non-sensitive audit event.

    Callers must not include passwords, uploaded content, payment tokens, or other
    credentials in metadata.
    """
    actor = actor if actor is not None else getattr(request, "user", None)
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    values = {
        "actor": actor,
        "action": action,
        "metadata": metadata or {},
        "ip_address": _client_ip(request) if request is not None else None,
        "user_agent": (request.META.get("HTTP_USER_AGENT", "")[:512] if request is not None else ""),
    }
    if target is not None and getattr(target, "pk", None) is not None:
        values.update(
            {
                "content_type": ContentType.objects.get_for_model(target, for_concrete_model=False),
                "object_id": str(target.pk),
                "target_label": str(target)[:255],
            }
        )
    return AuditLog.objects.create(**values)

