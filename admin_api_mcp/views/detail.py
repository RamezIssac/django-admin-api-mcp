from __future__ import annotations

from django.http import JsonResponse

from .. import services
from ..writes import parse_json_body
from .changelist import ModelApiView, write_options


class ObjectView(ModelApiView):
    """``/v1/<app>/<model>/<pk>/``: GET (detail), PATCH/PUT (update), DELETE (``?dry_run=1``: the preview)."""

    def get(self, request, app_label, model_name, object_id):
        model_admin = self.get_model_admin(request, app_label, model_name)
        return JsonResponse(services.detail(model_admin, request, object_id))

    def patch(self, request, app_label, model_name, object_id):
        return self._update(request, app_label, model_name, object_id, partial=True)

    def put(self, request, app_label, model_name, object_id):
        return self._update(request, app_label, model_name, object_id, partial=False)

    def _update(self, request, app_label, model_name, object_id, *, partial):
        model_admin = self.get_model_admin(request, app_label, model_name)
        body = lambda: parse_json_body(request)  # parsed after the permission check
        out = services.update(model_admin, request, object_id, body, partial=partial, **write_options(request))
        return JsonResponse(out)

    def delete(self, request, app_label, model_name, object_id):
        model_admin = self.get_model_admin(request, app_label, model_name)
        options = write_options(request)
        if options["dry_run"]:
            return JsonResponse(services.delete_preview(model_admin, request, object_id))
        return JsonResponse(services.delete(model_admin, request, object_id, confirm_token=options["confirm_token"]))


class DeletePreviewView(ModelApiView):
    """``GET /v1/<app>/<model>/<pk>/delete-preview/``: what a DELETE would remove."""

    def get(self, request, app_label, model_name, object_id):
        model_admin = self.get_model_admin(request, app_label, model_name)
        return JsonResponse(services.delete_preview(model_admin, request, object_id))


class HistoryView(ModelApiView):
    """``GET /v1/<app>/<model>/<pk>/history/``: the admin history, newest first (``?limit=``)."""

    def get(self, request, app_label, model_name, object_id):
        model_admin = self.get_model_admin(request, app_label, model_name)
        return JsonResponse(services.history(model_admin, request, object_id, request.GET.get("limit")))
