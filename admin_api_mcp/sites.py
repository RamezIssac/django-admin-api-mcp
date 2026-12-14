from __future__ import annotations

import logging
from functools import wraps
from weakref import WeakSet

from django.conf import settings
from django.contrib import admin
from django.core.exceptions import BadRequest, PermissionDenied, RequestDataTooBig, SuspiciousOperation
from django.http import Http404
from django.http.multipartparser import MultiPartParserError
from django.urls import path
from django.utils.translation import gettext
from django.views.decorators.csrf import csrf_exempt

from . import audit
from .auth import SessionAuthenticator, TokenAuthenticator, authenticate
from .contrib.subadmin import SubAdminAdapter
from .errors import (
    ApiError,
    MethodNotAllowed,
    NotFound,
    PayloadTooLarge,
    PermissionDeniedError,
    ServerError,
    server_error,
)
from .mixins import ApiAdminMixin
from .services import _api_base

logger = logging.getLogger("admin_api_mcp.api")
_all_sites: WeakSet = WeakSet()


def all_api_sites():
    return list(_all_sites)


def matches_labels(model, labels) -> bool:
    """Is ``model``'s app label or ``app_label.model`` label in ``labels``?"""
    return model._meta.app_label in labels or model._meta.label_lower in labels


def rule_allows(model, rule: dict) -> bool:
    """Does the ``{"exclude": [...], "include": [...]}`` ``rule`` leave ``model`` in? Include wins over exclude."""
    return not matches_labels(model, rule.get("exclude", ())) or matches_labels(model, rule.get("include", ()))


class AdminApiSite:
    """Exposes the ModelAdmins of an existing ``AdminSite`` as a JSON API.

    No separate registration: every admin registered on ``admin_site`` is exposed unless
    ``is_exposed()`` says otherwise (``api_enabled = False``, or the ``models`` exclude and include lists).
    Subclass to change site-wide behaviour, like you would subclass ``AdminSite``.
    """

    authenticators = [TokenAuthenticator, SessionAuthenticator]
    version = "v1"
    max_page_size = 500
    # bytes per uploaded file; raise DATA_UPLOAD_MAX_MEMORY_SIZE to match (base64 adds a third)
    max_upload_size = 5 * 1024 * 1024
    # Nested admins (see admin_api_mcp.nested). Duck-typed: inactive unless the library is used.
    nested_adapters = [SubAdminAdapter]
    confirm_token_max_age = 900  # seconds a dry run's confirm_token stays valid
    # Swagger UI assets of the docs page (v1/docs/); None turns the page off
    swagger_ui_url = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
    # {"exclude": [...], "include": [...]} of app labels or "app_label.model"; None: settings.ADMIN_API_MODELS
    models = None

    def __init__(
        self,
        admin_site: admin.AdminSite | None = None,
        *,
        name: str = "admin_api",
        version: str | None = None,
        register_token_admin: bool = True,
        require_dry_run: bool = False,
        models: dict | None = None,
    ):
        self.admin_site = admin_site or admin.site
        self.name = name
        self.require_dry_run = require_dry_run
        if models is not None:
            self.models = models
        self._api_admins: dict = {}
        self._adapters = [adapter() for adapter in self.nested_adapters]
        if version is not None:
            self.version = version
        if register_token_admin:
            self.register_token_admin()
        _all_sites.add(self)

    def register_token_admin(self):
        """Register the API token and MCP user instructions admins on the wrapped admin site (once)."""
        from .admin import ApiTokenAdmin, McpUserInstructionsAdmin
        from .auth import get_token_model
        from .models import McpUserInstructions

        for model, model_admin in ((get_token_model(), ApiTokenAdmin), (McpUserInstructions, McpUserInstructionsAdmin)):
            if not self.admin_site.is_registered(model):
                self.admin_site.register(model, model_admin)

    # --- policy hooks -----------------------------------------------------------------------
    def is_exposed(self, model_admin) -> bool:
        """Is ``model_admin`` served? Not with ``api_enabled = False``; otherwise unless its app label or
        ``app_label.model`` is excluded and not included (include wins)."""
        if getattr(model_admin, "api_enabled", True) is False:
            return False
        rule = self.models if self.models is not None else getattr(settings, "ADMIN_API_MODELS", {})
        return rule_allows(model_admin.model, rule)

    def has_permission(self, request) -> bool:
        return self.admin_site.has_permission(request)

    def throttle(self, request, operation: str | None) -> None:
        """Called once per authenticated REST request and MCP tool call; raise ``errors.Throttled`` to refuse it.
        ``operation`` is the REST URL name (``changelist``, ``object``, ...) or the MCP tool name."""

    def requires_dry_run(self, model_admin) -> bool:
        """Must writes to ``model_admin``, over REST and MCP, present the confirm token of a dry run or
        preview? The admin's ``mcp_require_dry_run`` (``True``/``False``) overrides ``require_dry_run``."""
        override = getattr(model_admin, "mcp_require_dry_run", None)
        return self.require_dry_run if override is None else bool(override)

    @property
    def confirm_salt(self) -> str:
        """The signing salt of this site's confirm tokens: a token works on the site that issued it."""
        return f"admin_api_mcp.confirm.{self.name}"

    def authenticate(self, request):
        """Set ``request.user`` from the first of ``authenticators`` that recognizes the request."""
        return authenticate(request, self.authenticators)

    def get_api_admin(self, model_admin):
        """The admin instance the API uses.

        Admins that already use ``ApiAdminMixin`` are used as-is. Others get a cached runtime
        subclass ``(ApiAdminMixin, TheirAdmin)`` so that Django's internal getter calls
        (ChangeList → get_queryset / get_search_results / get_ordering, get_form →
        get_fieldsets, ...) see the api_ twins too. The mixin is therefore optional.
        """
        if isinstance(model_admin, ApiAdminMixin):
            return model_admin
        adapter = self.get_nested_adapter(model_admin)
        # nested admins are cached per instance: the same class may be mounted under several parents
        key = model_admin.model if adapter is None else ("nested", id(model_admin))
        cached = self._api_admins.get(key)
        if cached is None or cached[0] is not model_admin:
            cls = type(model_admin)
            api_cls = type(f"Api{cls.__name__}", (ApiAdminMixin, cls), {"__module__": cls.__module__})
            if adapter is None:
                api_admin = api_cls(model_admin.model, model_admin.admin_site)
            else:
                api_admin = api_cls(*adapter.init_args(model_admin))
            cached = (model_admin, api_admin)
            self._api_admins[key] = cached
        return cached[1]

    def get_model_admin(self, app_label: str, model_name: str):
        for model, model_admin in self.admin_site._registry.items():
            opts = model._meta
            if opts.app_label == app_label and opts.model_name == model_name:
                if self.is_exposed(model_admin):
                    return self.get_api_admin(model_admin)
                break
        return None

    def exposed_admins(self):
        for model, model_admin in self.admin_site._registry.items():
            if self.is_exposed(model_admin):
                yield model, self.get_api_admin(model_admin)

    # --- nested admins (admin_api_mcp.nested) -----------------------------------------------------
    def get_nested_adapter(self, model_admin):
        """The adapter handling ``model_admin`` as a nested admin, or ``None`` for top-level admins."""
        return next((a for a in self._adapters if a.is_child(model_admin)), None)

    def get_api_children(self, model_admin) -> dict:
        """``{segment: api_admin}`` of the exposed admins nested directly under ``model_admin``."""
        children = {}
        for adapter in self._adapters:
            for child in adapter.get_children(model_admin):
                segment = adapter.segment(child)
                if segment not in children and self.is_exposed(child):
                    children[segment] = self.get_api_admin(child)
        return children

    def get_admin_chain(self, path) -> list | None:
        """API admins from the root to the target of ``path`` (a :class:`~admin_api_mcp.nested.ModelPath`),
        or ``None`` when any level is missing or not exposed (hiding an admin hides its children)."""
        root = self.get_model_admin(path.app_label, path.model_name)
        if root is None:
            return None
        chain = [root]
        for segment in path.segments:
            child = self.get_api_children(chain[-1]).get(segment)
            if child is None:
                return None
            chain.append(child)
        return chain

    def prepare_nested_request(self, model_admin, request, parents: list) -> None:
        """Let the nested ``model_admin``'s library load and check the ancestors for ``request``."""
        adapter = self.get_nested_adapter(model_admin)
        if adapter is not None:
            adapter.prepare_request(model_admin, request, parents)

    # --- view plumbing ----------------------------------------------------------------------
    def api_view(self, view, methods=("GET",)):
        """Wrap a view: mark request as API, authenticate, throttle, check method and site permission, turn
        ``ApiError`` into JSON and any other error into a JSON 500. CSRF is enforced by the session
        authenticator only. Every request is logged to ``admin_api_mcp.audit`` (see :func:`audit.log`)."""

        @csrf_exempt
        @wraps(view)
        def inner(request, *args, **kwargs):
            request.is_api = True
            url_name = request.resolver_match and request.resolver_match.url_name
            in_view = False  # before the view, the index would refuse too: no capabilities hint
            outcome = ServerError.code
            try:
                self.authenticate(request)
                self.throttle(request, url_name)
                if request.method not in methods:
                    raise MethodNotAllowed(f"Allowed: {', '.join(methods)}")
                if not self.has_permission(request):
                    raise PermissionDeniedError()
                in_view = True
                response = view(request, *args, **kwargs)
                outcome = "ok"
                return response
            except ApiError as exc:
                outcome = exc.code
                index = in_view and exc.hint_capabilities and _api_base(self)
                if index:  # None when the API urls are not mounted under this site's namespace
                    exc.extra["help"] = gettext("GET %(url)s to see what you may do on each model.") % {"url": index}
                return exc.as_response()
            except RequestDataTooBig:  # a SuspiciousOperation: caught before the clause below
                outcome = PayloadTooLarge.code
                return PayloadTooLarge().as_response()
            except (Http404, PermissionDenied, MultiPartParserError, BadRequest, SuspiciousOperation) as exc:
                outcome = _django_error_code(exc)
                raise  # Django answers these with 404, 403 and 400
            except Exception:  # noqa: BLE001 (server_error logs it)
                return server_error(logger, "REST %s %s failed", request.method, request.path).as_response()
            finally:
                audit.log(request, f"{request.method} {url_name}", audit.rest_arguments(request), outcome)

        return inner

    def get_urls(self):
        from .views.nested import NESTED_METHODS, ROUTES, nested_view
        from .views.openapi import OpenApiView, swagger_ui
        from .views.registry import RegistryView

        v = self.version
        model = f"{v}/<str:app_label>/<str:model_name>/"
        tails = {  # in resolution order: "views/history/" is a view, not the history of object "views"
            "changelist": "",
            "schema": "schema/",
            "action": "actions/<str:action_name>/",
            "view": "views/<str:view_name>/",
            "object_view": "<str:object_id>/views/<str:view_name>/",
            "object": "<str:object_id>/",
            "delete_preview": "<str:object_id>/delete-preview/",
            "history": "<str:object_id>/history/",
        }
        routes = [
            path(f"{v}/", self.api_view(RegistryView.as_view(api_site=self)), name="index"),
            path(f"{v}/openapi.json", self.api_view(OpenApiView.as_view(api_site=self)), name="openapi"),
        ]
        if self.swagger_ui_url:
            routes.append(path(f"{v}/docs/", self.admin_site.admin_view(swagger_ui(self)), name="docs"))
        for name, tail in tails.items():
            view_class, methods = ROUTES[name]
            routes.append(path(f"{model}{tail}", self.api_view(view_class.as_view(api_site=self), methods), name=name))
        # nested admins: <pk>/<child>/[<pk>/<child>/…] then the same tails as above
        routes.append(path(f"{model}<path:nested>/", self.api_view(nested_view(self), NESTED_METHODS), name="nested"))
        return routes

    @property
    def urls(self):
        return self.get_urls(), "admin_api", self.name


def _django_error_code(exc) -> str:
    """The audit outcome of an error Django answers itself: ``not_found``, ``permission_denied`` or ``bad_request``."""
    if isinstance(exc, Http404):
        return NotFound.code
    return PermissionDeniedError.code if isinstance(exc, PermissionDenied) else ApiError.code


def request_api_site(request):
    """The ``AdminApiSite`` serving ``request``, or the class and its defaults when no API target is resolved."""
    target = getattr(request, "admin_api_target", None)
    return target.api_site if target else AdminApiSite
