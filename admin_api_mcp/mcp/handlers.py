"""The MCP tools: thin adapters over :mod:`admin_api_mcp.services`.

Each handler is ``handler(mcp_site, request, arguments) -> dict``. They run synchronously in
a Django request context and raise :class:`admin_api_mcp.errors.ApiError` on failure.
"""

from __future__ import annotations

import copy
import math

from django.contrib.admin.utils import NotRelationField, get_fields_from_path
from django.contrib.admin.views.main import ORDER_VAR, PAGE_VAR, SEARCH_VAR
from django.core.exceptions import FieldDoesNotExist
from django.http import QueryDict
from django.utils.translation import gettext

from .. import actions, custom_views, services
from ..changelist import (
    LOOKUP_OPERATORS,
    PER_PAGE_PARAM,
    SHAPE_PARAM,
    BadLookup,
    describe_columns,
    describe_lookups,
    get_columns,
)
from ..deprecation import renamed
from ..errors import InvalidArguments, NotFound, PermissionDeniedError
from ..nested import ModelPath
from ..scopes import OPS
from .resolve import DEFAULT_LIMIT, MAX_LIMIT, MAX_TERMS, allowed_targets, resolve_entities
from .sites import logger
from .tools import (
    ANY_OBJECT,
    CONFIRM_TOKEN_ARG,
    DATA_ARG,
    DRY_RUN_ARG,
    FILTERS_ARG,
    ID_ARG,
    MODEL_ARG,
    PARENTS_ARG,
    PK_ALIAS_ARG,
    PK_ALIASES_REMOVED_IN,
    ToolSpec,
    obj,
)

# The query keys list_objects sets itself, each with the argument that sets it (None: no argument).
RESERVED_FILTER_KEYS = {
    SEARCH_VAR: "search",
    ORDER_VAR: "ordering",
    PAGE_VAR: "page",
    PER_PAGE_PARAM: "per_page",
    SHAPE_PARAM: None,
    "all": None,
}


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------
def _arg(args: dict, name: str, types=None, *, required=True, default=None):
    value = args.get(name)
    if value is None:
        if required:
            raise InvalidArguments(f"'{name}' is required.")
        return default
    if types is not None and not isinstance(value, types):
        raise InvalidArguments(f"'{name}' has the wrong type.")
    return value


def _aliased(args: dict, name: str, alias: str):
    """``args[name]``, else the deprecated ``args[alias]`` with a warning in the server log."""
    if name not in args and alias in args:
        logger.warning(renamed(f"MCP argument {alias!r}", repr(name), PK_ALIASES_REMOVED_IN))
        return args[alias]
    return args.get(name)


def _id_arg(args: dict, *, required=True):
    """The record ID argument: ``id``, or its deprecated alias ``pk``."""
    value = _arg({"id": _aliased(args, "id", "pk")}, "id", (int, str), required=required)
    if isinstance(value, bool):
        raise InvalidArguments("'id' has the wrong type.")
    return value


def mcp_keys(value):
    """REST keys to MCP keys: a record reference ``{"pk", "str"}`` becomes ``{"id", "label"}``, anywhere."""
    if isinstance(value, list):
        return [mcp_keys(v) for v in value]
    if isinstance(value, dict):
        if value.keys() == {"pk", "str"}:
            return {"id": value["pk"], "label": value["str"]}
        return {k: mcp_keys(v) for k, v in value.items()}
    return value


def _object_keys(data: dict) -> dict:
    """A serialized object for MCP: ``id`` and ``label`` first, inline rows keyed by ``id``."""
    out = {"id": data.pop("pk")}
    if "str" in data:
        out["label"] = data.pop("str")
    out.update(mcp_keys(data))
    for prefix, rows in out.get("inlines", {}).items():
        out["inlines"][prefix] = [{"id": row.pop("pk"), **row} if "pk" in row else row for row in rows]
    return out


def _input_row(row):
    if not isinstance(row, dict) or "id" not in row or "pk" in row:
        return row
    return {**{k: v for k, v in row.items() if k != "id"}, "pk": row["id"]}


def _input_data(data: dict) -> dict:
    """MCP write data for the services: an inline row's ``id`` is the row's ``pk``."""
    inlines = data.get("inlines")
    if not isinstance(inlines, dict):
        return data
    rows = {prefix: [_input_row(r) for r in rs] if isinstance(rs, list) else rs for prefix, rs in inlines.items()}
    return {**data, "inlines": rows}


def _model_admin(site, request, args):
    """The admin for ``model`` (a model path) inside ``parents``. Hiding an admin from MCP hides
    the admins nested under it too."""
    path = ModelPath.parse(_arg(args, "model", str))
    parents = _arg(args, "parents", list, required=False, default=[])
    if any(not isinstance(pk, (int, str)) or isinstance(pk, bool) for pk in parents):
        raise InvalidArguments("'parents' must be a list of IDs.")
    chain = site.api_site.get_admin_chain(path)
    if chain is not None and not all(site.is_exposed(a) for a in chain):
        raise NotFound()
    model_admin = services.get_model_admin_by_label(site.api_site, request, path.label, parents)
    return model_admin, path.label


def _children(site, request, model_admin, pk=None) -> list[dict]:
    return [link for link in services.child_links(request, model_admin, pk) if site.is_exposed(link["admin"])]


def _with_query(request, query: QueryDict):
    """A shallow copy of ``request`` whose GET is ``query`` (the changelist reads request.GET)."""
    req = copy.copy(request)
    query._mutable = False
    req.GET = query
    return req


def _qvalue(value) -> str:
    if value is True:
        return "1"
    if value is False:
        return "0"
    return "" if value is None else str(value)


def _filters_query(args) -> QueryDict:
    filters = _arg(args, "filters", dict, required=False, default={})
    query = QueryDict(mutable=True)
    for key, value in filters.items():
        if key in RESERVED_FILTER_KEYS:
            argument = RESERVED_FILTER_KEYS[key]
            hint = (
                f"pass the '{argument}' argument"
                if argument
                else "list_objects returns one page; pass 'page' and 'per_page' for the others"
            )
            raise InvalidArguments(f"'{key}' is not a filter; {hint}.")
        values = value if isinstance(value, list) else [value]
        query.setlist(str(key), [_qvalue(v) for v in values])
    return query


def _can(site, perms: dict) -> list[str]:
    """The operations of ``perms`` (``get_model_perms``) allowed on this site: only view when read-only."""
    return [op for op in OPS if perms.get(op) and (op == "view" or not site.read_only)]


def _ordering_param(model_admin, request, ordering) -> str:
    """The changelist's ``?o=`` for sortable column names; 'id', 'pk' and the primary key's name sort on the ID."""
    names = ordering if isinstance(ordering, list) else str(ordering).split(",")
    columns = {c["name"]: c for c in describe_columns(get_columns(model_admin, request), model_admin, request)}
    sortable = sorted(n for n, c in columns.items() if c["sortable"])
    id_names = {"id", "pk", model_admin.model._meta.pk.name}
    parts = []
    for raw in names:
        name = str(raw).strip()
        sign = "-" if name.startswith("-") else ""
        name = name[len(sign) :]
        if name in sortable:
            parts.append(f"{sign}{columns[name]['order_index']}")
        elif name in id_names:
            parts.append(f"{sign}pk")
        else:
            raise InvalidArguments(
                f"Cannot order by {name!r}. Sortable columns: {', '.join(dict.fromkeys(['id', *sortable]))}."
            )
    return ".".join(parts)


def _lookups_help(model_admin, request) -> str:
    """What list_objects' filters accept, for a refused filter."""
    return gettext(
        "Filter with a parameter of describe_model's 'filters', or with '<field>__<operator>' on one of: "
        "%(fields)s. Operators: %(operators)s."
    ) % {"fields": ", ".join(describe_lookups(model_admin, request)), "operators": ", ".join(LOOKUP_OPERATORS)}


def _changelist_call(model_admin, request, call):
    """``call()``, a service that reads the changelist's filters; a refused filter gets the lookups help."""
    try:
        return call()
    except BadLookup as exc:
        exc.extra["help"] = _lookups_help(model_admin, request)
        raise


def _id_filters(model_admin, request) -> list:
    """The changelist parameters that take a related record's ID, as Django's RelatedFieldListFilter names them."""
    out = []
    for entry in model_admin.get_list_filter(request):
        path = entry[0] if isinstance(entry, (list, tuple)) else entry
        if not isinstance(path, str):
            continue  # a SimpleListFilter class
        try:
            field = get_fields_from_path(model_admin.model, path)[-1]
        except (FieldDoesNotExist, NotRelationField):
            continue
        if field.is_relation and getattr(field, "target_field", None) is not None:
            out.append(f"{path}__{field.target_field.name}__exact")
    return out


def _empty_search_hint(model_admin, request) -> dict:
    """For a search that found nothing: the fields it looked at and the filters that take a related record's ID."""
    return {
        "searched_fields": list(model_admin.get_search_fields(request) or ()),
        "id_filters": _id_filters(model_admin, request),
        "hint": gettext(
            "Nothing matched the search text in these fields. To find records of a related record, "
            "resolve it with resolve_entities and pass its ID to one of these filters."
        ),
    }


def _too_many_rows_hint(max_rows) -> str:
    return gettext(
        "list_objects pages through the first %(max_rows)s records of a query. For totals, counts or "
        "groupings run a report (a view under 'views' in list_models); to find records, add filters or search."
    ) % {"max_rows": max_rows}


def _ensure_writable(site):
    if site.read_only:
        raise PermissionDeniedError("This MCP server is read-only.", code="read_only")


def _write_result(data: dict, dry_run: bool) -> dict:
    """A create/update result for MCP: the dry run's answer, or ``{"object", "totals", "messages"}``."""
    if dry_run:
        return mcp_keys(data)
    extras = {key: data.pop(key, None) for key in ("totals", "messages")}
    return {"object": _object_keys(data), **{key: value for key, value in extras.items() if value}}


def _describe_filter(site, request, entry: dict) -> dict:
    """A filter for MCP: its choices, or past ``filter_max_choices`` a hint on what its first parameter takes."""
    out = {"title": entry["title"], "parameters": entry["parameters"]}
    if entry["choices"] is not None:
        out["choices"] = [{"display": c["display"], "params": c["params"]} for c in entry["choices"]]
        return out
    values = {"max": site.filter_max_choices, "parameter": entry["parameters"][0]}
    target = allowed_targets(site, request).get(entry["related_model"])
    if target is None or not target.search_fields:  # resolve_entities does not search this kind of record
        out["hint"] = gettext("More than %(max)s choices. Pass the value as '%(parameter)s'.") % values
        return out
    out["name"] = values["name"] = str(target.model._meta.verbose_name)
    out["model"] = target.label
    out["hint"] = (
        gettext(
            "More than %(max)s choices. Find the %(name)s with resolve_entities and pass its ID as '%(parameter)s'."
        )
        % values
    )
    return out


def _views(site, request, model_admin) -> list:
    """The custom views of ``model_admin`` the user may run through this MCP site."""
    return [
        spec
        for spec in custom_views.available_views(model_admin, request, mcp=True, read_only=site.read_only)
        if site.is_view_exposed(model_admin, spec)
    ]


def _view_summary(spec) -> dict:
    out = {"name": spec.name, "description": spec.description or spec.title, "detail": spec.detail}
    if spec.writes:
        out["writes"] = True
    if spec.mcp_tool:
        out["mcp_tool"] = spec.mcp_tool
    return out


def _describe_view(spec) -> dict:
    out = spec.describe()
    out.pop("permissions", None)
    if not spec.mcp_tool:
        out.pop("mcp_tool", None)
    return out


def execute_view(site, request, model_admin, name, *, pk=None, params=None, dry_run=False, confirm_token=None) -> dict:
    """Run a custom view for MCP (``run_view`` and the promoted view tools) through :func:`services.run_view`."""
    spec = custom_views.get_view(model_admin, request, name, mcp=True, read_only=site.read_only)
    if not site.is_view_exposed(model_admin, spec):
        raise NotFound(gettext("No view '%(view)s'.") % {"view": name})
    if params is not None and not isinstance(params, dict):
        raise InvalidArguments("'params' must be an object.")
    out = services.run_view(
        model_admin,
        request,
        name,
        object_id=pk,
        data=params or {},
        dry_run=dry_run,
        confirm_token=confirm_token,
        mcp=True,
        read_only=site.read_only,
    )
    out = mcp_keys(out)
    if "pk" in out:
        out["id"] = out.pop("pk")
    return out


# --------------------------------------------------------------------------------------------
# handlers
# --------------------------------------------------------------------------------------------
def list_models(site, request, args) -> dict:
    data = services.registry(site.api_site, request)
    models = []
    for app in data["apps"]:
        for entry in app["models"]:
            path = ModelPath.parse(entry.get("path") or f"{app['app_label']}.{entry['model']}")
            chain = site.api_site.get_admin_chain(path)
            if chain is None or not all(site.is_exposed(a) for a in chain):
                continue
            item = {
                "name": entry["name"],
                "name_plural": entry["name_plural"],
                "model": path.label,
                "app": app["name"],
                "can": _can(site, entry["perms"]),
            }
            if path.depth:
                item["nested_under"] = entry["nested_under"]
            description = site.get_model_description(chain[-1], request)
            if description:
                item["description"] = description
            if chain[-1].has_view_or_change_permission(request):
                if not site.read_only and (action_names := list(actions.available_actions(chain[-1], request))):
                    item["actions"] = action_names
                views = _views(site, request, chain[-1])
                if views:
                    item["views"] = [_view_summary(spec) for spec in views]
            models.append(item)
    return {"models": models}


def describe_model(site, request, args) -> dict:
    model_admin, label = _model_admin(site, request, args)
    pk = _id_arg(args, required=False)
    instance = None
    if pk is not None:
        instance = services.get_object(model_admin, request, pk)
        services.check_view_permission(model_admin, request, instance)

    query_free = _with_query(request, QueryDict(mutable=True))
    schema = services.schema(
        site.api_site,
        model_admin,
        query_free,
        instance=instance,
        row_id="id",
        max_filter_choices=site.filter_max_choices,
    )
    out = {
        "name": schema["model"]["name"],
        "name_plural": schema["model"]["name_plural"],
        "model": label,
        "id_field": schema["model"]["pk"],
        "can": _can(site, schema["perms"]),
        "columns": [
            {k: c[k] for k in ("name", "label", "type", "sortable", "choices") if k in c} for c in schema["columns"]
        ],
        "filters": [_describe_filter(site, request, f) for f in schema["filters"]],
        "lookups": {"fields": describe_lookups(model_admin, request), "operators": list(LOOKUP_OPERATORS)},
        "search": {"enabled": schema["search"]["enabled"], "help_text": schema["search"]["help_text"]},
        "default_ordering": schema["ordering"]["default"],
        "date_hierarchy": schema["date_hierarchy"],
        "per_page": {"default": site.default_per_page, "max": site.api_site.max_page_size},
    }
    if "parents" in schema["model"]:
        out["parents"] = schema["model"]["parents"]
    children = _children(site, request, model_admin)
    if children:
        out["children"] = [{k: c[k] for k in ("model", "name", "name_plural")} for c in children]
    description = site.get_model_description(model_admin, request)
    if description:
        out["description"] = description
    if site.read_only:
        out["actions"] = []
        out["input_schema"] = {"create": None, "update": None}
    else:
        out["actions"] = schema["actions"]
        out["input_schema"] = schema["input_schema"]
    views = _views(site, request, model_admin)
    if instance is not None:
        views = [
            v for v in views if not v.detail or custom_views.has_view_permission(model_admin, request, v, instance)
        ]
    out["views"] = [_describe_view(spec) for spec in views]
    return out


def list_objects(site, request, args) -> dict:
    model_admin, label = _model_admin(site, request, args)
    query = _filters_query(args)
    search = _arg(args, "search", str, required=False)
    if search:
        query[SEARCH_VAR] = search
    ordering = _arg(args, "ordering", (list, str), required=False)
    if ordering:
        query[ORDER_VAR] = _ordering_param(model_admin, request, ordering)
    page = _arg(args, "page", int, required=False)
    if page is not None:
        query[PAGE_VAR] = str(page)
    per_page = _arg(args, "per_page", int, required=False, default=site.default_per_page)
    query[PER_PAGE_PARAM] = str(per_page)
    max_rows = site.list_max_rows
    if max_rows and ((page or 1) - 1) * per_page >= max_rows:
        raise InvalidArguments(_too_many_rows_hint(max_rows))
    query[SHAPE_PARAM] = "columnar"
    data = _changelist_call(
        model_admin, request, lambda: services.changelist(site.api_site, model_admin, _with_query(request, query))
    )
    data.pop("next", None)
    data.pop("previous", None)
    head = {"model": label}
    if request.admin_api_target.parents:
        head["parents"] = request.admin_api_target.parents
    data["columns"] = ["id", *data["columns"][1:]]
    data["rows"] = mcp_keys(data["rows"])
    if search and data["count"] == 0:
        data.update(_empty_search_hint(model_admin, request))
    if max_rows and data["count"] > max_rows:
        data["pages"] = math.ceil(max_rows / per_page)
        data["hint"] = _too_many_rows_hint(max_rows)
    return {**head, **data}


def get_object(site, request, args) -> dict:
    model_admin, _label = _model_admin(site, request, args)
    data = _object_keys(services.detail(model_admin, request, _id_arg(args)))
    data.pop("children", None)  # REST urls; MCP addresses children by model path + parents
    children = _children(site, request, model_admin, data["id"])
    if children:
        data["children"] = {c["segment"]: {"model": c["model"], "parents": c["parents"]} for c in children}
    # REST gives urls; MCP gives the names of the detail views (run them with run_view)
    declared = custom_views.declared_views(model_admin)
    views = [name for name in data.pop("views", {}) if site._view_listed(model_admin, declared[name])]
    if views:
        data["views"] = views
    return data


def get_history(site, request, args) -> dict:
    model_admin, _label = _model_admin(site, request, args)
    limit = _arg(args, "limit", int, required=False)
    return mcp_keys(services.history(model_admin, request, _id_arg(args), limit))


def create_object(site, request, args) -> dict:
    _ensure_writable(site)
    model_admin, _label = _model_admin(site, request, args)
    data = _input_data(_arg(args, "data", dict))
    dry_run = _arg(args, "dry_run", bool, required=False, default=False)
    out = services.create(model_admin, request, data, dry_run=dry_run, confirm_token=args.get("confirm_token"))
    return _write_result(out, dry_run)


def update_object(site, request, args) -> dict:
    _ensure_writable(site)
    model_admin, _label = _model_admin(site, request, args)
    pk = _id_arg(args)
    data = _input_data(_arg(args, "data", dict))
    dry_run = _arg(args, "dry_run", bool, required=False, default=False)
    token = args.get("confirm_token")
    out = services.update(model_admin, request, pk, data, partial=True, dry_run=dry_run, confirm_token=token)
    return _write_result(out, dry_run)


def _not_deleted_note() -> str:
    return gettext("Nothing was deleted. Call again with confirm=true to delete.")


def delete_object(site, request, args) -> dict:
    """A preview of the delete; with confirm=true, the delete. With ``require_dry_run`` the preview
    issues a confirm_token bound to the object and its cascades, and the delete needs it."""
    _ensure_writable(site)
    model_admin, _label = _model_admin(site, request, args)
    pk = _id_arg(args)
    if _arg(args, "confirm", bool, required=False, default=False):
        out = services.delete(model_admin, request, pk, confirm_token=args.get("confirm_token"))
        return {"deleted": True, "object": mcp_keys(out["deleted"])}
    preview = services.delete_preview(model_admin, request, pk)
    token = preview.pop("confirm_token", None)
    out = {"deleted": False, "confirm_required": True, "preview": mcp_keys(preview), "note": _not_deleted_note()}
    if token:
        out["confirm_token"] = token
        out["note"] = gettext("Nothing was deleted. To delete, call again with confirm=true and this confirm_token.")
    return out


def run_action(site, request, args) -> dict:
    """A preview of the action on the selection; with confirm=true, its run. With ``require_dry_run`` the
    preview issues a confirm_token bound to the selection, and the run needs it."""
    _ensure_writable(site)
    model_admin, _label = _model_admin(site, request, args)
    payload: dict = {}
    if _arg(args, "all", bool, required=False, default=False):
        payload["all"] = True
    else:
        ids = _aliased(args, "ids", "pks")
        payload["pks"] = _arg({"ids": ids}, "ids", list, required=False)  # pragma: no mutate, None is falsy too
    payload["confirm"] = _arg(args, "confirm", bool, required=False, default=False)
    request = _with_query(request, _filters_query(args))
    name, token = _arg(args, "action", str), args.get("confirm_token")
    out = mcp_keys(
        _changelist_call(
            model_admin, request, lambda: services.run_action(model_admin, request, name, payload, confirm_token=token)
        )
    )
    if payload["confirm"]:
        return out
    if "confirm_token" in out:
        out["note"] = gettext("Nothing ran. To run it, call again with confirm=true and this confirm_token.")
    elif "preview" in out:
        out["note"] = _not_deleted_note()
    else:
        out["note"] = gettext("Nothing ran. Call again with confirm=true to run it.")
    return out


def run_view(site, request, args) -> dict:
    model_admin, _label = _model_admin(site, request, args)
    name, pk = _arg(args, "view", str), _id_arg(args, required=False)
    params = _arg(args, "params", dict, required=False, default={})
    dry_run = _arg(args, "dry_run", bool, required=False, default=False)
    return execute_view(
        site, request, model_admin, name, pk=pk, params=params, dry_run=dry_run, confirm_token=args.get("confirm_token")
    )


# --------------------------------------------------------------------------------------------
# catalogue
# --------------------------------------------------------------------------------------------
READ = {"readOnlyHint": True, "openWorldHint": False}
_WRITE = {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False}
_IDEMPOTENT_WRITE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}
_RECORD = {"id": ID_ARG, "pk": PK_ALIAS_ARG}


def _tool(handler, title: str, description: str, input_schema: dict, annotations=READ, writes=False) -> ToolSpec:
    return ToolSpec(handler.__name__, title, description, input_schema, handler, ANY_OBJECT, writes, annotations)


def _model_args(properties: dict, required=()) -> dict:
    """A tool's arguments: ``model`` and ``parents``, then ``properties``."""
    return obj({"model": MODEL_ARG, "parents": PARENTS_ARG, **properties}, ["model", *required])


def _run_view_tool(read_only: bool) -> ToolSpec:
    """``run_view``; on a read-only site, where write views are hidden and refused, a read tool without the
    write arguments."""
    description = (
        "Run one of a model's custom views: reports, statements, computed pages or business "
        "operations. They are listed under 'views' by list_models (names) and describe_model (parameters as "
        "params_schema). Views with detail=true run on one record (give id)."
    )
    properties = {
        "view": {"type": "string", "description": "View name from list_models / describe_model."},
        "id": {**ID_ARG, "description": "The record, for views with detail=true."},
        "pk": PK_ALIAS_ARG,
        "params": {"type": "object", "description": "Parameters matching the view's params_schema."},
    }
    if read_only:
        return _tool(run_view, "Run a custom view", description, _model_args(properties, ["view"]))
    description += " Views with writes=true change data: use dry_run=true first to check them."
    properties["dry_run"] = {
        **DRY_RUN_ARG,
        "description": "For views with writes=true: check permissions and params; the view does not run.",
    }
    properties["confirm_token"] = CONFIRM_TOKEN_ARG
    return _tool(run_view, "Run a custom view", description, _model_args(properties, ["view"]), _WRITE)


TOOLS = [
    _tool(
        list_models,
        "List models",
        "List the data models you can access, with what you may do on each: 'can' (view, add, "
        "change, delete), 'actions' and 'views'. Start here, and check it after a permission error.",
        obj({}),
    ),
    _tool(
        describe_model,
        "Describe a model",
        "Columns, filters, search, actions and the JSON Schema of the data accepted by "
        "create_object/update_object. Call this before listing with filters or writing. Pass id to get the "
        "update schema for one record (some fields may be read-only per record).",
        _model_args(_RECORD),
    ),
    _tool(
        list_objects,
        "List objects",
        "List objects the way the admin changelist does: filters, search, ordering and paging. "
        "A search that finds nothing returns the fields it searched and the filters that take a related ID. "
        "Returns columnar data: 'columns' names each position in every 'rows' entry; the first is the record 'id', "
        "and a related record is {'id', 'label'}.",
        _model_args(
            {
                "filters": FILTERS_ARG,
                "search": {"type": "string", "description": "Free-text search (when describe_model says enabled)."},
                "ordering": {
                    "type": ["array", "string"],
                    "items": {"type": "string"},
                    "description": "Sortable column names, or 'id' for the record ID; prefix '-' for descending, "
                    "e.g. ['-date', 'slug'].",
                },
                "page": {"type": "integer", "minimum": 1, "default": 1},
                "per_page": {"type": "integer", "minimum": 1, "description": "Rows per page (default 25)."},
            }
        ),
    ),
    _tool(
        resolve_entities,
        "Resolve names to ids",
        "Turn names the user typed into object ids and models, across every model you can see. "
        "Each term returns 'objects' (records whose search fields match) and 'models' (models whose name "
        "matches, e.g. 'invoices'), each with status 'unique', 'ambiguous' or 'none' and ranked candidates. "
        "Use it before filtering, reporting or writing with a name.",
        obj(
            {
                "terms": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_TERMS,
                    "items": obj(
                        {
                            "text": {"type": "string", "description": "The user's words, unchanged."},
                            "kind": {
                                "enum": ["any", "objects", "models"],
                                "default": "any",
                                "description": "Search objects, models or both.",
                            },
                            "models": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Only these models (e.g. a parameter's x-related-model).",
                            },
                            "for_field": obj(
                                {
                                    "model": {"type": "string", "description": "The model being written."},
                                    "field": {
                                        "type": "string",
                                        "description": "A relation field of its input_schema, or "
                                        "'inlines.<prefix>.<field>' for an inline row field.",
                                    },
                                },
                                ["model", "field"],
                                description="Resolve a value for this create/update field: searches the "
                                "related model, with the field's own choice limits.",
                            ),
                        },
                        ["text"],
                    ),
                },
                "models": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Default 'models' for every term without its own 'models' or 'for_field'.",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT},
                "verbose": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also list the models searched when objects were found ('none' always lists them).",
                },
            },
            ["terms"],
        ),
    ),
    _tool(
        get_object,
        "Get one object",
        "All fields of one record ('id', 'label', then the fields), including its inline rows.",
        _model_args(_RECORD),
    ),
    _tool(
        get_history,
        "Get a record's history",
        "Who changed one record, when and how, newest first: the admin's history page.",
        _model_args(
            {
                "id": ID_ARG,
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": services.HISTORY_MAX_LIMIT,
                    "default": services.HISTORY_LIMIT,
                },
            },
            ["id"],
        ),
    ),
    _tool(
        create_object,
        "Create an object",
        "Create an object through the admin's own form and save pipeline (same validation and "
        "business rules as the admin). 'data' must match describe_model's input_schema.create. "
        "Use dry_run=true first to check it. The result carries the document's computed 'totals' when the "
        "admin declares them.",
        _model_args({"data": DATA_ARG, "dry_run": DRY_RUN_ARG, "confirm_token": CONFIRM_TOKEN_ARG}, ["data"]),
        {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        writes=True,
    ),
    _tool(
        update_object,
        "Update an object",
        "Change some fields of an object (fields not given are kept). Inline rows: a row with "
        "'id' updates that row, '_delete': true deletes it, a row without 'id' is added. 'data' must match "
        "describe_model's input_schema.update. Use dry_run=true first to check it. The result carries the "
        "document's computed 'totals' when the admin declares them.",
        _model_args(
            {**_RECORD, "data": DATA_ARG, "dry_run": DRY_RUN_ARG, "confirm_token": CONFIRM_TOKEN_ARG}, ["data"]
        ),
        _IDEMPOTENT_WRITE,
        writes=True,
    ),
    _tool(
        delete_object,
        "Delete an object",
        "Without confirm: returns what would be deleted (cascades, protected objects) and deletes "
        "nothing. With confirm=true: deletes the object.",
        _model_args(
            {
                **_RECORD,
                "confirm": {"type": "boolean", "default": False, "description": "Actually delete."},
                "confirm_token": {
                    **CONFIRM_TOKEN_ARG,
                    "description": "Only when the server requires a dry run first: the confirm_token returned "
                    "by the preview of this delete.",
                },
            }
        ),
        _IDEMPOTENT_WRITE,
        writes=True,
    ),
    _tool(
        run_action,
        "Run an admin action",
        "Run one of the model's admin actions (listed by describe_model) on the given ids, or on "
        "all objects matching 'filters' with all=true. Without confirm=true it runs nothing and returns a "
        "preview: what the action does, how many records and which (delete_selected: what would be deleted).",
        _model_args(
            {
                "action": {"type": "string", "description": "Action name from describe_model's actions."},
                "ids": {"type": "array", "items": ID_ARG, "description": "IDs of the records to run the action on."},
                "pks": {
                    "type": "array",
                    "items": ID_ARG,
                    "description": f"Deprecated alias of 'ids', removed in {PK_ALIASES_REMOVED_IN}.",
                },
                "all": {"type": "boolean", "default": False, "description": "Run on all objects matching filters."},
                "filters": FILTERS_ARG,
                "confirm": {"type": "boolean", "default": False, "description": "Actually run the action."},
                "confirm_token": {
                    **CONFIRM_TOKEN_ARG,
                    "description": "Only when the server requires a dry run first: the confirm_token returned "
                    "by the preview of this exact action and selection.",
                },
            },
            ["action"],
        ),
        _WRITE,
        writes=True,
    ),
    _run_view_tool(read_only=False),
]
READ_ONLY_RUN_VIEW = _run_view_tool(read_only=True)


def view_tool(site, model_admin, spec) -> ToolSpec:
    """A view published as its own tool (``@admin_api_mcp.view(mcp_tool="name")``). Its parameters
    are flattened next to ``pk`` (detail views) and ``dry_run`` (write views)."""
    opts = model_admin.model._meta
    label = opts.label_lower
    params = spec.params_schema()
    properties = {}
    required = list(params.get("required", ()))
    # a view param named 'id' keeps its name; the record ID then goes in 'pk'
    id_name = "id" if "id" not in params["properties"] else "pk"
    if spec.detail:
        properties[id_name] = {**ID_ARG, "description": gettext("ID of the %(model)s.") % {"model": opts.verbose_name}}
        if id_name == "id":
            properties["pk"] = PK_ALIAS_ARG
    properties.update(params["properties"])
    if spec.writes:
        properties["dry_run"] = DRY_RUN_ARG
        properties["confirm_token"] = CONFIRM_TOKEN_ARG
    description = str(spec.description or spec.title)
    description += " " + gettext("(Same as run_view '%(view)s' on %(models)s.)") % {
        "view": spec.name,
        "models": opts.verbose_name_plural,
    }
    reserved = custom_views.TOOL_RESERVED | ({"id"} if spec.detail and id_name == "id" else set())

    def handler(site, request, args):
        model_admin = services.get_model_admin_by_label(site.api_site, request, label)
        if not site.is_exposed(model_admin):
            raise NotFound()
        params = {k: v for k, v in args.items() if k not in reserved}
        pk = (_aliased(args, "id", "pk") if id_name == "id" else args.get("pk")) if spec.detail else None
        if spec.detail and pk is None:
            raise InvalidArguments(f"'{id_name}' is required.")
        dry_run = bool(args.get("dry_run")) if spec.writes else False
        token = args.get("confirm_token")
        return execute_view(
            site, request, model_admin, spec.name, pk=pk, params=params, dry_run=dry_run, confirm_token=token
        )

    annotations = _WRITE if spec.writes else READ
    return ToolSpec(
        spec.mcp_tool, spec.title, description, obj(properties, required), handler, ANY_OBJECT, spec.writes, annotations
    )
