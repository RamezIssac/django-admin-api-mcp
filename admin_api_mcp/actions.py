"""Run admin actions through the API.

``POST /v1/<app>/<model>/actions/<name>/`` with ``{"pks": [...]}`` or ``{"all": true}``
(``all`` honours the changelist filters passed as query parameters) returns a preview;
``"confirm": true`` runs the action.

The action runs exactly like in the admin: same ``get_actions()`` (or the ``api_actions`` /
``get_api_actions`` twin), same queryset (changelist filters + selection), and a POST request
carrying ``action``, ``_selected_action`` and ``post`` so confirmation-style actions such as
``delete_selected`` complete. Permissions are stricter than the admin's: see :func:`available_actions`.

An action that returns an ``HttpResponse`` (file export, intermediate page) cannot be
represented in JSON: its transaction is rolled back and ``400 action_not_supported`` is
returned. Give it an API twin, a method ``api_<action_name>(self, request, queryset)``
returning JSON-serializable data, to expose it.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from django.contrib.admin import helpers
from django.contrib.admin.utils import model_format_dict
from django.core.exceptions import PermissionDenied
from django.db import router, transaction
from django.http import HttpResponseBase, QueryDict

from . import scopes
from .changelist import build_changelist, get_columns, split_api_params
from .deletion import deletion_summary
from .encoders import encode_value
from .errors import ApiError, NotFound, PermissionDeniedError
from .writes import InvalidJson, as_post_request


class ActionNotSupported(ApiError):
    status = 400
    code = "action_not_supported"


class UnknownAction(NotFound):
    hint_capabilities = True  # also raised for an action the user may not run


class NothingSelected(ApiError):
    status = 400
    code = "nothing_selected"


def action_parts(action):
    """``(func, name, description)`` for Django < 6.1 tuples and >= 6.1 ``Action`` objects."""
    if hasattr(action, "func"):
        return action.func, action.name, action.description
    return action[0], action[1], action[2]


def api_twin(model_admin, name):
    twin = getattr(model_admin, f"api_{name}", None)
    return twin if callable(twin) else None


def available_actions(model_admin, request) -> dict:
    """``get_actions()`` less the actions the request may not run. Every operation in
    :func:`scopes.required_ops` needs a scope; an action that declares no built-in permission also
    needs the user's change permission (``get_actions()`` already checked the declared ones)."""
    out = {}
    can_change = None
    for name, action in model_admin.get_actions(request).items():
        declared = getattr(action_parts(action)[0], "allowed_permissions", ())
        ops = scopes.required_ops(declared, writes="view" not in declared)
        if not all(scopes.request_allows(request, model_admin.opts, op) for op in ops):
            continue
        if ops.isdisjoint(declared):  # nothing built-in declared: ops is the implied {"change"}
            if can_change is None:
                can_change = model_admin.has_change_permission(request)
            if not can_change:
                continue
        out[name] = action
    return out


def describe_actions(model_admin, request) -> list[dict]:
    out = []
    names = model_format_dict(model_admin.opts)
    for action in available_actions(model_admin, request).values():
        _func, name, description = action_parts(action)
        out.append(
            {
                "name": name,
                "description": str(description % names),
                "api_twin": api_twin(model_admin, name) is not None,
            }
        )
    return out


PREVIEW_OBJECTS = 20  # objects an action preview names; "more" counts the rest


@dataclass
class Selection:
    """An action the user may run and the objects it would run on."""

    name: str
    func: Any
    description: str
    queryset: Any
    count: int
    select_all: bool
    pks: list

    def state(self) -> list[str]:
        """The pks the selection holds now, sorted: what an action's confirm token is bound to."""
        return sorted(str(pk) for pk in self.queryset.values_list("pk", flat=True))


def select(model_admin, request, name, payload: dict) -> Selection:
    """The action ``name`` and its objects: ``{"pks": [...]}`` or ``{"all": true}`` (with the
    changelist filters in ``request.GET``). Raises before anything runs."""
    if not isinstance(payload, dict):
        raise InvalidJson("The action payload must be an object.")
    actions = available_actions(model_admin, request)
    if name not in actions:
        raise UnknownAction(f"No action {name!r} (or no permission).")
    func, name, description = action_parts(actions[name])

    select_all = bool(payload.get("all"))
    pks = payload.get("pks") or []
    if not select_all and (not isinstance(pks, list) or not pks):
        raise NothingSelected('Send {"pks": [...]} or {"all": true}.')

    split_api_params(request)
    cl = build_changelist(model_admin, request, get_columns(model_admin, request))
    queryset = cl.get_queryset(request)
    if not select_all:
        queryset = queryset.filter(pk__in=pks)
    count = queryset.count()
    if not count:
        raise NothingSelected("No objects match the selection.")
    description = str(description % model_format_dict(model_admin.opts))
    return Selection(name, func, description, queryset, count, select_all, pks)


def preview(model_admin, request, selection: Selection) -> dict:
    """What running ``selection`` would do; runs nothing. ``delete_selected`` without an ``api_`` twin
    adds the admin's delete confirmation data as ``preview``."""
    objects = list(selection.queryset[:PREVIEW_OBJECTS])
    out = {
        "action": selection.name,
        "description": selection.description,
        "count": selection.count,
        "objects": [encode_value(obj) for obj in objects],
    }
    if selection.count > len(objects):
        out["more"] = selection.count - len(objects)
    # by name: wrappers such as subadmin's keep it
    if selection.name == "delete_selected" and not api_twin(model_admin, selection.name):
        out["preview"] = deletion_summary(model_admin, request, selection.queryset)
    out["confirm_required"] = True
    return out


def execute(model_admin, request, selection: Selection) -> dict:
    """Run ``selection`` the way the admin's changelist form does."""
    name = selection.name
    data = QueryDict(mutable=True)
    data["action"] = name
    data["post"] = "yes"
    data["index"] = "0"
    if selection.select_all:
        data["select_across"] = "1"
    else:
        data.setlist(helpers.ACTION_CHECKBOX_NAME, [str(pk) for pk in selection.pks])
    data._mutable = False
    post_request = as_post_request(request, data)

    twin = api_twin(model_admin, name)
    try:
        with transaction.atomic(using=router.db_for_write(model_admin.model)):
            result = (twin or partial(selection.func, model_admin))(post_request, selection.queryset)
            if isinstance(result, HttpResponseBase):
                transaction.set_rollback(True)
    except PermissionDenied as exc:
        raise PermissionDeniedError(str(exc) or None) from exc
    if isinstance(result, HttpResponseBase):
        raise ActionNotSupported(
            f"Action {name!r} returned a page/file (e.g. a confirmation or export); nothing was changed. "
            f"Define api_{name}(self, request, queryset) on the admin to expose it in the API."
        )
    return {
        "action": name,
        "count": selection.count,
        "messages": post_request._messages.captured(),
        "result": encode_value(result),
    }


def run_action(model_admin, request, name, payload: dict) -> dict:
    """The preview of the action, or with ``"confirm": true`` in ``payload`` its run."""
    selection = select(model_admin, request, name, payload)
    confirmed = payload.get("confirm", False)
    if not isinstance(confirmed, bool):
        raise InvalidJson("'confirm' must be true or false.")
    return execute(model_admin, request, selection) if confirmed else preview(model_admin, request, selection)
