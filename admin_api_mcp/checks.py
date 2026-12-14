from django.conf import settings
from django.core import checks

MIDDLEWARE_PATH = "admin_api_mcp.middleware.ApiRequestMiddleware"


@checks.register()
def check_middleware(app_configs=None, **kwargs):
    if MIDDLEWARE_PATH not in getattr(settings, "MIDDLEWARE", []):
        return [
            checks.Error(
                f"'{MIDDLEWARE_PATH}' must be in MIDDLEWARE.",
                hint="It sets request.is_api = False on every request so admin code can branch on it.",
                id="admin_api_mcp.E001",
            )
        ]
    return []


def models_rule_errors(rule, where: str, optional=()) -> list:
    """Errors in ``rule`` (``ADMIN_API_MODELS`` or a site's ``models``): E003 for a malformed value, E004 for a label
    that is not an installed app label or a lowercase ``app_label.model``, unless it is in ``optional``."""
    shape = "a dict with 'exclude' and/or 'include' lists of app labels or 'app_label.model' labels"
    if not isinstance(rule, dict) or set(rule) - {"exclude", "include"}:
        return [checks.Error(f"{where} must be {shape}.", id="admin_api_mcp.E003")]
    errors = []
    for key, labels in rule.items():
        if not isinstance(labels, (list, tuple, set, frozenset)) or not all(isinstance(x, str) for x in labels):
            errors.append(checks.Error(f"{where}[{key!r}] must be a list of strings.", id="admin_api_mcp.E003"))
            continue
        errors += [
            checks.Error(f"{where}[{key!r}]: unknown label {label!r}.", hint=hint, id="admin_api_mcp.E004")
            for label in labels
            if label not in optional and (hint := _label_hint(label)) is not None
        ]
    return errors


def _label_hint(label: str) -> str | None:
    """``None`` when ``label`` names an installed app or model in canonical form, else what to write."""
    from django.apps import apps

    try:
        if "." not in label:
            apps.get_app_config(label)
            return None
        canonical = apps.get_model(label)._meta.label_lower
    except (LookupError, ValueError):
        return "Use an installed app label ('auth') or a model label ('auth.user')."
    return None if canonical == label else f"Write {canonical!r}."


def _load_urlconf() -> None:
    """Import the URLconf, which creates the API and MCP sites the URL checks read."""
    from django.urls import get_resolver

    get_resolver().url_patterns  # noqa: B018


@checks.register()
def check_models_setting(app_configs=None, **kwargs):
    """``ADMIN_API_MODELS`` must be a well-formed exclude/include rule of known labels."""
    if not hasattr(settings, "ADMIN_API_MODELS"):
        return []
    return models_rule_errors(settings.ADMIN_API_MODELS, "ADMIN_API_MODELS")


@checks.register(checks.Tags.urls)
def check_site_models(app_configs=None, **kwargs):
    """The ``models`` rule of every ``AdminApiSite`` and ``AdminMcpSite`` must be well formed and name known labels.
    The labels of the ``AdminMcpSite`` default may name apps the project does not install."""
    _load_urlconf()
    from .mcp.sites import AdminMcpSite, all_mcp_sites
    from .sites import all_api_sites

    errors = [
        error
        for site in all_api_sites()
        if site.models is not None
        for error in models_rule_errors(site.models, f"AdminApiSite {site.name!r} models")
    ]
    default = AdminMcpSite.models["exclude"]
    for site in all_mcp_sites():
        errors += models_rule_errors(site.models, f"AdminMcpSite {site.name!r} models", optional=default)
    return errors


@checks.register(checks.Tags.urls)
def check_mcp_view_tools(app_configs=None, **kwargs):
    """Names of the views published as MCP tools (``mcp_tool=``) must be unique per MCP site."""
    from django.core.exceptions import ImproperlyConfigured

    _load_urlconf()
    from .mcp.sites import all_mcp_sites

    errors = []
    for site in all_mcp_sites():
        try:
            site.get_tools()
        except ImproperlyConfigured as exc:
            errors.append(checks.Error(str(exc), obj=site, id="admin_api_mcp.E002"))
    return errors
