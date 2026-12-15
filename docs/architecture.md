# How the MCP server is built on top of the API

The MCP server does not call the REST endpoints over HTTP. The REST views and the MCP tools are two thin
adapters over the same Python functions in `admin_api_mcp.services`, which call the `ModelAdmin` you
registered. A tool call and the matching REST request run the same permission checks, the same admin
queryset, the same form validation, the same dry run and confirm token gate, and the same save. The design record is
[DESIGN.md §2](DESIGN.md#2-architecture) and [§14.1](DESIGN.md#141-layers).

## Layers

```text
ModelAdmin (registered once on your AdminSite)
  │  AdminApiSite wraps the site; admins without ApiAdminMixin get a cached
  │  runtime subclass (ApiAdminMixin, YourAdmin) that routes getters to api_ twins
  ▼
admin_api_mcp.services        (request, …) -> dict; no HTTP, no MCP; dry run and confirm token gate
  │  also: changelist, detail, writes, actions, deletion, custom_views, jsonschema, confirm
  ├──────────────────────────────────┐
  ▼                                  ▼
REST views                         MCP handlers
admin_api_mcp/views/*.py           admin_api_mcp/mcp/handlers.py
?dry_run=1, Confirm-Token header   argument checks, id/label keys, notes, hints
JsonResponse per endpoint
  ▲                                  ▲
AdminApiSite.api_view (audit log)  AdminMcpSite.call_tool (tool lookup, site permission, audit log)
auth: API token or session           ▲
  ▲                                admin_api_mcp/mcp/server.py: the official MCP SDK Server
/api/v1/…                            ▲                         ▲
                                   mcp/views.py + bridge.py    mcp/stdio.py
                                   /mcp/ Streamable HTTP       manage.py mcp_serve
```

| Layer | Module | What it does |
|---|---|---|
| Admin | your `admin.py` | Fields, fieldsets, inlines, filters, search, actions, `has_*_permission()`, `get_queryset()`, `save_model()` |
| API admin | `admin_api_mcp.mixins.ApiAdminMixin`, `admin_api_mcp.resolver` | The `api_` twins (`get_api_X(request)`, `api_X`, `get_X(request)`, `X`), token scopes inside `has_*_permission()`, the channel note of the LogEntry of adds, changes and deletes (`admin_api_mcp.audit`) |
| Services | `admin_api_mcp.services` and the modules it calls | One function per operation, shared by REST and MCP, with the dry run and the `require_dry_run` gate (`admin_api_mcp.confirm`, policy on `AdminApiSite`) |
| REST | `admin_api_mcp.views`, `admin_api_mcp.sites.AdminApiSite` | Parses the HTTP request (`?dry_run=1`, the `Confirm-Token` header), calls a service, returns `JsonResponse` |
| MCP tools | `admin_api_mcp.mcp.handlers`, `tools`, `sites`, `resolve` | Checks the tool arguments, calls a service, reshapes keys and adds the MCP-only steps |
| MCP transport | `admin_api_mcp.mcp.server`, `bridge`, `views`, `stdio` | The only modules that import the `mcp` SDK |

`server.py` registers `AdminMcpSite.get_tools()` and `call_tool()` with the SDK's `Server`. The SDK
runs async; each tool call goes back to Django's thread with `sync_to_async(thread_sensitive=True)`, on
the request's database connection. The HTTP endpoint builds one stateless SDK server per request.
`mcp_serve` builds one Django request per message.

## What each tool calls

| MCP tool | Calls | REST equivalent |
|---|---|---|
| `list_models` | `services.registry` | `GET /api/v1/` |
| `describe_model` | `services.schema` (the input schema built once, for the record when `id` is given); with `id`, `services.get_object` and `check_view_permission` first | `GET <app>/<model>/schema/` |
| `list_objects` | `services.changelist`, always `_shape=columnar` | `GET <app>/<model>/` |
| `get_object` | `services.detail` | `GET <app>/<model>/<pk>/` |
| `get_history` | `services.history` | `GET <app>/<model>/<pk>/history/` |
| `resolve_entities` | `mcp.resolve`: each admin's `get_search_results` over its `get_queryset`, through `AdminMcpSite.get_entity_backend()` | none |
| `create_object` | `services.create` | `POST <app>/<model>/` |
| `update_object` | `services.update(partial=True)` | `PATCH <app>/<model>/<pk>/` |
| `delete_object` | `services.delete_preview`; with `confirm=true`, `services.delete` | `GET <pk>/delete-preview/`, `DELETE <pk>/` |
| `run_action` | `services.run_action` | `POST <app>/<model>/actions/<name>/` |
| `run_view`, view tools | `custom_views.get_view` (for `is_view_exposed`), then `services.run_view` | `GET`/`POST <app>/<model>/[<pk>/]views/<name>/` |

Every tool first resolves its `model` argument with `services.get_model_admin_by_label`, the function
behind the REST URL's `<app>/<model>/`. The tool arguments `dry_run` and `confirm_token` reach the same service
arguments as REST's `?dry_run=1` and `Confirm-Token` header. `tests/test_one_flow.py` checks that each tool
and its REST endpoint call the same service once for create, update, delete, delete preview, action preview,
custom views, schema, detail and history.

## What MCP adds on top of the services

- Keys: `id` and `label` where REST says `pk` and `str` (`handlers.mcp_keys`).
- A `note` on delete and action previews, saying what to call next
  ([how confirmation works](confirmation.md)).
- `read_only` and `excluded_tools` on the site, and `mcp_enabled = False` on an admin.
- `resolve_entities`, `list_max_rows` and the hints after an empty search.
- The server instructions, `McpUserInstructions` and `get_language()` ([MCP guide](mcp.md)).
- `channel` `MCP` in the audit record and `Via MCP` in the LogEntry note ([audit](rest-api.md#audit)).

## Where permissions run

In order, for an MCP tool call:

1. **Transport.** HTTP (`mcp/views.py`): `ADMIN_API_MCP_ENABLED`, POST only, the `Origin` check, the
   site's authenticators (a bearer API token; sessions are refused), then `api_site.has_permission`
   (the admin site's own: an active staff user). stdio (`mcp/stdio.py`): the token is looked up again
   for every message: a revoked or expired token stops at once.
2. **Tool list.** `AdminMcpSite.get_tools(request)` leaves out write tools on a `read_only` site, the
   `excluded_tools`, and view tools the user may not run.
3. **Tool call.** `AdminMcpSite.call_tool` checks `api_site.has_permission` again; a write handler
   refuses on a `read_only` site.
4. **Model.** `services.get_model_admin`: the admin must be exposed (`api_enabled`, and for MCP
   `mcp_enabled`, on the admin and on every parent of a nested one), the user must have view or change
   permission, and the token's scopes must allow `view`. Every parent record of a nested admin must be
   viewable.
5. **Operation.** `services.check_add_permission`, `check_change_permission`, `check_delete_permission`
   and `check_view_permission` call the admin's `has_*_permission(request, obj)` and check the token scope
   again. Records load through `ModelAdmin.get_object`, which uses the admin's `get_queryset(request)`: a
   record the user cannot see answers 404. Actions come from `get_actions(request)`, filtered by
   `scopes.required_ops`: an action that declares no permissions needs `change`, one that only reads declares
   `permissions=["view"]`. Custom views check their declared `permissions` and the same scope rule.
6. **Confirmation.** With `require_dry_run` on the `AdminApiSite`, the services check the `confirm_token`
   after the steps above: 404 and 403 come before 409.

REST runs the same steps 4, 5 and 6. Its transport is `AdminApiSite.api_view`: the API token or the session
(with CSRF), then `has_permission`. Token scopes only narrow the user's permissions
([security model](../README.md#security-model)).

## Where validation runs

- **Arguments.** Each tool checks its own arguments (`handlers._arg`) and answers `invalid_arguments`.
  The `inputSchema` it publishes is advice to the client; the handler checks again.
- **Writes.** `writes.save_from_payload` turns the JSON into change-form POST data
  (`build_post_data`), then runs the admin's `process_changeform(request, obj, change)` when it has one,
  or a default that mirrors `ModelAdmin._changeform_view`: `get_form`, the inline formsets, `is_valid()`,
  `save_model`, `save_related` and the LogEntry. A dry run runs the admin's `validate_changeform` (or the default
  validation) in a transaction that is rolled back, and never calls `process_changeform`. Errors come back
  as `validation_failed` with `fields`, `non_field_errors` and `inlines`.
- **Write schemas.** The JSON Schema in `describe_model` and `/schema/` is generated from the same
  `get_form()` and inline formsets (`admin_api_mcp.jsonschema.input_schemas`).
- **Output.** `detail.serialize_object` redacts [sensitive fields](rest-api.md#sensitive-fields) for
  both REST and MCP.

An MCP error is an `isError` tool result with the REST error envelope (`error`, `detail`, `fields`,
`non_field_errors`, `inlines`) plus `status`.
