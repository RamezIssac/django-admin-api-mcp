"""Transport-neutral operations behind the API.

Every function takes a Django ``request`` (with ``user``, ``is_api`` and, for list-style
operations, the changelist query in ``request.GET``) and returns a JSON-serializable ``dict``,
or raises :class:`admin_api_mcp.errors.ApiError`. The REST views and the MCP tools are thin
adapters over these functions, so both surfaces share permissions, validation and output.
"""

from __future__ import annotations

import functools

from django.apps import apps
from django.contrib.admin.utils import unquote
from django.db import router, transaction
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext

from . import confirm, deletion, scopes
from .changelist import (
    PER_PAGE_PARAM,
    SHAPE_PARAM,
    SHAPES,
    BadLookup,
    build_changelist,
    describe_columns,
    describe_filters,
    get_columns,
    split_api_params,
)
from .encoders import encode_value
from .errors import InvalidArguments, NotFound, PermissionDeniedError
from .nested import BadParents, ModelPath, Target
from .resolver import resolve
from .sensitive import REDACTED, Redactor


# --------------------------------------------------------------------------------------------
# lookup
# --------------------------------------------------------------------------------------------
def get_model_admin(api_site, request, app_label: str, model_name: str, *, segments=(), parents=()):
    """The API admin for ``app_label.model_name`` (or the admin nested under it at ``segments``,
    inside the objects ``parents``), if exposed and viewable by ``request.user``.

    Sets ``request.admin_api_target`` (:class:`admin_api_mcp.nested.Target`). For a nested admin,
    also prepares ``request`` for it (e.g. ``request.subadmin``): every ancestor is loaded through
    its admin and must be viewable.
    """
    path = ModelPath(app_label, model_name, tuple(segments))
    chain = api_site.get_admin_chain(path)
    if chain is None:
        raise NotFound()
    model_admin = chain[-1]
    parents = list(parents or ())
    if len(parents) != path.depth:
        raise BadParents(
            f"{path.label} needs {path.depth} parent pk(s), one per level, got {len(parents)}."
            if path.depth
            else f"{path.label} is not nested: no parents expected."
        )
    if path.depth:
        api_site.prepare_nested_request(model_admin, request, parents)
    if not model_admin.has_view_or_change_permission(request):
        raise PermissionDeniedError(_denied(gettext("You may not view %(models)s."), model_admin))
    # Second line of defense: also enforced in ApiAdminMixin.has_*_permission, but an admin may
    # override those without calling super().
    scopes.check(request, model_admin.opts, "view")
    request.admin_api_target = Target(api_site, path, parents, chain)
    return model_admin


def get_model_admin_by_label(api_site, request, label: str, parents=()):
    """Same as :func:`get_model_admin` for ``"app_label.model_name"`` or a nested path
    ``"app_label.model_name/child/grandchild"``."""
    path = ModelPath.parse(label)
    return get_model_admin(api_site, request, path.app_label, path.model_name, segments=path.segments, parents=parents)


def get_object(model_admin, request, object_id):
    obj = model_admin.get_object(request, unquote(str(object_id)))
    if obj is None:
        raise NotFound(
            gettext("No %(model)s with ID %(id)s.") % {"model": model_admin.opts.verbose_name, "id": object_id}
        )
    return obj


def _denied(message: str, model_admin) -> str:
    """``message`` with the model's verbose names: ``%(model)s`` and ``%(models)s``."""
    opts = model_admin.opts
    return message % {"model": opts.verbose_name, "models": opts.verbose_name_plural}


# --------------------------------------------------------------------------------------------
# read
# --------------------------------------------------------------------------------------------
def _api_base(api_site):
    try:
        return reverse(f"{api_site.name}:index")
    except NoReverseMatch:  # API urls not mounted (e.g. MCP only)
        return None


def registry(api_site, request) -> dict:
    """The apps/models the current user may use, with their permissions.

    Nested admins are listed too, after a viewable parent, with ``path``, ``nested_under`` (the
    model of each parent pk) and ``url_template`` (``{0}``, ``{1}``… stand for the parent pks).
    """
    base = _api_base(api_site)
    app_dict: dict[str, dict] = {}

    def add(model_admin, path, ancestors):
        if not model_admin.has_module_permission(request):
            return
        perms = model_admin.get_model_perms(request)
        if not any(perms.values()):
            return
        opts = model_admin.model._meta
        app = app_dict.setdefault(
            opts.app_label,
            {
                "app_label": opts.app_label,
                "name": str(apps.get_app_config(opts.app_label).verbose_name),
                "models": [],
            },
        )
        entry = {
            "model": opts.model_name,
            "object_name": opts.object_name,
            "name": str(opts.verbose_name),
            "name_plural": str(opts.verbose_name_plural),
            "perms": perms,
            "url": path.url(base) if base and not path.depth else None,
        }
        if path.depth:
            entry["path"] = path.label
            entry["nested_under"] = list(ancestors)
            entry["url_template"] = path.url_template(base) if base else None
        app["models"].append(entry)
        # children need a viewable parent object
        if not model_admin.has_view_or_change_permission(request):
            return
        for segment, child in api_site.get_api_children(model_admin).items():
            add(child, path.child(segment), [*ancestors, opts.label_lower])

    for model, model_admin in api_site.exposed_admins():
        add(model_admin, ModelPath(model._meta.app_label, model._meta.model_name), [])
    app_list = sorted(app_dict.values(), key=lambda a: a["name"].lower())
    for app in app_list:
        app["models"].sort(key=lambda m: (m["name"].lower(), m.get("path", "")))
    return {"version": api_site.version, "apps": app_list}


def child_links(request, model_admin, pk=None) -> list[dict]:
    """The admins nested under ``model_admin`` that ``request.user`` may view.

    ``[{"segment", "model" (path), "admin", "name", "name_plural"}]``, plus ``"parents"`` and
    ``"url"`` (REST, ``None`` if not mounted) when the (encoded) ``pk`` of an object is given.
    No queries.
    """
    target = getattr(request, "admin_api_target", None)
    if target is None:
        return []
    base = _api_base(target.api_site) if pk is not None else None
    out = []
    for segment, child in target.api_site.get_api_children(model_admin).items():
        if not child.has_view_or_change_permission(request):  # includes token scopes
            continue
        path = target.path.child(segment)
        opts = child.model._meta
        link = {
            "segment": segment,
            "model": path.label,
            "admin": child,
            "name": str(opts.verbose_name),
            "name_plural": str(opts.verbose_name_plural),
        }
        if pk is not None:
            link["parents"] = [*target.parents, pk]
            link["url"] = path.url(base, link["parents"]) if base else None
        out.append(link)
    return out


def changelist(api_site, model_admin, request) -> dict:
    """Django's changelist as data. Filters, search, ordering and paging come from ``request.GET``
    in the admin's own format; ``_shape`` and ``_per_page`` are API-owned."""
    api_params = split_api_params(request)

    shape = api_params.get(SHAPE_PARAM) or "objects"
    if shape not in SHAPES:
        raise BadLookup(f"{SHAPE_PARAM} must be one of: {', '.join(SHAPES)}.")
    per_page = None
    if PER_PAGE_PARAM in api_params:
        per_page = _bounded_int(api_params[PER_PAGE_PARAM], PER_PAGE_PARAM, api_site.max_page_size, BadLookup)

    columns = get_columns(model_admin, request)
    cl = build_changelist(model_admin, request, columns, per_page=per_page)

    pk_name = model_admin.model._meta.pk.attname
    redactor = Redactor(model_admin, request)
    redacted = [redactor(c.key) for c in columns]
    rows = [
        [encode_value(getattr(obj, pk_name))]
        + [REDACTED if hide else redactor.redact(c.value(obj, model_admin)) for c, hide in zip(columns, redacted)]
        for obj in cl.result_list
    ]
    keys = ["pk"] + [c.key for c in columns]

    showing_all = (cl.show_all and cl.can_show_all) or not cl.multi_page
    pages = 1 if showing_all else cl.paginator.num_pages
    page = 1 if showing_all else cl.page_num
    payload = {
        "count": cl.result_count,
        "page": page,
        "pages": pages,
        "per_page": cl.list_per_page,
        "next": _page_url(request, page + 1) if page < pages else None,
        "previous": _page_url(request, page - 1) if page > 1 else None,
    }
    if shape == "columnar":
        payload["columns"] = keys
        payload["rows"] = rows
    else:
        payload["results"] = [dict(zip(keys, row)) for row in rows]
    return payload


def _bounded_int(value, name, maximum, error) -> int:
    """``value`` (an int or a query-string value) as an int from 1 to ``maximum``, else ``error``."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0
    if not 1 <= number <= maximum:
        raise error(f"{name} must be between 1 and {maximum}.")
    return number


def _page_url(request, page):
    from django.contrib.admin.views.main import PAGE_VAR

    query = request.api_query.copy()
    query[PAGE_VAR] = page
    return f"{request.path}?{query.urlencode()}"


def schema(
    api_site, model_admin, request, *, instance=None, row_id: str = "pk", max_filter_choices: int | None = None
) -> dict:
    """What the list endpoint accepts and returns, plus form fields and actions. ``input_schema`` is built
    once, for ``instance`` when given, with inline rows keyed by ``row_id``. ``max_filter_choices`` caps the
    choices listed per filter (:func:`~admin_api_mcp.changelist.describe_filters`)."""
    from django.contrib.admin.views.main import ALL_VAR, ORDER_VAR, PAGE_VAR, SEARCH_VAR

    from .actions import describe_actions
    from .jsonschema import input_schemas
    from .writes import describe_form

    split_api_params(request)
    columns = get_columns(model_admin, request)
    cl = build_changelist(model_admin, request, columns, schema_only=True)
    opts = model_admin.model._meta
    search_fields = list(model_admin.get_search_fields(request) or ())
    payload = {
        "model": {
            "app_label": opts.app_label,
            "model": opts.model_name,
            "name": str(opts.verbose_name),
            "name_plural": str(opts.verbose_name_plural),
            "pk": opts.pk.attname,
        },
        "perms": model_admin.get_model_perms(request),
        "columns": describe_columns(columns, model_admin, request),
        "filters": describe_filters(cl, max_filter_choices),
        "search": {
            "enabled": bool(search_fields),
            "param": SEARCH_VAR,
            "help_text": str(model_admin.search_help_text or "") or None,
        },
        "ordering": {
            "param": ORDER_VAR,
            "format": "dot-separated order_index values, prefix '-' for descending, e.g. '2.-0'; "
            "'pk' sorts on the primary key",
            "default": [str(o) for o in (model_admin.get_ordering(request) or ())],
        },
        "date_hierarchy": model_admin.date_hierarchy,
        "pagination": {
            "page_param": PAGE_VAR,
            "per_page": resolve(model_admin, "list_per_page", request),
            "per_page_param": PER_PAGE_PARAM,
            "max_per_page": api_site.max_page_size,
            "show_all_param": ALL_VAR,
            "max_show_all": model_admin.list_max_show_all,
        },
        "shapes": {"param": SHAPE_PARAM, "values": list(SHAPES), "default": "objects"},
        "form": describe_form(model_admin, request) if model_admin.has_add_permission(request) else None,
        "input_schema": input_schemas(model_admin, request, instance, row_id=row_id),
        "actions": describe_actions(model_admin, request),
    }
    payload["views"] = describe_views(model_admin, request)
    target = getattr(request, "admin_api_target", None)
    if target is not None and target.path.depth:
        payload["model"]["path"] = target.path.label
        payload["model"]["parents"] = list(target.parents)
    children = child_links(request, model_admin)
    if children:
        payload["children"] = [{k: link[k] for k in ("segment", "model", "name", "name_plural")} for link in children]
    return payload


def _changelist_url(request):
    target = getattr(request, "admin_api_target", None)
    if target is None:
        return None
    base = _api_base(target.api_site)
    return target.path.url(base, target.parents) if base else None


def describe_views(model_admin, request) -> list[dict]:
    """The custom views (``@admin_api_mcp.view``) ``request.user`` may run, with their REST url
    (``{pk}`` stands for the object of a detail view)."""
    from .custom_views import available_views

    base = _changelist_url(request)
    out = []
    for spec in available_views(model_admin, request):
        entry = spec.describe()
        entry["methods"] = list(spec.methods)
        if base is not None:
            entry["url"] = f"{base}{{pk}}/views/{spec.name}/" if spec.detail else f"{base}views/{spec.name}/"
        out.append(entry)
    return out


def object_views(model_admin, request, obj, *, mcp=False, read_only=False) -> list:
    """The detail views ``request.user`` may run on ``obj``."""
    from .custom_views import available_views, has_view_permission

    return [
        spec
        for spec in available_views(model_admin, request, mcp=mcp, read_only=read_only)
        if spec.detail and has_view_permission(model_admin, request, spec, obj)
    ]


def detail(model_admin, request, object_id) -> dict:
    from .custom_views import view_url
    from .detail import serialize_object

    obj = get_object(model_admin, request, object_id)
    check_view_permission(model_admin, request, obj)
    payload = serialize_object(model_admin, request, obj)
    children = child_links(request, model_admin, payload["pk"])
    if children:
        payload["children"] = {link["segment"]: link["url"] for link in children}
    views = object_views(model_admin, request, obj)
    if views and "views" not in payload:  # a model field named "views" wins
        base = _changelist_url(request)
        payload["views"] = {spec.name: view_url(spec, base, obj.pk) for spec in views}
    return payload


HISTORY_LIMIT = 20
HISTORY_MAX_LIMIT = 100


def history(model_admin, request, object_id, limit=None) -> dict:
    """The admin history (LogEntry) of one object, newest first, as the admin's history page shows
    it: on the same permission, with the same change messages."""
    from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry
    from django.contrib.admin.options import get_content_type_for_model

    actions = {ADDITION: "added", CHANGE: "changed", DELETION: "deleted"}
    limit = _bounded_int(HISTORY_LIMIT if limit is None else limit, "'limit'", HISTORY_MAX_LIMIT, InvalidArguments)
    obj = get_object(model_admin, request, object_id)
    check_view_permission(model_admin, request, obj)
    entries = list(
        LogEntry.objects.filter(object_id=str(obj.pk), content_type=get_content_type_for_model(obj))
        .select_related("user")
        .order_by("-action_time", "-pk")[: limit + 1]
    )
    payload = {
        "object": encode_value(obj),
        "history": [
            {
                "when": encode_value(entry.action_time),
                "user": entry.user.get_username(),
                "action": actions.get(entry.action_flag),
                "message": entry.get_change_message(),
            }
            for entry in entries[:limit]
        ],
    }
    if len(entries) > limit:
        payload["hint"] = gettext("Only the newest %(limit)s entries are shown; limit goes up to %(max)s.") % {
            "limit": limit,
            "max": HISTORY_MAX_LIMIT,
        }
    return payload


# --------------------------------------------------------------------------------------------
# write safety: dry runs, previews and the confirm token of AdminApiSite(require_dry_run=True)
# --------------------------------------------------------------------------------------------
def _gated(model_admin, request) -> bool:
    """Does the API site of ``request`` require a confirm token for writes to ``model_admin``?
    ``False`` for a request that did not come through a site (no ``admin_api_target``)."""
    target = getattr(request, "admin_api_target", None)
    return target is not None and target.api_site.requires_dry_run(model_admin)


def _scope(request, arguments: dict) -> dict:
    """What a confirm token covers: the target model and parents plus the write's own ``arguments``.
    Parent IDs count as strings, as REST reads them from the URL."""
    target = request.admin_api_target
    return {"model": target.path.label, "parents": [str(pk) for pk in target.parents], **arguments}


def _issue(request, operation: str, arguments: dict, state) -> str:
    """A confirm token for ``operation`` with ``arguments`` on the request's target, pinning ``state``."""
    return confirm.issue(request.admin_api_target.api_site, request, operation, _scope(request, arguments), state)


def _confirmed(model_admin, request, token, operation: str, arguments: dict, state, run, *, missing=""):
    """A gated real write: read ``state()`` (it may lock rows), spend ``token`` and ``run()`` in one transaction;
    a failed write leaves the token unspent. Without a token: 409 ``dry_run_required``, ``missing`` its detail."""
    if not token:
        raise confirm.DryRunRequired(
            missing
            or gettext(
                "This server requires a dry run first. Call again with dry_run=true, then repeat the call "
                "without dry_run and pass the confirm_token the dry run returned."
            )
        )
    with transaction.atomic(using=router.db_for_write(model_admin.model)):
        site = request.admin_api_target.api_site
        confirm.verify(site, token, request, operation, _scope(request, arguments), state())
        return run()


def _dry_run(model_admin, request, check, note: str, operation: str, arguments: dict, obj) -> dict:
    """``check()`` with ``request.is_dry_run`` set: ``{"dry_run", "valid", "note"}``, or ``"valid": false`` with
    ``"errors"``. On a gated admin a valid dry run adds the ``confirm_token`` of the real write."""
    from .custom_views import InvalidParams
    from .writes import ValidationFailed

    request.is_dry_run = True
    try:
        check()
    except (ValidationFailed, InvalidParams) as exc:
        return {"dry_run": True, "valid": False, "errors": exc.extra}
    finally:
        request.is_dry_run = False
    out = {"dry_run": True, "valid": True, "note": note}
    if _gated(model_admin, request):
        out["confirm_token"] = _issue(request, operation, arguments, confirm.write_state(model_admin, request, obj))
        out["note"] = gettext(
            "Valid. Nothing was saved. To save, repeat the call without dry_run and pass this confirm_token."
        )
    return out


# --------------------------------------------------------------------------------------------
# write
# --------------------------------------------------------------------------------------------
def _reloaded(model_admin, request, obj):
    """``obj`` as stored after the save: signals and DB expressions may have changed it behind
    the instance's back."""
    fresh = model_admin.get_queryset(request).filter(pk=obj.pk).first()
    if fresh is None:  # saved, but outside the API queryset
        obj.refresh_from_db()
        return obj
    return fresh


def _save(model_admin, request, obj, payload, *, change: bool, partial: bool, dry_run: bool = False) -> dict:
    """The write, then the saved object as stored. ``dry_run`` validates only and returns ``{}``."""
    from .detail import serialize_object, serialize_totals
    from .writes import save_from_payload

    result, messages = save_from_payload(
        model_admin, request, obj, payload, change=change, partial=partial, dry_run=dry_run
    )
    if dry_run:
        return {}
    obj = _reloaded(model_admin, request, result.obj)
    out = serialize_object(model_admin, request, obj)
    totals = serialize_totals(model_admin, request, obj)
    if totals:
        out["totals"] = totals
    if messages:
        out["messages"] = messages
    return out


def _write(model_admin, request, obj, payload, arguments: dict, *, partial=False, dry_run, confirm_token):
    """A create (``obj`` is ``None``) or update whose permission is checked; ``payload`` may be a callable,
    parsed now. ``dry_run`` and ``confirm_token`` as in :func:`create`."""
    change = obj is not None
    operation = "update" if change else "create"
    payload = payload() if callable(payload) else payload
    arguments = {**arguments, "data": payload}
    save = functools.partial(_save, model_admin, request, obj, payload, change=change, partial=partial)
    if dry_run:
        note = gettext("Valid. Nothing was saved; totals come with the real write.")
        return _dry_run(model_admin, request, functools.partial(save, dry_run=True), note, operation, arguments, obj)
    if _gated(model_admin, request):
        state = functools.partial(confirm.write_state, model_admin, request, obj, lock=True)
        return _confirmed(model_admin, request, confirm_token, operation, arguments, state, save)
    return save()


def check_view_permission(model_admin, request, obj) -> None:
    if not model_admin.has_view_or_change_permission(request, obj):
        raise PermissionDeniedError(_denied(gettext("You may not view this %(model)s."), model_admin))


def check_delete_permission(model_admin, request, obj) -> None:
    if not model_admin.has_delete_permission(request, obj):
        raise PermissionDeniedError(_denied(gettext("You may not delete this %(model)s."), model_admin))
    scopes.check(request, model_admin.opts, "delete")


def check_add_permission(model_admin, request) -> None:
    if not model_admin.has_add_permission(request):
        raise PermissionDeniedError(_denied(gettext("You may not add %(models)s."), model_admin))
    scopes.check(request, model_admin.opts, "add")


def check_change_permission(model_admin, request, obj) -> None:
    if not model_admin.has_change_permission(request, obj):
        raise PermissionDeniedError(_denied(gettext("You may not change this %(model)s."), model_admin))
    scopes.check(request, model_admin.opts, "change")


def create(model_admin, request, payload, *, dry_run=False, confirm_token=None) -> dict:
    """Save a new object; ``payload`` may be a callable, parsed after the permission check. ``dry_run``
    validates only and returns ``{"dry_run", "valid", ...}``; a gated admin needs that dry run's ``confirm_token``."""
    check_add_permission(model_admin, request)
    return _write(model_admin, request, None, payload, {}, dry_run=dry_run, confirm_token=confirm_token)


def update(model_admin, request, object_id, payload, *, partial: bool, dry_run=False, confirm_token=None) -> dict:
    """Change the object ``object_id``; ``partial`` keeps the fields ``payload`` leaves out. ``dry_run`` and
    ``confirm_token`` as in :func:`create`."""
    obj = get_object(model_admin, request, object_id)
    check_change_permission(model_admin, request, obj)
    arguments = {"pk": str(object_id), "partial": partial}
    options = {"partial": partial, "dry_run": dry_run, "confirm_token": confirm_token}
    return _write(model_admin, request, obj, payload, arguments, **options)


def _delete_state(model_admin, request, obj, *, lock=False, preview=None) -> dict:
    """What a delete's confirm token pins: the object's row, the admin's extra state and what the
    delete would remove (cascades, protected objects)."""
    state = confirm.write_state(model_admin, request, obj, lock=lock)
    return {**state, "preview": preview or deletion.delete_preview(model_admin, request, obj)}


def delete_preview(model_admin, request, object_id) -> dict:
    """What deleting the object would remove, as the admin's confirmation page lists it. On a gated admin
    it carries the ``confirm_token`` :func:`delete` needs."""
    obj = get_object(model_admin, request, object_id)
    check_delete_permission(model_admin, request, obj)
    preview = deletion.delete_preview(model_admin, request, obj)
    if _gated(model_admin, request):
        state = _delete_state(model_admin, request, obj, preview=preview)
        return {**preview, "confirm_token": _issue(request, "delete", {"pk": str(object_id)}, state)}
    return preview


def delete(model_admin, request, object_id, *, confirm_token=None) -> dict:
    """Delete the object through the admin's ``delete_model``, with its LogEntry. A gated admin needs the
    ``confirm_token`` of :func:`delete_preview`."""
    obj = get_object(model_admin, request, object_id)
    check_delete_permission(model_admin, request, obj)
    run = functools.partial(deletion.delete_object, model_admin, request, obj)
    if not _gated(model_admin, request):
        return {"deleted": run()}
    state = functools.partial(_delete_state, model_admin, request, obj, lock=True)
    missing = gettext(
        "This server requires a preview first. Preview the delete, then repeat it with the "
        "confirm_token the preview returned."
    )
    arguments = {"pk": str(object_id)}
    return {
        "deleted": _confirmed(model_admin, request, confirm_token, "delete", arguments, state, run, missing=missing)
    }


def run_view(
    model_admin,
    request,
    name: str,
    *,
    object_id=None,
    data=None,
    dry_run=False,
    confirm_token=None,
    mcp=False,
    read_only=False,
) -> dict:
    """Run a custom view (:func:`admin_api_mcp.custom_views.run_view`). ``dry_run`` checks a write view's
    permissions and params without running it, and runs a read view. A gated admin's write view needs the
    ``confirm_token`` of a valid dry run."""
    from . import custom_views

    spec = custom_views.get_view(model_admin, request, name, mcp=mcp, read_only=read_only)
    obj = custom_views.view_object(model_admin, request, spec, object_id)
    custom_views.check_view_permission(model_admin, request, spec, obj)  # 404 and 403 come before a 409
    data = {} if data is None else data
    run = functools.partial(custom_views.run_view, model_admin, request, spec, obj, data)
    if dry_run and not spec.writes:
        return {**run(), "dry_run": True, "note": gettext("A read-only view; it ran and changed nothing.")}
    arguments = {"view": name, "pk": None if object_id is None else str(object_id), "params": data}
    if dry_run:
        check = functools.partial(custom_views.clean_params, spec, request, data)
        note = gettext("Valid. The view did not run; nothing was saved.")
        return _dry_run(model_admin, request, check, note, "run_view", arguments, obj)
    if spec.writes and _gated(model_admin, request):
        state = functools.partial(confirm.write_state, model_admin, request, obj, lock=True)
        return _confirmed(model_admin, request, confirm_token, "run_view", arguments, state, run)
    return run()


def run_action(model_admin, request, name: str, payload: dict, *, confirm_token=None) -> dict:
    """Preview an admin action on ``{"pks": [...]}`` or ``{"all": true}``, or run it with ``"confirm": true``;
    with ``all``, the changelist filters in ``request.GET`` narrow the queryset. On a gated admin the preview
    carries the ``confirm_token`` the run needs."""
    from . import actions
    from .writes import InvalidJson

    selection = actions.select(model_admin, request, name, payload)
    confirmed = payload.get("confirm", False)
    if not isinstance(confirmed, bool):
        raise InvalidJson("'confirm' must be true or false.")
    ids = None if selection.select_all else sorted(str(pk) for pk in selection.pks)
    arguments = {"action": selection.name, "ids": ids, "filters": dict(request.GET.lists())}
    gated = _gated(model_admin, request)
    if not confirmed:
        out = actions.preview(model_admin, request, selection)
        if gated:
            out["confirm_token"] = _issue(request, "run_action", arguments, selection.state())
        return out
    run = functools.partial(actions.execute, model_admin, request, selection)
    if not gated:
        return run()
    missing = gettext(
        "This server requires a preview first. Call again without confirm, then repeat the call "
        "with confirm=true and the confirm_token the preview returned."
    )
    return _confirmed(
        model_admin, request, confirm_token, "run_action", arguments, selection.state, run, missing=missing
    )
