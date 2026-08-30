from functools import wraps

from django.core.exceptions import PermissionDenied
from django.contrib.auth.views import redirect_to_login

from .models import UserRole


def has_role(user, *roles):
    return bool(
        user.is_authenticated
        and user.is_active
        and user.is_email_verified
        and (user.is_superuser or user.role == UserRole.ADMIN or user.role in roles)
    )


def role_required(*roles, login_url="accounts:login"):
    """Require a role, returning 403 for authenticated users with the wrong role."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url)
            if not has_role(request.user, *roles):
                raise PermissionDenied("You do not have permission to access this resource.")
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator
