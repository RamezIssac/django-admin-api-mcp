from __future__ import annotations

import contextlib
import logging
from weakref import WeakSet

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import translation
from django.utils.translation import gettext

from .. import audit, custom_views
from ..auth import TokenAuthenticator, authenticate
from ..deprecation import warn_renamed
from ..errors import ApiError, PermissionDeniedError, ServerError, server_error
from ..mixins import ApiAdminMixin
from ..sites import rule_allows
from .resolve import LiveEntityBackend
from .tools import ToolResult, ToolSpec

logger = logging.getLogger("admin_api_mcp.mcp")
EXCLUDED_MODELS_REMOVED_IN = "0.5.0"

_all_sites: WeakSet = WeakSet()


def mcp_enabled() -> bool:
    return getattr(settings, "ADMIN_API_MCP_ENABLED", True)


def all_mcp_sites():
    return list(_all_sites)


_PREAMBLE = """\
This server gives you the user's business records and documents. You act as the user, with exactly their \
permissions; validation and business rules are the admin's own.
Talk to the user in business language: name a kind of record by its list_models 'name' or 'name_plural' \
(e.g. "client"), not its 'model' path; name a record or related record by its 'label'. \
Say "ID" only when the user asks or two records share a label. If a kind of record is unavailable, say so \
plainly, without model paths, permission codenames or field names."""
_RESOLVE = """\
Note: pass those \
IDs as describe_model's filter for that kind of record (e.g. 'client'), not as 'search' text, because \
search does not look into related records; an empty search returns 'searched_fields' and 'id_filters'. A \
word naming a kind of record ('invoices') resolves under 'models': use it with list_objects or its views."""
_ASK = """\
'ambiguous': ask which one before running anything (not a run per candidate), \
listing each candidate's label and the kind of record. 'none': say nothing matched and ask whether to run it for everyone; run nothing more."""
_VIEWS = "are under 'views' in list_models, parameters in describe_model; run them with run_view or their own tool."


def _instructions(read_only: bool) -> str:
    """The default server instructions: the numbered items of a site that writes, or of a read-only one."""
    if read_only:
        items = [
            "list_models shows what you can access; this server reads and changes nothing.",
            "Call describe_model before filtering: filters, lookups, sortable columns.",
            f"Custom views (reports, statements) {_VIEWS}",
            (
                "Resolve names the user typed with resolve_entities before you filter or report. "
                f"{_RESOLVE} 'unique': use it and name its label. {_ASK}"
            ),
        ]
        fields = "error, detail, fields"
    else:
        items = [
            "list_models shows what you can access.",
            (
                "Call describe_model before filtering or writing: filters, sortable columns, actions, create/update "
                "JSON Schema."
            ),
            (
                "Prefer dry_run=true (validation only) before create_object/update_object; real writes return 'totals' "
                "when declared. If a dry run is required, a real write needs the confirm_token of a valid dry run of "
                "the same write: one per write, valid while the object is unchanged."
            ),
            "delete_object and run_action preview unless confirm=true; the preview carries any required confirm_token.",
            f"Custom views (reports, statements, business operations) {_VIEWS}",
            (
                "Resolve names the user typed with resolve_entities before you filter, report or write. "
                f"{_RESOLVE} 'unique': for a read, use it and name its label; for a write, only when match is 'exact' "
                f"or 'exact_code', else ask. {_ASK}"
            ),
        ]
        fields = "error, detail, fields, non_field_errors, inlines"
    numbered = "\n".join(f"{number}. {item}" for number, item in enumerate(items, 1))
    return f"{_PREAMBLE}\n{numbered}\nErrors use the REST envelope ({fields})."


DEFAULT_INSTRUCTIONS = _instructions(read_only=False)
READ_ONLY_INSTRUCTIONS = _instructions(read_only=True)  # what a read-only site sends in place of the above
USER_INSTRUCTIONS_HEADING = "Instructions for this user (they win where they differ from the above):"
TRIMMED_NOTE = "\n(Cut here: the instructions are longer than the client accepts.)"


class AdminMcpSite:
    """Exposes an :class:`admin_api_mcp.AdminApiSite` as an MCP server, with its permissions, token scopes, write
    pipeline and ``require_dry_run`` gate, for the admins ``models`` leaves in and without ``mcp_enabled = False``.

    The transports are ``urls`` (Streamable HTTP) and ``manage.py mcp_serve`` (stdio); both are
    off when ``settings.ADMIN_API_MCP_ENABLED`` is False.
    """

    default_per_page = 25
    list_max_rows = 1000  # list_objects pages through this many rows of a query; None: no cap
    filter_max_choices = 50  # describe_model lists a filter's choices up to this many; None: no cap
    instructions = DEFAULT_INSTRUCTIONS
    instructions_max_length = 4096  # MCP clients cut server instructions past this length
    # {"exclude": [...], "include": [...]} of app labels or "app_label.model", applied after the API site's rule
    models = {"exclude": ("auth", "sessions", "contenttypes", "admin", "admin_api_mcp")}
    resolve_excluded_models = ()  # app labels or "app_label.model" that resolve_entities never searches
    excluded_tools = ()  # tool names left out of tools/list, e.g. ("get_history",)
    entity_backend_class = LiveEntityBackend
    # Bearer tokens only: MCP clients are not browsers, and a session cookie must not be enough.
    authenticators = [TokenAuthenticator]

    def __init__(
        self,
        api_site,
        *,
        name: str = "admin_mcp",
        read_only: bool = False,
        server_name: str | None = None,
        instructions: str | None = None,
        models: dict | None = None,
        resolve_excluded_models=None,
        excluded_models=None,
        excluded_tools=None,
    ):
        self.api_site = api_site
        self.name = name
        self.read_only = read_only
        self.server_name = server_name or name
        if instructions is not None:
            self.instructions = instructions
        if models is not None:
            self.models = models
        if excluded_models is not None:
            warn_renamed("excluded_models=", "resolve_excluded_models=", EXCLUDED_MODELS_REMOVED_IN)
            resolve_excluded_models = excluded_models
        if resolve_excluded_models is not None:
            self.resolve_excluded_models = tuple(resolve_excluded_models)
        if excluded_tools is not None:
            self.excluded_tools = tuple(excluded_tools)
        _all_sites.add(self)

    def __init_subclass__(cls, **kwargs):
        """A subclass that sets the deprecated ``excluded_models`` sets ``resolve_excluded_models``, with a warning."""
        super().__init_subclass__(**kwargs)
        if "excluded_models" in vars(cls):
            warn_renamed("excluded_models", "resolve_excluded_models", EXCLUDED_MODELS_REMOVED_IN)
            cls.resolve_excluded_models = tuple(cls.excluded_models)

    @property
    def excluded_models(self) -> tuple:
        """Deprecated name of ``resolve_excluded_models``."""
        warn_renamed("excluded_models", "resolve_excluded_models", EXCLUDED_MODELS_REMOVED_IN)
        return self.resolve_excluded_models

    @excluded_models.setter
    def excluded_models(self, labels) -> None:
        """Deprecated name of ``resolve_excluded_models``."""
        warn_renamed("excluded_models", "resolve_excluded_models", EXCLUDED_MODELS_REMOVED_IN)
        self.resolve_excluded_models = tuple(labels)

    # --- policy hooks (override in a subclass) -------------------------------------------------
    def is_exposed(self, model_admin) -> bool:
        """Is ``model_admin`` served over MCP? Only when the API site serves it, ``models`` leaves it in and it
        does not set ``mcp_enabled = False``."""
        return (
            self.api_site.is_exposed(model_admin)
            and rule_allows(model_admin.model, self.models)
            and getattr(model_admin, "mcp_enabled", True) is not False  # pragma: no mutate, None is not False either
        )

    def get_model_description(self, model_admin, request) -> str | None:
        """Calls the admin's ``get_mcp_description(request)`` hook; admins without the mixin
        get its default."""
        hook = getattr(model_admin, "get_mcp_description", None)
        if hook is None:
            return ApiAdminMixin.get_mcp_description(model_admin, request)
        description = hook(request)
        return str(description) if description else None

    def is_view_exposed(self, model_admin, spec) -> bool:
        """Is the custom view ``spec`` (``@admin_api_mcp.view``) of ``model_admin`` exposed through MCP?
        Called after the view's own ``api_enabled`` / ``mcp_enabled`` and the read-only rule."""
        return True

    def _view_listed(self, model_admin, spec) -> bool:
        return custom_views._enabled(spec, True, self.read_only) and self.is_view_exposed(model_admin, spec)

    def get_entity_backend(self):
        """The backend ``resolve_entities`` finds candidates with (default: each admin's own search)."""
        return self.entity_backend_class(self)

    def get_instructions(self, request) -> str:
        """The server instructions sent to ``request``'s client at ``initialize``: ``instructions`` plus the
        user's :class:`~admin_api_mcp.models.McpUserInstructions`, cut to ``instructions_max_length``. A read-only
        site sends ``READ_ONLY_INSTRUCTIONS`` where ``instructions`` holds ``DEFAULT_INSTRUCTIONS``."""
        from ..models import McpUserInstructions

        own = None
        if request.user.is_authenticated:
            own = McpUserInstructions.objects.filter(user=request.user).values_list("instructions", flat=True).first()
        text = self.instructions
        if self.read_only:
            text = text.replace(DEFAULT_INSTRUCTIONS, READ_ONLY_INSTRUCTIONS)
        if own:
            text = f"{text}\n{USER_INSTRUCTIONS_HEADING}\n{own}"
        if len(text) > self.instructions_max_length:
            text = text[: self.instructions_max_length - len(TRIMMED_NOTE)] + TRIMMED_NOTE
        return text

    def get_language(self, request) -> str | None:
        """The language tool calls and tool lists run in; ``None`` keeps the active one (``LocaleMiddleware``)."""
        return None

    def translation_override(self, request):
        language = self.get_language(request) if request is not None else None
        return translation.override(language) if language else contextlib.nullcontext()

    def get_tools(self, request=None) -> list[ToolSpec]:
        """The generic tools plus the views published with ``mcp_tool=``, minus ``excluded_tools``. With a
        ``request``, a view tool is only listed when the user may run the view (as checked without an object)."""
        from .handlers import READ_ONLY_RUN_VIEW, TOOLS

        tools = list(TOOLS)
        if self.read_only:
            tools = [READ_ONLY_RUN_VIEW if tool.name == "run_view" else tool for tool in TOOLS if not tool.writes]
        with self.translation_override(request):
            tools += self.get_view_tools(request, reserved={t.name for t in tools})
        return [tool for tool in tools if tool.name not in self.excluded_tools]

    def get_view_tools(self, request=None, *, reserved=()) -> list[ToolSpec]:
        from .handlers import view_tool

        out, seen = [], {}
        for model, model_admin in self.api_site.exposed_admins():
            if not self.is_exposed(model_admin):
                continue
            label = model._meta.label_lower
            for spec in custom_views.declared_views(model_admin).values():
                if not spec.mcp_tool:
                    continue
                if spec.mcp_tool in reserved or spec.mcp_tool in seen:
                    other = seen.get(spec.mcp_tool, "a built-in tool")
                    raise ImproperlyConfigured(
                        f"MCP tool name {spec.mcp_tool!r} of view {label}:{spec.name} is already used by {other}."
                    )
                seen[spec.mcp_tool] = f"{label}:{spec.name}"
                if not self._view_listed(model_admin, spec):
                    continue
                if request is not None and not (
                    model_admin.has_view_or_change_permission(request)
                    and custom_views.has_view_permission(model_admin, request, spec)
                ):
                    continue
                out.append(view_tool(self, model_admin, spec))
        return out

    def get_tool(self, name: str, request=None) -> ToolSpec | None:
        return next((tool for tool in self.get_tools(request) if tool.name == name), None)

    def authenticate(self, request):
        """Set ``request.user`` from the first authenticator that recognizes the request."""
        return authenticate(request, self.authenticators, "Send 'Authorization: Bearer <api token>'.")

    # --- calling tools -------------------------------------------------------------------------
    @staticmethod
    def prepare_request(request):
        """Mark ``request`` as an MCP request (also an API request, so api_ twins apply)."""
        request.is_api = True
        request.is_mcp = True
        request.is_dry_run = False
        return request

    def call_tool(self, request, name: str, arguments: dict | None) -> ToolResult:
        """Run a tool for ``request.user``. Errors become ``is_error`` results with the REST envelope.
        Every call is logged to ``admin_api_mcp.audit`` (see :func:`admin_api_mcp.audit.log`)."""
        outcome = ServerError.code  # a tool that raises
        try:
            with self.translation_override(request):
                result = self._call_tool(request, name, arguments)
            outcome = result.data["error"] if result.is_error else "ok"
            return result
        finally:
            audit.log(request, name, arguments, outcome)

    def _call_tool(self, request, name: str, arguments: dict | None) -> ToolResult:
        self.prepare_request(request)
        try:
            self.api_site.throttle(request, name)
        except ApiError as exc:
            return ToolResult(_error(exc), is_error=True)
        tool = self.get_tool(name, request)
        if tool is None:
            return ToolResult(_error(ApiError(f"Unknown tool {name!r}.", code="unknown_tool")), is_error=True)
        if arguments is not None and not isinstance(arguments, dict):
            return ToolResult(_error(ApiError("Arguments must be an object.", code="invalid_arguments")), True)
        if not self.api_site.has_permission(request):
            return ToolResult(_error(PermissionDeniedError(gettext("You may not use this server."))), is_error=True)
        try:
            return ToolResult(tool.handler(self, request, arguments or {}))
        except ApiError as exc:
            if exc.hint_capabilities:
                exc.extra["help"] = gettext("Call list_models to see what you may do on each model.")
            return ToolResult(_error(exc), is_error=True)
        except Exception:  # noqa: BLE001 (server_error logs it)
            return ToolResult(_error(server_error(logger, "MCP tool %s failed", name)), is_error=True)

    # --- transports ------------------------------------------------------------------------------
    def get_urls(self):
        from .views import mcp_urlpatterns

        return mcp_urlpatterns(self)

    @property
    def urls(self):
        return self.get_urls(), "admin_mcp", self.name


def _error(exc: ApiError) -> dict:
    """The REST envelope of ``exc`` with its HTTP ``status`` after ``error``, as an MCP tool error carries it."""
    return {"error": exc.code, "status": exc.status, **exc.as_dict()}
