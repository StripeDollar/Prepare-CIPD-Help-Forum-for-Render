"""Small, dependency-free helpers for runtime deployment configuration."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


POSTGRES_SCHEMES = {"postgres", "postgresql"}


def database_settings_from_environment(environment: dict[str, str], fallback: dict) -> dict:
    """Prefer a platform ``DATABASE_URL`` while retaining local DB_* support."""

    database_url = str(environment.get("DATABASE_URL", "") or "").strip()
    if not database_url:
        return dict(fallback)

    parsed = urlparse(database_url)
    scheme = parsed.scheme.partition("+")[0].lower()
    database_name = unquote(parsed.path.lstrip("/"))
    if scheme not in POSTGRES_SCHEMES or not parsed.hostname or not database_name:
        raise ValueError("DATABASE_URL must be a complete PostgreSQL connection URL.")

    query = parse_qs(parsed.query)
    settings = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": database_name,
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname,
        "PORT": str(parsed.port or ""),
        "CONN_MAX_AGE": int(environment.get("DB_CONN_MAX_AGE", "60")),
        "CONN_HEALTH_CHECKS": True,
    }
    sslmode = (query.get("sslmode") or [""])[-1]
    if sslmode:
        settings["OPTIONS"] = {"sslmode": sslmode}
    return settings


def media_root_from_environment(environment: dict[str, str], base_dir: Path) -> Path:
    """Allow a host-mounted media directory without changing local defaults."""

    configured_root = str(environment.get("DJANGO_MEDIA_ROOT", "") or "").strip()
    return Path(configured_root) if configured_root else base_dir / "media"
