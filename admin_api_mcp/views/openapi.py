from __future__ import annotations

from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from django.views.decorators.http import require_GET

from .. import openapi


class OpenApiView(View):
    """``GET /v1/openapi.json``: the OpenAPI 3.1 document of what the current user may use."""

    api_site = None

    def get(self, request):
        return JsonResponse(openapi.document(self.api_site, request))


def swagger_ui(api_site):
    """The Swagger UI page over ``openapi.json``, loaded from ``api_site.swagger_ui_url``."""

    @require_GET
    def view(request):
        context = {
            "title": f"{api_site.admin_site.site_header} API",
            "assets": api_site.swagger_ui_url.rstrip("/"),
            "openapi_url": reverse(f"{api_site.name}:openapi"),
            "csrf": get_token(request),  # Try it out over the session sends it
        }
        return render(request, "admin_api_mcp/swagger_ui.html", context)

    return view
