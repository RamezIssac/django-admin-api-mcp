"""REST adapters over :mod:`admin_api_mcp.services`: parse the HTTP request, call the service,
wrap the result in a ``JsonResponse``."""

from __future__ import annotations

from django.http import JsonResponse
from django.views import View

from .. import services
from ..errors import InvalidArguments
from ..writes import parse_json_body

CONFIRM_TOKEN_HEADER = "Confirm-Token"
DRY_RUN_VALUES = {"1": True, "true": True, "0": False, "false": False}


def confirm_token(request) -> str | None:
    """The ``Confirm-Token`` header: the token of a dry run or preview, for a gated write."""
    return request.headers.get(CONFIRM_TOKEN_HEADER)


def write_options(request) -> dict:
    """``dry_run`` (``?dry_run=1`` or ``true``; ``0``, ``false`` or absent for a real write) and ``confirm_token``."""
    raw = request.GET.get("dry_run", "0").lower()
    if raw not in DRY_RUN_VALUES:
        raise InvalidArguments("dry_run must be 1, true, 0 or false.")
    return {"dry_run": DRY_RUN_VALUES[raw], "confirm_token": confirm_token(request)}


class ModelApiView(View):
    api_site = None
    # nested admins (admin_api_mcp.views.nested): child segments and the parent pks, one per level
    segments: tuple = ()
    parents: tuple = ()

    def get_model_admin(self, request, app_label, model_name):
        return services.get_model_admin(
            self.api_site, request, app_label, model_name, segments=self.segments, parents=self.parents
        )


class ChangeListView(ModelApiView):
    """``GET /v1/<app>/<model>/`` (Django's changelist as JSON), ``POST`` (create)."""

    def get(self, request, app_label, model_name):
        model_admin = self.get_model_admin(request, app_label, model_name)
        return JsonResponse(services.changelist(self.api_site, model_admin, request))

    def post(self, request, app_label, model_name):
        model_admin = self.get_model_admin(request, app_label, model_name)
        options = write_options(request)
        out = services.create(model_admin, request, lambda: parse_json_body(request), **options)
        return JsonResponse(out, status=200 if options["dry_run"] else 201)


class ActionView(ModelApiView):
    """``POST /v1/<app>/<model>/actions/<name>/``"""

    def post(self, request, app_label, model_name, action_name):
        model_admin = self.get_model_admin(request, app_label, model_name)
        payload, token = parse_json_body(request), confirm_token(request)
        return JsonResponse(services.run_action(model_admin, request, action_name, payload, confirm_token=token))


class SchemaView(ModelApiView):
    """``GET /v1/<app>/<model>/schema/``: what the list endpoint accepts and returns."""

    def get(self, request, app_label, model_name):
        model_admin = self.get_model_admin(request, app_label, model_name)
        return JsonResponse(services.schema(self.api_site, model_admin, request))
