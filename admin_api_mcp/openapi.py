"""OpenAPI 3.1 document of the REST API, built per request from :mod:`admin_api_mcp.services`.

It lists the top-level models and operations ``request.user`` and its token scopes allow. Request bodies
are the ``input_schema`` and ``params_schema`` that ``schema/`` returns, built by the same calls.
"""

from __future__ import annotations

import copy

from django.conf import settings
from django.contrib.admin.views.main import ALL_VAR, ORDER_VAR, PAGE_VAR, SEARCH_VAR
from django.http import QueryDict

from . import services
from .changelist import PER_PAGE_PARAM, SHAPE_PARAM, SHAPES
from .models import TOKEN_PREFIX
from .views.changelist import CONFIRM_TOKEN_HEADER, DRY_RUN_VALUES

OPENAPI_VERSION = "3.1.0"
JSON = "application/json"

COMPONENTS = {
    "schemas": {
        "Error": {
            "type": "object",
            "description": "The error envelope of every REST error (MCP returns the same).",
            "properties": {
                "error": {"type": "string", "description": "Error code, e.g. validation_failed, dry_run_required."},
                "detail": {"type": "string"},
                "fields": {"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}},
                "non_field_errors": {"type": "array", "items": {"type": "string"}},
                "inlines": {"type": "object"},
                "help": {"type": "string"},
            },
            "required": ["error"],
        },
        "Object": {
            "type": "object",
            "description": "One object: pk, str, the detail fields and its inlines.",
            "properties": {"pk": {}, "str": {"type": "string"}, "inlines": {"type": "object"}},
            "required": ["pk", "str"],
        },
        "DryRun": {
            "type": "object",
            "description": "A dry run: valid or not, with the errors of a failed write. Nothing is saved.",
            "properties": {
                "dry_run": {"const": True},
                "valid": {"type": "boolean"},
                "note": {"type": "string"},
                "errors": {"type": "object"},
                "confirm_token": {"type": "string", "description": "On a site with require_dry_run."},
            },
            "required": ["dry_run", "valid"],
        },
        "ActionRequest": {
            "type": "object",
            "properties": {
                "pks": {"type": "array", "items": {}},
                "all": {"type": "boolean", "description": "All objects; list filters in the query narrow them."},
                "confirm": {"type": "boolean", "description": "true runs the action; without it, a preview."},
            },
        },
        "DeletePreview": {
            "type": "object",
            "description": "What the delete would remove, as the admin's confirmation page lists it.",
            "properties": {
                "object": {"type": "string"},
                "to_delete": {"type": "array"},
                "model_count": {"type": "object"},
                "perms_needed": {"type": "array", "items": {"type": "string"}},
                "protected": {"type": "array"},
                "confirm_token": {"type": "string", "description": "On a site with require_dry_run."},
            },
        },
    },
    "parameters": {
        "pk": {"name": "pk", "in": "path", "required": True, "schema": {"type": "string"}},
        "dry_run": {
            "name": "dry_run",
            "in": "query",
            "description": "1 or true: validate and save nothing.",
            "schema": {"type": "string", "enum": list(DRY_RUN_VALUES)},
        },
        "confirm_token": {
            "name": CONFIRM_TOKEN_HEADER,
            "in": "header",
            "description": "The confirm_token of a dry run or preview, on a site with require_dry_run.",
            "schema": {"type": "string"},
        },
    },
}


def _ref(kind: str, name: str) -> dict:
    """A ``$ref`` to ``#/components/<kind>/<name>``."""
    return {"$ref": f"#/components/{kind}/{name}"}


def _json(schema: dict, description: str = "OK") -> dict:
    """A response or request body carrying ``schema`` as JSON."""
    return {"description": description, "content": {JSON: {"schema": schema}}}


def _operation(summary: str, tag: str, responses: dict, *, parameters=(), body=None) -> dict:
    """An operation object; every operation answers errors with the error envelope."""
    out = {
        "summary": summary,
        "tags": [tag],
        "responses": {**responses, "default": _json(_ref("schemas", "Error"), "Error")},
    }
    if parameters:
        out["parameters"] = list(parameters)
    if body is not None:
        out["requestBody"] = {"required": True, "content": {JSON: {"schema": body}}}
    return out


def _query_params(schema: dict) -> list[dict]:
    """The properties of an object ``schema`` as query parameters."""
    required = set(schema.get("required", ()))
    return [
        {"name": name, "in": "query", "required": name in required, "schema": prop}
        for name, prop in schema.get("properties", {}).items()
    ]


def _list_params(schema: dict) -> list[dict]:
    """The changelist's query parameters: the admin's filters, search, ordering and paging."""
    pagination = schema["pagination"]
    filters = {name: f["title"] for f in schema["filters"] for name in f["parameters"]}  # names are unique
    params = [
        {"name": name, "in": "query", "schema": {"type": "string"}, "description": f"Filter: {title}."}
        for name, title in filters.items()
    ]
    if schema["search"]["enabled"]:
        params.append({"name": SEARCH_VAR, "in": "query", "schema": {"type": "string"}, "description": "Search."})
    params += [
        {"name": ORDER_VAR, "in": "query", "schema": {"type": "string"}, "description": schema["ordering"]["format"]},
        {"name": PAGE_VAR, "in": "query", "schema": {"type": "integer", "minimum": 1}},
        {
            "name": PER_PAGE_PARAM,
            "in": "query",
            "schema": {"type": "integer", "minimum": 1, "maximum": pagination["max_per_page"]},
        },
        {"name": SHAPE_PARAM, "in": "query", "schema": {"type": "string", "enum": list(SHAPES), "default": "objects"}},
        {"name": ALL_VAR, "in": "query", "schema": {"type": "string"}, "description": "Show all rows."},
    ]
    return params


def _list_response(schema: dict) -> dict:
    """The changelist page: ``results`` (or ``columns`` and ``rows`` with ``_shape=columnar``)."""
    row = {"type": "object", "properties": {"pk": {}, **{c["name"]: {"title": c["label"]} for c in schema["columns"]}}}
    integer = {"type": "integer"}
    return {
        "type": "object",
        "properties": {
            "count": integer,
            "page": integer,
            "pages": integer,
            "per_page": integer,
            "next": {"type": ["string", "null"]},
            "previous": {"type": ["string", "null"]},
            "results": {"type": "array", "items": row},
            "columns": {"type": "array", "items": {"type": "string"}},
            "rows": {"type": "array", "items": {"type": "array"}},
        },
    }


def _model_paths(schema: dict, tag: str, components: dict) -> dict:
    """``{tail: path item}`` of one model, from its ``schema/`` payload."""
    label = f"{schema['model']['app_label']}.{schema['model']['model']}"
    name, inputs = schema["model"]["name"], schema["input_schema"]
    write = [_ref("parameters", "dry_run"), _ref("parameters", "confirm_token")]
    pk = _ref("parameters", "pk")
    obj, dry_run = _ref("schemas", "Object"), _ref("schemas", "DryRun")
    limit = {"type": "integer", "minimum": 1, "maximum": services.HISTORY_MAX_LIMIT, "default": services.HISTORY_LIMIT}
    paths = {
        "": {
            "get": _operation(
                f"List {schema['model']['name_plural']}",
                tag,
                {"200": _json(_list_response(schema))},
                parameters=_list_params(schema),
            )
        },
        "schema/": {"get": _operation(f"Describe {name}", tag, {"200": _json({"type": "object"})})},
        "{pk}/": {"parameters": [pk], "get": _operation(f"Get {name}", tag, {"200": _json(obj)})},
        "{pk}/history/": {
            "parameters": [pk],
            "get": _operation(
                f"History of {name}",
                tag,
                {"200": _json({"type": "object"})},
                parameters=[{"name": "limit", "in": "query", "schema": limit}],
            ),
        },
    }
    if inputs["create"] is not None:
        components[f"{label}.create"] = inputs["create"]
        body = _ref("schemas", f"{label}.create")
        responses = {"201": _json(obj, "Created"), "200": _json(dry_run)}
        paths[""]["post"] = _operation(f"Create {name}", tag, responses, parameters=write, body=body)
    if inputs["update"] is not None:
        components[f"{label}.update"] = inputs["update"]
        body = _ref("schemas", f"{label}.update")
        saved = {"200": _json({"oneOf": [obj, dry_run]})}
        paths["{pk}/"]["patch"] = _operation(f"Update {name} (partial)", tag, saved, parameters=write, body=body)
        paths["{pk}/"]["put"] = _operation(f"Update {name}", tag, saved, parameters=write, body=body)
    if schema["perms"]["delete"]:
        preview = _ref("schemas", "DeletePreview")
        deleted = _json({"oneOf": [{"type": "object", "properties": {"deleted": {}}}, preview]})
        paths["{pk}/"]["delete"] = _operation(f"Delete {name}", tag, {"200": deleted}, parameters=write)
        paths["{pk}/delete-preview/"] = {
            "parameters": [pk],
            "get": _operation(f"Preview deleting {name}", tag, {"200": _json(preview)}),
        }
    for action in schema["actions"]:
        paths[f"actions/{action['name']}/"] = {
            "post": _operation(
                action["description"],
                tag,
                {"200": _json({"type": "object"})},
                parameters=[_ref("parameters", "confirm_token")],
                body=_ref("schemas", "ActionRequest"),
            )
        }
    for view in schema["views"]:
        tail = f"{{pk}}/views/{view['name']}/" if view["detail"] else f"views/{view['name']}/"
        result = _json(view.get("output_schema") or {"type": "object"})
        summary = view["title"] or view["description"] or view["name"]
        item = {"parameters": [pk]} if view["detail"] else {}
        if "GET" in view["methods"]:
            item["get"] = _operation(summary, tag, {"200": result}, parameters=_query_params(view["params_schema"]))
        params = write if view["writes"] else []
        item["post"] = _operation(summary, tag, {"200": result}, parameters=params, body=view["params_schema"])
        paths[tail] = item
    return paths


def _fresh_request(request):
    """A shallow copy of ``request`` with an empty query: ``services.schema`` rewrites ``GET``."""
    out = copy.copy(request)
    out.GET = QueryDict()
    return out


def document(api_site, request) -> dict:
    """The OpenAPI document of ``api_site`` for ``request.user``: the models ``registry`` lists, the
    operations their permissions allow. Nested admins are left out: their schema needs a parent object."""
    base = services._api_base(api_site)
    paths = {base: {"get": _operation("Models and permissions", "API", {"200": _json({"type": "object"})})}}
    schemas = {**COMPONENTS["schemas"]}
    for app in services.registry(api_site, request)["apps"]:
        for entry in app["models"]:
            # nested admins have no url; every REST call needs view (registry also lists add-only models)
            if entry["url"] is None or not (entry["perms"]["view"] or entry["perms"]["change"]):
                continue
            model_request = _fresh_request(request)
            model_admin = services.get_model_admin(api_site, model_request, app["app_label"], entry["model"])
            schema = services.schema(api_site, model_admin, model_request)
            tag = f"{app['name']}: {entry['name_plural']}"
            for tail, item in _model_paths(schema, tag, schemas).items():
                paths[entry["url"] + tail] = item
    return {
        "openapi": OPENAPI_VERSION,
        "info": {"title": str(api_site.admin_site.site_header), "version": api_site.version},
        "paths": paths,
        "components": {
            **COMPONENTS,
            "schemas": schemas,
            "securitySchemes": {
                "bearer": {"type": "http", "scheme": "bearer", "bearerFormat": f"{TOKEN_PREFIX}<prefix>_<secret>"},
                "session": {"type": "apiKey", "in": "cookie", "name": settings.SESSION_COOKIE_NAME},
            },
        },
        "security": [{"bearer": []}, {"session": []}],
    }
