"""The audit trail of REST and MCP: one INFO record per REST request and MCP tool call on the
``admin_api_mcp.audit`` logger, and the channel note on the admin's LogEntry rows."""

from __future__ import annotations

import contextlib
import json
import logging

from django.core.exceptions import SuspiciousOperation
from django.http.request import RawPostDataException

from .deprecation import renamed
from .errors import ApiError
from .nested import ModelPath

logger = logging.getLogger("admin_api_mcp.audit")
LEGACY_LOGGER = "admin_api_mcp.mcp.audit"
LEGACY_NAMES = (LEGACY_LOGGER, "admin_api_mcp.mcp")  # the 0.2.0 loggers MCP audit records reached
LEGACY_REMOVED_IN = "0.5.0"  # the logger admin_api_mcp.mcp.audit and the record attribute mcp_audit
_warned: list = []  # the deprecation warning of LEGACY_LOGGER, logged once per process
MESSAGE = (
    "%(channel)s %(operation)r user=%(user)s token=%(token)r ip=%(ip)r model=%(model)r pk=%(pk)r view=%(view)r "
    "action=%(action)r pks=%(pks)r all=%(all)s dry_run=%(dry_run)s confirm=%(confirm)s outcome=%(outcome)r"
)


def channel(request) -> str | None:
    """``"MCP"`` for an MCP tool call, ``"API"`` for a REST request, ``None`` for the HTML admin."""
    if getattr(request, "is_mcp", False):  # pragma: no mutate, a None default is as falsy
        return "MCP"
    return "API" if getattr(request, "is_api", False) else None  # pragma: no mutate, a None default is as falsy


def token_prefix(request) -> str | None:
    """The prefix of the token that authenticated ``request``, ``None`` for a session or ``mcp_serve --user``."""
    return getattr(getattr(request, "api_token", None), "prefix", None)


def log(request, operation: str | None, arguments, outcome: str) -> None:
    """One INFO record: channel, operation (the MCP tool, or the REST method and URL name), user pk, token
    prefix, IP, the target named in ``arguments`` (MCP tool arguments) and the outcome, ``ok`` or the error code.
    ``data``, ``params`` and ``confirm_token`` are left out; caller strings are logged with repr."""
    args = arguments if isinstance(arguments, dict) else {}
    record = {
        "channel": channel(request),
        "operation": operation,
        "user": getattr(getattr(request, "user", None), "pk", None),
        "token": token_prefix(request),
        "ip": request.META.get("REMOTE_ADDR"),
        "model": args.get("model"),
        "pk": args.get("id", args.get("pk")),
        "view": args.get("view"),
        "action": args.get("action"),
        "pks": args.get("ids", args.get("pks")),
        "all": args.get("all") is True,
        "dry_run": args.get("dry_run") is True,
        "confirm": args.get("confirm") is True,
        "outcome": outcome,
    }
    extra, target = {"audit": record}, logger
    if record["channel"] == "MCP":  # the 0.2.0 names, until LEGACY_REMOVED_IN
        extra["mcp_audit"] = {"tool": operation, **record}
        target = _legacy_logger() or logger
    target.info(MESSAGE, record, extra=extra)


def _legacy_logger():
    """The logger ``admin_api_mcp.mcp.audit`` while a project configures it or its parent ``admin_api_mcp.mcp``
    (handlers or a level), else ``None``. It takes the MCP records then, and one warning that it is renamed."""
    if not any(logging.getLogger(name).handlers or logging.getLogger(name).level for name in LEGACY_NAMES):
        return None
    legacy = logging.getLogger(LEGACY_LOGGER)
    if not _warned:
        legacy.warning(renamed(f"The logger {LEGACY_LOGGER}", logger.name, LEGACY_REMOVED_IN))
        _warned.append(LEGACY_LOGGER)  # pragma: no mutate, any item marks it warned
    return legacy


def rest_arguments(request) -> dict:
    """The target of a REST request under the MCP argument names: ``model`` (``app.model``, ``app.parent/child``
    when nested), ``id``, ``view``, ``action``, an action's ``ids`` and ``all``, ``dry_run``, and ``confirm`` when
    the request carries a ``Confirm-Token``."""
    from .views.changelist import CONFIRM_TOKEN_HEADER, DRY_RUN_VALUES
    from .views.nested import parse_nested
    from .writes import parse_json_body

    kwargs, segments = dict(request.resolver_match.kwargs) if request.resolver_match else {}, ()
    if "nested" in kwargs:
        with contextlib.suppress(ApiError):
            segments, _, _, tail = parse_nested(kwargs["nested"])
            kwargs.update(tail)
    path = ModelPath(kwargs["app_label"], kwargs["model_name"], tuple(segments)) if "app_label" in kwargs else None
    arguments = {
        "model": path and path.label,
        "id": kwargs.get("object_id"),
        "view": kwargs.get("view_name"),
        "action": kwargs.get("action_name"),
        "confirm": CONFIRM_TOKEN_HEADER in request.headers,
    }
    # a query or body the request was refused for, or a body a CSRF check already read as a form
    with contextlib.suppress(ApiError, SuspiciousOperation, RawPostDataException, OSError):
        dry_run = request.GET.get("dry_run", "")  # pragma: no mutate, absent and "" both miss DRY_RUN_VALUES
        arguments["dry_run"] = DRY_RUN_VALUES.get(dry_run.lower())
        if arguments["action"]:
            payload = parse_json_body(request)
            arguments.update(ids=payload.get("pks"), all=payload.get("all") is True)
    return arguments


# --- LogEntry: API writes and deletes name their channel and token -------------------------------
def note(request) -> str | None:
    """The LogEntry note of an API request, ``Via API.`` or ``Via MCP.``, with the token prefix when a token
    authenticated it (``Via API, token 1a2b3c4d.``). ``None`` for the HTML admin."""
    via = channel(request)
    if via is None:
        return None
    token = token_prefix(request)
    return f"Via {via}, token {token}." if token else f"Via {via}."


def with_note(request, message):
    """``message`` (the change-message list or a string) as text ending in the request's :func:`note`.
    The HTML admin keeps Django's structured message."""
    text = note(request)
    if text is None:
        return message
    from django.contrib.admin.models import LogEntry

    if isinstance(message, list):
        message = LogEntry(change_message=json.dumps(message)).get_change_message()
    return f"{message or ''} {text}".strip()


def note_deletions(request, entries):
    """Set the request's :func:`note` as the message of the deletion LogEntry rows ``entries`` of an API request.
    Rows are found by pk: an admin override may return other values, and a bulk insert may leave no pk."""
    text = note(request)
    if text is not None:
        from django.contrib.admin.models import LogEntry

        rows = entries if isinstance(entries, (list, tuple)) else [entries]
        pks = [row.pk for row in rows if isinstance(row, LogEntry) and row.pk is not None]
        if pks:
            LogEntry.objects.filter(pk__in=pks).update(change_message=text)
    return entries
