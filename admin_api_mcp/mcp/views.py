"""``/mcp/``: the Streamable HTTP endpoint (stateless, JSON responses).

Authentication happens here, in Django, before the SDK sees the request: the site's
authenticators (API tokens by default; sessions are not accepted), then
``api_site.has_permission``. The MCP spec requires validating ``Origin`` against DNS
rebinding; a browser ``Origin`` must be the request's own host or in ``CSRF_TRUSTED_ORIGINS``.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

from ..errors import ApiError, PayloadTooLarge, PermissionDeniedError
from . import bridge
from .server import build_server
from .sites import mcp_enabled


def _origin_allowed(request) -> bool:
    origin = request.headers.get("Origin")
    if not origin:
        return True  # non-browser clients
    if origin in getattr(settings, "CSRF_TRUSTED_ORIGINS", ()):
        return True
    return urlsplit(origin).netloc.lower() == request.get_host().lower()


def make_view(mcp_site):
    @csrf_exempt
    def mcp_view(request):
        request.is_api = True
        if not mcp_enabled():
            disabled = ApiError("MCP is disabled (ADMIN_API_MCP_ENABLED = False).", status=404, code="mcp_disabled")
            return disabled.as_response()
        if request.method != "POST":
            # Stateless server: no SSE stream to GET, no session to DELETE.
            return ApiError("Use POST.", status=405, code="method_not_allowed").as_response({"Allow": "POST"})
        if not _origin_allowed(request):
            return PermissionDeniedError("Origin not allowed.", code="origin_not_allowed").as_response()
        try:
            mcp_site.authenticate(request)
        except ApiError as exc:
            return exc.as_response({"WWW-Authenticate": 'Bearer realm="mcp"'})
        if not mcp_site.api_site.has_permission(request):
            return PermissionDeniedError().as_response()
        try:
            request.body  # noqa: B018 (read now: over DATA_UPLOAD_MAX_MEMORY_SIZE the SDK gives no JSON error)
        except RequestDataTooBig:
            return PayloadTooLarge().as_response()
        mcp_site.prepare_request(request)
        # one Server per request: the instructions may depend on the user
        server = build_server(mcp_site, instructions=mcp_site.get_instructions(request))
        return async_to_sync(bridge.handle)(server, request)

    mcp_view.mcp_endpoint = True  # ApiRequestMiddleware serves this view at its URL without the slash too
    return mcp_view


def mcp_urlpatterns(mcp_site):
    return [path("", make_view(mcp_site), name="endpoint")]
