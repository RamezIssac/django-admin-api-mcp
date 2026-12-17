# REST API reference

`AdminApiSite` serves every `ModelAdmin` of the wrapped admin site under `/api/v1/`. Setup is in the
[README quick start](../README.md#quick-start).

## Endpoints

| Endpoint | |
|---|---|
| `GET /api/v1/` | apps/models the user may use, with permissions |
| `GET /api/v1/openapi.json` | the OpenAPI 3.1 document of what the user may use ([OpenAPI](#openapi-and-swagger-ui)) |
| `GET /api/v1/docs/` | Swagger UI over that document, behind the admin login |
| `GET /api/v1/<app>/<model>/` | changelist: admin filters (`?status__exact=`), search `?q=`, ordering `?o=` (`order_index` values, or `pk` for the primary key), page `?p=`, `_per_page`, `_shape=columnar`; free-form lookups only on fields the API shows (`api_lookup_fields` to widen or narrow) |
| `GET /api/v1/<app>/<model>/schema/` | columns, filters with their params, search, ordering, pagination, actions, `input_schema` (JSON Schema for create/update) |
| `POST /api/v1/<app>/<model>/` | create, through the admin form + inline formsets; `?dry_run=1` validates and saves nothing ([dry run](#dry-run-and-confirm-token)) |
| `GET /api/v1/<app>/<model>/<pk>/` | detail: fieldsets (or `api_detail_fields`) + inlines; [sensitive fields](#sensitive-fields) redacted here and in lists |
| `PATCH`/`PUT /api/v1/<app>/<model>/<pk>/` | update; `{"inlines": {"items": [{"pk": 1, "quantity": 2}, {"pk": 2, "_delete": true}, {...new}]}}`; `?dry_run=1` validates only |
| `DELETE /api/v1/<app>/<model>/<pk>/` | `delete_model` + LogEntry; 409 when protected; `?dry_run=1` answers the delete preview |
| `GET /api/v1/<app>/<model>/<pk>/delete-preview/` | the admin's delete confirmation data as JSON |
| `GET /api/v1/<app>/<model>/<pk>/history/` | the admin history (LogEntry), newest first; `?limit=` (default 20, max 100) |
| `POST /api/v1/<app>/<model>/actions/<name>/` | preview an admin action on `{"pks": [...]}` or `{"all": true}` (+ filters); `"confirm": true` runs it ([actions](#actions)); `api_<name>` twin for actions that return files/pages |
| `GET`/`POST /api/v1/<app>/<model>/views/<name>/` | run a custom view ([custom views](custom-views.md)); `POST …?dry_run=1` checks a write view without running it |
| `GET`/`POST /api/v1/<app>/<model>/<pk>/views/<name>/` | run a custom view on one object |

Nested admins (django-subadmin) have the same endpoints under their parent's address:
[nested admins](nested-admins.md).

## OpenAPI and Swagger UI

`GET /api/v1/openapi.json` answers an OpenAPI 3.1 document built for the requesting user. It lists the models
`GET /api/v1/` lists and, per model, the operations the user's permissions and token scopes allow: a
view-only user gets the `GET` endpoints, a user who may add gets `POST`. Request bodies are the `input_schema`
and the custom views' `params_schema` that `schema/` returns, built by the same calls; the error envelope,
`?dry_run` and the `Confirm-Token` header are shared components. Bearer tokens and the session cookie are the
security schemes. Nested admins are not in the document: their schema needs a parent object.

`/api/v1/docs/` renders the document with Swagger UI. The page needs the admin login (it redirects to it) and
sends the CSRF token with "Try it out" requests. Its assets load from jsDelivr:

```python
class MyApiSite(AdminApiSite):
    swagger_ui_url = "/static/swagger-ui"   # a copy of swagger-ui-dist 5.x: swagger-ui.css, swagger-ui-bundle.js
    # swagger_ui_url = None                 # no /docs/ route; openapi.json stays
```

## Exposed models

Every admin registered on the wrapped site is exposed, on REST and MCP alike. `ADMIN_API_MODELS` narrows the set:

```python
# settings.py: hide auth and sessions, but keep users
ADMIN_API_MODELS = {"exclude": ["auth", "sessions"], "include": ["auth.user"]}
```

- Entries are app labels (`auth`) or lowercase model labels (`auth.user`).
- `exclude` removes entries; `include` adds entries back and wins over `exclude`.
- `AdminApiSite(admin_site, models={...})` takes the same dict and replaces the setting for that site.
- An admin with `api_enabled = False` stays hidden whatever the lists say; `mcp_enabled = False` still hides it from MCP.
- A hidden model answers 404 on REST and `not_found` on MCP, is left out of `openapi.json`, and its nested admins
  are hidden with it.
- System checks `admin_api_mcp.E003` (malformed value) and `admin_api_mcp.E004` (unknown label) cover the setting
  and every site's `models`.
- MCP narrows the set further: `AdminMcpSite(models=...)` takes the same dict and leaves Django's own apps out by
  default ([MCP models](mcp.md#mcp-models)).

## Writes

Writes run the admin's own pipeline. The JSON is translated into the change form's POST data and
passed to `process_changeform(request, obj, change)` when the admin defines it (the hook
django-erp-framework uses for its `whole_changeform_validation`, `pre_save` and `post_save`), or to a
default that mirrors `ModelAdmin._changeform_view`. LogEntry, reversion (`VersionAdmin`) and
`message_user` work as in the HTML admin. Design: [DESIGN.md §6](DESIGN.md#6-write-side).

## Dry run and confirm token

`?dry_run=1` (or `true`) on `POST`, `PATCH` and `PUT`, and on a `POST` to a custom view, runs the admin's
validation and saves nothing. It answers 200 with the body MCP's dry run returns: `{"dry_run": true, "valid":
true, "note": …}`, or `"valid": false` with `"errors"` holding the error fields of a failed write (`fields`,
`non_field_errors`, `inlines`). `?dry_run=0`, `false` or no
parameter writes; any other value answers 400 `invalid_arguments`. `DELETE <pk>/?dry_run=1` answers the
delete preview.

With `AdminApiSite(admin_site, require_dry_run=True)` a valid dry run, a delete preview and an action
preview carry a `confirm_token`. The real request sends it back in the `Confirm-Token` header:

```text
PATCH /api/v1/store/order/7/?dry_run=1     {"status": "paid"}
  -> 200 {"dry_run": true, "valid": true, "confirm_token": "aBc…:1t2…", "note": "…"}
PATCH /api/v1/store/order/7/               {"status": "paid"}
      Confirm-Token: aBc…:1t2…
  -> 200 {"pk": 7, "str": "Order 7", "status": "paid", …}
```

A write without the header answers 409 `dry_run_required`; a token that is expired, used or for another
write answers 409 `invalid_confirm_token`. MCP checks the same tokens: [how confirmation works](confirmation.md).

## Actions

`POST .../actions/<name>/` without `"confirm": true` runs nothing and returns a preview:

```json
{"action": "mark_posted", "description": "Mark as posted", "count": 2,
 "objects": [{"pk": 1, "str": "S-1"}, {"pk": 2, "str": "S-2"}], "confirm_required": true}
```

`objects` names the first 20 records; `more` counts the rest. `delete_selected` without an API twin adds the
admin's delete confirmation data as `preview` (`to_delete`, `model_count`, `perms_needed`, `protected`,
`can_delete`). The same body with `"confirm": true` runs the action and returns
`{"action", "count", "messages", "result"}`. With `require_dry_run` the preview carries a `confirm_token`
and the run sends it in the `Confirm-Token` header ([dry run and confirm token](#dry-run-and-confirm-token)).

An action runs when the user holds one of the permissions it declares (`@admin.action(permissions=[...])`),
as in the admin, and the token has a scope for each built-in one. An action that declares none needs `change`.
Note: declare `permissions=["view"]` on an action that only reads, not an empty list, because an action
without declared permissions is refused to view-only users and `:view` tokens.

## Sensitive fields

Detail, list (both shapes), inline rows, `totals` and write results return `"[redacted]"`
(`admin_api_mcp.sensitive.REDACTED`) as the value of a sensitive field and keep the key. MCP returns the same.
Inside a JSON value (a `JSONField`, a display method that returns a dict), every key at every nesting level
follows the same rule.
A field is sensitive when a whole `_`-separated part of its name, or a run of parts, is in the list,
case-insensitively (`token` covers `access_token` and `client__token`, not `tokens`). The default list is
`password`, `passwd`, `secret`, `token`, `api_key`, `apikey`, `private_key`, `access_key`, `credential`,
`credentials`.

```python
# settings.py: replaces the default list
ADMIN_API_SENSITIVE_FIELDS = ["password", "secret", "token", "api_key", "iban"]

# admin.py, on a ModelAdmin or an inline: exact output keys
class ClientAdmin(admin.ModelAdmin):
    api_sensitive_fields = ["tax_number"]   # redacted too
    api_sensitive_exclude = ["token_count"]  # shown
```

`get_api_sensitive_fields(request)` and `get_api_sensitive_exclude(request)` win over the attributes. The
user model's `password` is redacted by the default list; excluded, it shows the admin's masked summary
(`{"algorithm", "iterations", "salt", "hash"}` cut short, `null` when unusable).

- A free-form filter through a sensitive field (`?api_key__startswith=a`, `?client__token=…`) answers
  `400 bad_lookup`.
- A sensitive column is `"sortable": false` in `schema/`, and `?o=` on it (or on a column whose
  `admin_order_field` is sensitive) answers `400 bad_lookup`.
- A write that sends `"[redacted]"` as the value of a sensitive field answers `400 validation_failed` on that
  field.
- A write that sends `"[redacted]"` under a sensitive key inside a JSON value answers the same error.
- History (`history/`, MCP `get_history`) carries field names, not values.
- The search index (`admin_api_mcp.contrib.search`) leaves sensitive fields out. It has no request: it reads
  `api_sensitive_fields` and `api_sensitive_exclude`, not the getters. After an upgrade or a change to the
  list, `manage.py search_index ensure` rebuilds the affected models.
- MCP `resolve_entities` without the index searches the admin's search fields minus the sensitive ones. REST
  `?q=` and MCP `list_objects(search=)` run the admin's own search over all of them.

Note: keep sensitive fields out of `search_fields` and `list_filter` and not only out of the output, because a
search or a filter choice answers questions about the value.

### What redaction does not cover

Redaction works on field names. Text the project's own code writes is returned as written, and keeping secrets
out of it is the project's responsibility:

- `str(obj)` labels: the `"str"` of related objects, search results, delete previews and history entries.
- The results of custom views and admin actions.
- `messages` added by the admin (`messages.info(request, ...)` and the like).
- Delete previews, built from `str(obj)` of the object and the related rows the delete removes.

## File uploads

File and image fields, on the main form and in inline rows, take
`{"filename": "a.pdf", "content_base64": "..."}`; `null` clears an optional file and a write that
leaves the field out keeps it. Reads return `{"name", "url"}`. `AdminApiSite.max_upload_size`
caps each file (default 5 MiB).

Note: raise `DATA_UPLOAD_MAX_MEMORY_SIZE` to about 1.4 times the cap and not leave Django's 2.5 MB
default, because base64 adds a third and a larger body answers `413 payload_too_large`.

## Cost ceilings and throttling

`AdminApiSite.max_page_size` (default 500) bounds what one call lists or names, on REST and MCP:

- `_per_page` (MCP `per_page`).
- The `pks` of an action (MCP `ids`): more answers 400 `invalid_json`. `{"all": true}` takes the whole
  changelist, as the admin's "select all" does.
- The rows of each inline in a detail. `inlines_more` counts the rows left out, per inline prefix:
  `{"inlines": {"items": [...]}, "inlines_more": {"items": 12}}`. An update keeps the rows it does not mention.

Many-to-many fields list every member. `resolve_entities` has its own budget
([resolving names](mcp.md#resolving-names)).

`AdminApiSite.throttle(request, operation)` runs once per authenticated REST request and MCP tool call, before
the view or tool, and refuses nothing by default. Raise `admin_api_mcp.errors.Throttled` to answer 429
`throttled`; `retry_after` (seconds) sets the `Retry-After` header and the envelope's `retry_after`.
`operation` is the REST URL name (`changelist`, `object`, `action`, ...) or the MCP tool name, and
`request.is_mcp` tells the two apart.

```python
from django.core.cache import cache

from admin_api_mcp import AdminApiSite
from admin_api_mcp.errors import Throttled


class ApiSite(AdminApiSite):
    def throttle(self, request, operation):
        key = f"api-calls:{request.user.pk}"
        cache.add(key, 0, timeout=60)
        if cache.incr(key) > 120:  # calls per user per minute
            raise Throttled(retry_after=60)
```

Note: count calls in a shared cache (Redis, Memcached, the database) and not in `LocMemCache`, because each
worker process keeps its own `LocMemCache` counts.

## Audit

Every REST request and MCP tool call logs one INFO record to the `admin_api_mcp.audit` logger, with the record as
`extra={"audit": {...}}`:

| Key | REST | MCP |
|---|---|---|
| `channel` | `API` | `MCP` |
| `operation` | method and URL name, `PATCH object` | tool name, `update_object` |
| `user`, `token`, `ip` | user pk, token prefix, `REMOTE_ADDR` | the same |
| `model`, `pk`, `view`, `action` | from the URL; `model` is `app.model`, `app.parent/child` when nested | the arguments |
| `pks`, `all` | an action's body | `ids`, `all` |
| `dry_run` | `?dry_run=1` | `dry_run` |
| `confirm` | a `Confirm-Token` header was sent | `confirm=true` |
| `outcome` | `ok` or the error code | the same |

Request bodies, `data`, `params` and confirm tokens are left out; caller strings are logged with `repr`.
Refused REST requests are recorded too: a 401 has `user` `None`. The `/mcp/` endpoint's own refusals (401,
`Origin`, 405) come before any tool call and log no record.

API writes and deletes record the admin's LogEntry with a note naming the channel and the token prefix:
`Changed Status. Via API, token 1a2b3c4d.`, `Via MCP, token 1a2b3c4d.` for a delete, and `Via API.` for a
session login. A write view run on one record logs `Ran <view title>.` with the same note, without its parameter
values; write views on no single record log no LogEntry. The HTML admin keeps Django's structured message.

The logger was `admin_api_mcp.mcp.audit` (MCP only, record attribute `mcp_audit` with `tool`) until 0.2.0. While
a project configures that name or `admin_api_mcp.mcp` (a handler or a level), MCP records go to the old logger,
with `mcp_audit` beside `audit`, and it logs one warning. Both names stop working in 0.5.0
([deprecations](../CONTRIBUTING.md#deprecations)).

## Authentication

- **Session**: same login as the admin. CSRF is enforced on unsafe methods.
- **Personal access tokens**: `Authorization: Bearer aapi_<prefix>_<secret>`. Create them in the
  admin ("API tokens", registered on the wrapped site) or with
  `manage.py create_api_token <username> --name ci`. Only a hash is stored. A token has the
  permissions of its user, optionally **narrowed by scopes**:
  `--scope store.sales:view --scope 'cash.*:*'` (`<app>.<model>:<view|add|change|delete>`, `*`
  allowed). Scopes never grant more than the user has.
- **OAuth 2.1**: add an authenticator in front of the token one, with django-oauth-toolkit as the
  authorization server, for claude.ai connectors and other MCP clients that sign in with OAuth.
  Setup, discovery documents and scopes: [Put OAuth in front of the MCP endpoint](oauth.md).

Authentication runs before the method check: an anonymous call with a method the route does not take answers
401 `not_authenticated`. An unhandled exception answers `500 {"error": "server_error"}` and is logged to
`admin_api_mcp.api`; Django's `Http404`, `PermissionDenied`, `MultiPartParserError`, `BadRequest` and
`SuspiciousOperation` keep Django's own answer.
