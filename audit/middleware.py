from django.db.utils import DatabaseError, OperationalError, ProgrammingError

from .services import log_event


class AuditMiddleware:
    """Capture successful mutating authenticated requests without request bodies."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and 200 <= response.status_code < 400
            and getattr(request, "user", None)
            and request.user.is_authenticated
        ):
            try:
                log_event(request, f"http.{request.method.lower()}", metadata={"path": request.path, "status_code": response.status_code})
            except (DatabaseError, OperationalError, ProgrammingError):
                # Logging must not prevent the primary request while migrations run.
                pass
        return response

