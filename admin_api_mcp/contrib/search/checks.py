from django.core import checks

from ...checks import label_hint


@checks.register(checks.Tags.database)
def check_engine(app_configs=None, databases=None, **kwargs):
    """The configured engine's own checks (``db``: the database ctype) and each source's server checks.
    Runs with ``--database`` and before ``migrate``."""
    from .conf import get_engine, get_sources

    if not databases or "default" not in databases:
        return []
    return get_engine().check() + [message for source in get_sources() for message in source.check_server()]


@checks.register()
def check_sources(app_configs=None, **kwargs):
    """Each source's own checks, ``E001`` for a ``MODELS`` label that is not a model label and
    ``W002`` for a label no MCP site indexes."""
    from .conf import get_sources
    from .indexer import get_indexer

    sources = get_sources()
    if not sources:
        return []
    indexed = {model._meta.label_lower for model in get_indexer().admins}
    messages = []
    for source in sources:
        messages += source.check()
        where = f"ADMIN_API_SEARCH['SOURCES'][{source.name!r}]['MODELS']"
        for label in source.labels:
            hint = label_hint(label) if "." in label else "Use a model label ('auth.user')."
            if hint is not None:
                messages.append(
                    checks.Error(f"{where}: unknown model {label!r}.", hint=hint, id="admin_api_mcp_search.E001")
                )
            elif label not in indexed:
                messages.append(
                    checks.Warning(
                        f"{where}: no MCP site indexes {label!r}.",
                        hint="List the models of admins an AdminMcpSite exposes.",
                        id="admin_api_mcp_search.W002",
                    )
                )
    return messages
