# REST API reference

`AdminApiSite` serves every `ModelAdmin` of the wrapped admin site under `/api/v1/`. Setup is in the
[README quick start](../README.md#quick-start).

## Endpoints

| Endpoint | |
|---|---|
| `GET /api/v1/` | apps/models the user may use, with permissions |
| `GET /api/v1/<app>/<model>/` | changelist: admin filters (`?status__exact=`), search `?q=`, ordering `?o=`, page `?p=`, `_per_page`, `_shape=columnar`; free-form lookups only on fields the API shows (`api_lookup_fields` to widen or narrow) |
| `GET /api/v1/<app>/<model>/schema/` | columns, filters with their params, search, ordering, pagination, actions, `input_schema` (JSON Schema for create/update) |
| `POST /api/v1/<app>/<model>/` | create, through the admin form + inline formsets |
| `GET /api/v1/<app>/<model>/<pk>/` | detail: fieldsets (or `api_detail_fields`) + inlines |
| `PATCH`/`PUT /api/v1/<app>/<model>/<pk>/` | update; `{"inlines": {"items": [{"pk": 1, "quantity": 2}, {"pk": 2, "_delete": true}, {...new}]}}` |
| `DELETE /api/v1/<app>/<model>/<pk>/` | `delete_model` + LogEntry; 409 when protected |
| `GET /api/v1/<app>/<model>/<pk>/delete-preview/` | the admin's delete confirmation data as JSON |
| `GET /api/v1/<app>/<model>/<pk>/history/` | the admin history (LogEntry), newest first; `?limit=` (default 20, max 100) |
| `POST /api/v1/<app>/<model>/actions/<name>/` | run an admin action on `{"pks": [...]}` or `{"all": true}` (+ filters); `api_<name>` twin for actions that return files/pages |
| `GET`/`POST /api/v1/<app>/<model>/views/<name>/` | run a custom view ([custom views](custom-views.md)) |
| `GET`/`POST /api/v1/<app>/<model>/<pk>/views/<name>/` | run a custom view on one object |

Nested admins (django-subadmin) have the same endpoints under their parent's address:
[nested admins](nested-admins.md).

## Writes

Writes run the admin's own pipeline. The JSON is translated into the change form's POST data and
passed to `process_changeform(request, obj, change)` when the admin defines it (the hook
django-erp-framework uses for its `whole_changeform_validation`, `pre_save` and `post_save`), or to a
default that mirrors `ModelAdmin._changeform_view`. LogEntry, reversion (`VersionAdmin`) and
`message_user` work as in the HTML admin. Design: [DESIGN.md §6](DESIGN.md#6-write-side).

## File uploads

File and image fields, on the main form and in inline rows, take
`{"filename": "a.pdf", "content_base64": "..."}`; `null` clears an optional file and a write that
leaves the field out keeps it. Reads return `{"name", "url"}`. `AdminApiSite.max_upload_size`
caps each file (default 5 MiB).

Note: raise `DATA_UPLOAD_MAX_MEMORY_SIZE` to about 1.4 times the cap and not leave Django's 2.5 MB
default, because base64 adds a third and a larger body answers `413 payload_too_large`.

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
