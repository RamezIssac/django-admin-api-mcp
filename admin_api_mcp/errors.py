from __future__ import annotations

from django.db import connections
from django.http import JsonResponse
from django.utils.translation import gettext_lazy


class ApiError(Exception):
    status = 400
    code = "bad_request"
    default_detail: str | None = None  # a gettext_lazy string, translated when raised
    hint_capabilities = False  # a denial the user's list of models and permissions explains

    def __init__(self, detail: str | None = None, *, status: int | None = None, code: str | None = None, **extra):
        if detail is None and self.default_detail:
            detail = str(self.default_detail)
        super().__init__(detail or self.code)
        self.detail = detail
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
        self.extra = extra

    def as_dict(self) -> dict:
        """The error envelope of REST and MCP: ``error``, ``detail`` when set, then ``extra``."""
        payload = {"error": self.code}
        if self.detail:
            payload["detail"] = self.detail
        payload.update(self.extra)
        return payload

    def as_response(self, headers: dict | None = None) -> JsonResponse:
        """The envelope as a JSON response with this error's status and ``headers``."""
        return JsonResponse(self.as_dict(), status=self.status, headers=headers)


class InvalidArguments(ApiError):
    status = 400
    code = "invalid_arguments"


class NotAuthenticated(ApiError):
    status = 401
    code = "not_authenticated"


class PermissionDeniedError(ApiError):
    status = 403
    code = "permission_denied"
    default_detail = gettext_lazy("You do not have permission to do this.")
    hint_capabilities = True


class NotFound(ApiError):
    status = 404
    code = "not_found"
    default_detail = gettext_lazy("This kind of record is not available here.")


class MethodNotAllowed(ApiError):
    status = 405
    code = "method_not_allowed"


class PayloadTooLarge(ApiError):
    status = 413
    code = "payload_too_large"
    default_detail = gettext_lazy("The request body is larger than the server's DATA_UPLOAD_MAX_MEMORY_SIZE.")


class Throttled(ApiError):
    """Raised by :meth:`AdminApiSite.throttle` to refuse a call; ``retry_after`` (seconds) sets ``Retry-After``."""

    status = 429
    code = "throttled"
    default_detail = gettext_lazy("Too many requests. Wait and try again.")

    def as_response(self, headers: dict | None = None) -> JsonResponse:
        """The JSON 429, with ``Retry-After`` when the call says when to retry."""
        response = super().as_response(headers)
        if "retry_after" in self.extra:
            response["Retry-After"] = str(self.extra["retry_after"])  # pragma: no mutate, headers ignore case
        return response


class ServerError(ApiError):
    """An unhandled exception in a REST view or an MCP tool (see :func:`server_error`)."""

    status = 500
    code = "server_error"
    default_detail = gettext_lazy("The request failed; see the server log.")


def server_error(logger, message: str, *args) -> ServerError:
    """Log the exception being handled, roll back an ``ATOMIC_REQUESTS`` transaction (as DRF does) and
    return the 500 to answer. REST views and MCP tools both end here."""
    logger.exception(message, *args)
    for connection in connections.all(initialized_only=True):
        if connection.settings_dict.get("ATOMIC_REQUESTS") and connection.in_atomic_block:
            connection.set_rollback(True)
    return ServerError()
