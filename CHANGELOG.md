# Changelog

## 0.1.0a4 (unreleased)

- **Breaking: the package and its app labels are renamed `admin_api` -> `admin_api_mcp`.** The
  unrelated `django-admin-api` package on PyPI installs `admin_api`; both now install together.
  - Code and settings: `admin_api` becomes `admin_api_mcp` in `INSTALLED_APPS`, `MIDDLEWARE`,
    dotted paths (`ADMIN_API_SEARCH` engine `BACKEND`s), imports and `@admin_api_mcp.view` /
    `@admin_api_mcp.display`. Loggers: `admin_api_mcp.mcp`, `admin_api_mcp.mcp.audit`,
    `admin_api_mcp.search`. A project that sets `ADMIN_API_TOKEN_MODEL = "admin_api.ApiToken"`
    sets `"admin_api_mcp.ApiToken"` or drops the setting.
  - Labels: `admin_api` -> `admin_api_mcp`, `admin_api_search` -> `admin_api_mcp_search`. Tables,
    migration history, content types, permissions, admin URLs (`/admin/admin_api_mcp/...`),
    `app_label.model` names in REST and MCP, and check ids (`admin_api_mcp.E001`,
    `admin_api_mcp_search.W001`) follow. Unchanged: the `ADMIN_API_*` settings names and the
    default URL namespace `admin_api`.
  - Upgrade an existing database: after the code and settings change (including project
    migrations that name `admin_api`, such as `("admin_api", "0002_mcp_confirmation")` or
    `to="admin_api.apitoken"`), run
    `manage.py migrate_from_admin_api --dry-run`, then `manage.py migrate_from_admin_api`, then
    `manage.py migrate`. The command migrates the new apps as far as the old ones were, copies
    the rows of the `admin_api` tables (same primary keys), copies content types and permissions with their
    user and group grants, and moves admin `LogEntry` rows to the new content types. The search
    index is not copied: run `manage.py search_index ensure` after `migrate`. Old tables and rows
    stay in place; a second run copies only what is missing.
- **Breaking: `require_dry_run` moves to `AdminApiSite` and gates REST too.** `AdminApiSite(admin_site, require_dry_run=True)`
  replaces `AdminMcpSite(api_site, require_dry_run=True)`; `confirm_token_max_age` and `requires_dry_run()` move with it.
  REST creates, updates, write views, actions and deletes now answer 409 `dry_run_required` without the confirm token
  of a dry run or preview, as MCP does, for the same API token. REST sends the token in the `Confirm-Token` header; a
  dry run, a delete preview (`GET <pk>/delete-preview/`) and an action preview return it. Tokens are bound to the
  `AdminApiSite` (signing salt `admin_api_mcp.confirm.<name>`): MCP sites over one API site share them, and the token
  of an MCP dry run unlocks the same REST write. `mcp_require_dry_run` and `get_mcp_confirm_state` keep their names
  and govern both surfaces. The token module is `admin_api_mcp.confirm` (was `admin_api_mcp.mcp.confirm`).
- **REST dry run.** `?dry_run=1` (or `true`) on `POST`, `PATCH`, `PUT` and on a `POST` to a custom view runs the
  admin's validation, saves nothing and answers 200 with the body of MCP's dry run: `{"dry_run", "valid", "note"}`, or
  `"valid": false` with `"errors"`. `DELETE <pk>/?dry_run=1` answers the delete preview. A value other than `1`,
  `true`, `0` or `false` answers 400 `invalid_arguments`. Before, the parameter was ignored and the write ran.
- **One flow for REST and MCP.** MCP deletes, delete previews and actions call `services.delete`,
  `services.delete_preview` and `services.run_action`; REST custom views call `services.run_view`; `describe_model`
  builds the input schema once through `services.schema(instance=, row_id=)`. For direct callers of the services:
  `services.create` and `services.update` with `dry_run=True` return the dry-run body (they returned `{}` or raised
  `ValidationFailed`), `services.update` and `services.run_view` lost `obj=`, `actions.run_action` is gone, and
  `custom_views.run_view(model_admin, request, spec, obj, data)` runs a view whose permissions the caller checked.
- MCP deletes write "Via MCP." in their LogEntry, as adds and changes do (`delete_object` and `delete_selected`).
- **`require_dry_run` now gates `delete_object`.** The preview returns a `confirm_token` bound to the record, its row and its deletion summary; `confirm=true` without it answers 409 `dry_run_required`. Breaking for gated sites: a one-call delete is refused.
- Search index: deleting an object removes its rows on commit, including `QuerySet.delete()` and bulk deletes through the admin, REST and MCP. The `post_delete` receiver turns off Django's fast delete project-wide.
- **Security fix: a view-only user or `:view` token no longer runs admin actions that declare no permissions.** REST and MCP now require `change` (permission and token scope) for such an action, and `list_models`, `describe_model` and `/schema/` stop listing it. Breaking: an action that only reads declares `permissions=["view"]`.
- **Security fix for 0.1.0a3 and earlier: the API no longer returns password hashes.** REST
  detail, MCP `get_object`, write responses and changelist columns returned the full stored hash
  of the user model's `password`, also to a view-only user. They now return `"[redacted]"` (the
  sensitive-field list below); with `password` excluded from it, the masked summary the admin shows
  (`{"algorithm", "iterations", "salt", "hash"}` with salt and hash cut to their first characters),
  or `null` for an unusable password. Upgrade if the stock `UserAdmin` (or any admin of the user
  model) is registered on a site the API wraps.
- **Sensitive fields are redacted** in REST and MCP output: detail, list (both shapes), inline
  rows, `totals` and write results return `"[redacted]"` and keep the key. Default list
  (`admin_api_mcp.sensitive.DEFAULT_SENSITIVE_FIELDS`): `password`, `passwd`, `secret`, `token`,
  `api_key`, `apikey`, `private_key`, `access_key`, `credential`, `credentials`, matched against
  whole `_`-separated parts of the name. `settings.ADMIN_API_SENSITIVE_FIELDS` replaces the list;
  an admin or inline adds exact keys with `api_sensitive_fields` and shows keys with
  `api_sensitive_exclude` (or `get_api_sensitive_fields(request)` / `get_api_sensitive_exclude(request)`).
  A free-form filter through a sensitive field answers `400 bad_lookup`, and a write that sends
  `"[redacted]"` as a sensitive field's value answers `400 validation_failed`.
- Redaction covers sensitive keys at every level of a JSON value and keeps sensitive fields out of the search index (run `manage.py search_index ensure` after upgrading); the REST reference lists what it does not cover.
- Hardening: a sensitive column cannot be sorted on (`?o=`, MCP `ordering`), filter errors other than a
  refused lookup answer a fixed detail without field names, `McpUserInstructions` is superuser-only, and a
  new token is shown on the admin's add response, not in a message.
- REST answers an unhandled exception with `500 {"error": "server_error"}` (it was Django's HTML 500) and logs
  it to the new `admin_api_mcp.api` logger. Django's `Http404`, `PermissionDenied`, `MultiPartParserError`,
  `BadRequest` and `SuspiciousOperation` keep Django's answer. REST and MCP share `errors.server_error`: both roll back an
  `ATOMIC_REQUESTS` transaction, and the MCP payload gains `"status": 500` and reads "The request failed; see
  the server log."
- REST authenticates before it checks the method: an anonymous call with a method the route does not take
  answers `401 not_authenticated`, not `405 method_not_allowed`.
- `resolve_entities` without the search index skips the search fields the API redacts, as the index does.
- MCP `list_objects` names the argument for a reserved filter key (`q` is `search`, `o` is `ordering`, `p` is
  `page`, `_per_page` is `per_page`); `all` points to `page` and `per_page`.
- The MCP server reads the SDK's wire types as `mcp.types` (no direct import of the `mcp-types` distribution).
- Development: ruff and zizmor pinned in a `lint` dependency group; the lint session also checks `scripts/` and
  the workflows (actions pinned to commit SHAs, checkouts without persisted credentials). `RuntimeWarning`
  fails the suite and the stdio subprocess. Query counts are pinned for `list_models`, `describe_model`,
  `create_object` and `update_object`.
- **Breaking: admin actions preview first.** REST `POST .../actions/<name>/` and MCP `run_action`
  run nothing without `"confirm": true` / `confirm=true` and return a preview: `action`,
  `description`, `count`, the first 20 `objects` (`more` counts the rest), `confirm_required`, and
  for `delete_selected` without an API twin the admin's delete confirmation data as `preview`.
  With `require_dry_run`, the preview carries a `confirm_token` and the run needs it: single
  use, bound to the user, API token, action, `ids` or `all` + `filters`, and the records the
  selection holds (a record joining or leaving it voids the token). A failed run leaves the token
  unspent. MCP `run_action` takes `confirm_token`, REST the `Confirm-Token` header; `services.run_action`
  lost `delete_preview`, reads `confirm` from the payload and takes `confirm_token`.
- The README quick start builds `api_site` before `admin.site.urls` and has its imports: the token
  admin registered after the admin URLs made `GET /admin/` answer 500 (`NoReverseMatch` for
  `app_list`).
- `LICENSE` file (MIT), shipped in the wheel and the sdist.
- Docs: the README and `docs/DECISIONS.md` state what the write tests check (an API update runs the
  admin's own `process_changeform` and save hooks); `docs/oauth.md` has a Note on open client registration.
- The GitHub repository is renamed to `RamezIssac/django-admin-api-mcp`; project URLs point to it
  (old URLs redirect).
- **New MCP tool `resolve_entities`** (read-only, §14.9): names the user typed become object ids and model
  labels across every model the user can see. Each term returns an `objects` and a `models` list,
  each with `status` `unique`, `ambiguous` or `none` and ranked candidates (`match`, `confidence`,
  `matched_field`, `label` as `str(obj)`). Terms take `kind` (`any`, `objects`, `models`),
  `models` (a top-level `models` is the default for terms without their own), and `for_field` (a create/update relation field or `inlines.<prefix>.<field>`, with the
  field's `limit_choices_to`). Candidates come from each admin's `get_search_results` over its
  `get_queryset(request)`, with its permissions, token scopes and live search fields.
  The `objects` list names `searched_models` only when its status is `none` or with `verbose=true`.
- `AdminMcpSite.excluded_models` (and the `excluded_models=` argument): app labels or
  `app_label.model_name` that `resolve_entities` never searches. Default: `auth`, `sessions`,
  `contenttypes`, `admin`, `admin_api_mcp`.
- `AdminMcpSite.get_entity_backend()` / `entity_backend_class`: the backend that finds
  candidates. The default `LiveEntityBackend` uses the admin's own search on any database.
- The default MCP instructions gain line 6: resolve names with `resolve_entities` first; reads use
  any `unique` result, writes only an `exact` or `exact_code` one, `ambiguous` and `none` ask.
- `InvalidArguments` moved to `admin_api_mcp.errors`; `admin_api_mcp.mcp.handlers` still imports it.
- **MCP answers in business wording.** The default instructions open with "This server gives you
  the user's business records and documents" and gain a paragraph asking the agent to name kinds
  of records by `name` / `name_plural`, records by their label, and to say "ID" only when needed.
  Line 6 now asks to list each ambiguous candidate's label and the kind of record, and to pass
  resolved IDs as describe_model's filter for that kind of record (e.g. `client`), not as `search`
  text.
- The default MCP instructions are 2,081 characters (were 2,540 after the lines above), same rules;
  line 4 says `delete_object` and `run_action` preview unless `confirm=true` and a required
  `confirm_token` comes with `run_action`'s preview.
  An `ambiguous` resolve now says to ask which one before running anything, not to run once per
  candidate.
- MCP `list_objects` with a `search` that finds nothing adds `searched_fields` (the admin's search
  fields), `id_filters` (the `list_filter` parameters that take a related record's ID, e.g.
  `client__id__exact`) and a `hint`.
- **MCP keys are `id` and `label`** (REST unchanged): object heads, inline rows, related records
  (`{"id", "label"}`), `list_objects` `columns[0]`, write results, delete previews, view results;
  `describe_model` `pk_field` is now `id_field`. `list_models` items start with `name`. The tool
  arguments are `id` and `ids`; `pk` and `pks` stay accepted as aliases for one release. An inline
  row sent with `id` updates that row, and `describe_model`'s update schema names that key `id`.
- Messages use verbose names and "ID", wrapped in `gettext`: `"No sales with ID 9."`,
  `"This connection may not change sales."`, `"No view 'x' on sales."`. Unknown, hidden and excluded models all answer `"This kind of record is not
  available here."` (was `No API for app.model` / `No MCP access to app.model`).
- `import admin_api_mcp` works without Django settings: the scope verbs and error default details are
  `gettext_lazy` strings.
- `PermissionDeniedError` has a default detail ("You do not have permission to do this."); the
  services pass one per operation (`"You may not change this sales."`). Promoted view tools say
  "(Same as run_view 'post' on sales.)" and "ID of the sales.".
- `AdminMcpSite.get_instructions(request)` (sent at `initialize`; the HTTP view builds one SDK
  `Server` per request) and `AdminMcpSite.get_language(request)` (default `None`: keep the active
  language), which wraps `call_tool` and `get_tools` in `translation.override`.
- **New opt-in app `admin_api_mcp.contrib.search`** (§14.10): a search index behind `resolve_entities`.
  One row per (object, search field) and per (model, label, language), text folded by `fold()`
  (accents, case, Arabic letter variants, digits, the Arabic article). Rows follow the MCP-exposed
  admins' local `search_fields` / `api_search_fields` and `Meta` labels under every `LANGUAGES` code.
  Saves update rows on commit; `post_migrate` refreshes the label rows. Hits are scoped like the live
  backend (exposure, permissions, token scopes, `excluded_models`, live search fields) and checked
  against the admin's `get_queryset(request)` inside the query. Run `migrate`, then
  `search_index ensure` on every deploy.
- Pluggable engines through `ADMIN_API_SEARCH` (`DEFAULT_ENGINE`, `ENGINES`), interface
  `engines.base.SearchEngine`. The built-in `db` engine (`admin_api_mcp_search_entry` table) runs on every
  database; on Postgres the migration installs `pg_trgm` and a GIN index, and a trigram pass adds
  `fuzzy` matches.
- Commands `rebuild_search_index [--model] [--models-only] [--batch-size]` and `search_index ensure`
  (fingerprint-gated rebuild; exits non-zero on a `C` / `POSIX` database ctype). System check
  `admin_api_mcp_search.W001` warns about that ctype.
- `admin_api_mcp.contrib.search.indexer.indexing_suspended()`: a context manager for bulk loads; saves
  inside it (this thread or task) skip the index until `rebuild_search_index` runs.
- Admin hooks `get_search_index_fields()`, `search_index_code_fields`, `search_aliases`.
- Installing the app sets `AdminMcpSite.entity_backend_class` to `SearchEntityBackend`; sites that
  set their own keep it. Backends receive `limit=` in `search_objects` and
  `search_models`.
- CI runs the search tests on Postgres 17 (nox session `tests_postgres`).
- **Per-user MCP instructions.** New model `admin_api_mcp.McpUserInstructions` (migration `0003`):
  one instructions text per user, set in the Django admin (`McpUserInstructionsAdmin`). The default
  `AdminMcpSite.get_instructions(request)` appends it to the site's instructions, cut at
  `instructions_max_length` (4,096) with a note.
- MCP `list_objects` pages through at most `AdminMcpSite.list_max_rows` records of a query (default
  1000, `None` for no cap). A larger query reports only the reachable `pages` and adds a `hint`
  pointing at reports, filters and search; a page past the cap answers `invalid_arguments`.
- **MCP dry runs validate only.** `dry_run=true` on `create_object` / `update_object` runs the
  permission checks, the admin's queryset and its form and inline validation, and saves nothing:
  no `save_model`, signal, `LogEntry` or e-mail. The validation runs in a transaction that is
  always rolled back: rows a form `clean()` writes are undone. A write view's dry run checks
  permissions and params without calling the view. The result is `dry_run`, `valid`
  and `errors` or `note`; `object` and `totals` come with the real write only.
  `writes.validate_changeform` is the validation half of `default_process_changeform`; an admin
  replaces it for dry runs with its own `validate_changeform(request, obj, change)`.
- **`get_mcp_confirm_state(request, obj)`** on the admin (default on `ApiAdminMixin`: `None`)
  adds state stored outside the object's row, such as the last row of a status log, to the
  `require_dry_run` confirm-token fingerprint. A concurrent change to that state now gets 409
  `invalid_confirm_token`.
- **MCP `run_action` with `delete_selected` needs `confirm=true`**, like `delete_object`. Without it
  the tool returns the selection's `count`, a `preview` (`to_delete`, `model_count`, `perms_needed`,
  `protected`, `can_delete`) and `confirm_required`, and deletes nothing. REST actions are unchanged.
- Action descriptions are formatted like the admin's action menu: `delete_selected` reads
  "Delete selected sales", not "Delete selected %(verbose_name_plural)s".
- **New MCP tool `get_history`** (read-only) and REST `GET <pk>/history/`: one record's admin
  history from `LogEntry`, newest first, each entry with `when`, `user`, `action` (`added`,
  `changed`, `deleted`) and `message` in the admin's own wording. `limit` defaults to 20, at most
  100; a `hint` says when older entries exist. Same permission as the admin's history page
  (`has_view_or_change_permission(obj)` on an object from `get_queryset`). A nested child admin
  can no longer be named `history`.
- **Write views log a change.** `@admin_api_mcp.view(writes=True)` run on one record (REST and MCP)
  creates a `LogEntry` like create and update do: `Ran <view title>.` (plus `Via MCP.`), without
  parameter values. A dry run rolls it back; write views on no single record log nothing.
- **Docs: OAuth in front of the MCP endpoint** ([docs/oauth.md](docs/oauth.md)). django-oauth-toolkit
  is the authorization server (DCR, CIMD, PKCE, RFC 9728 and RFC 8414 discovery). A project-side
  `OAuthAuthenticator` in `AdminMcpSite.authenticators` maps the access token to its user and its
  scopes to library scopes. A 401 points clients at the resource metadata.
- **File and image fields are writable** (REST and MCP, main form and inline rows):
  `{"filename", "content_base64"}` becomes an `UploadedFile` before the admin form runs, so the
  admin's own validation applies. `null` clears an optional file; leaving the field out keeps it.
  `AdminApiSite.max_upload_size` caps each file (default 5 MiB); bad base64, a bad file name or a
  file over the cap is a field error. Before, any write to an admin with a file field failed.
- File values read as `{"name", "url"}` (were the name alone).
- `input_schema` describes file fields as `{filename, content_base64}` (they were left out).
- An MCP dry run validates uploads and stores no file.
- A body over `DATA_UPLOAD_MAX_MEMORY_SIZE` answers `413 payload_too_large` as JSON (REST and MCP
  HTTP), not Django's HTML 400.
- **MCP `list_models` says what the user may do on each model**: `can` (the allowed operations of
  `view`, `add`, `change`, `delete`) and `actions` (the admin action names `get_actions(request)`
  allows), next to `views`. `can` replaces the `perms` object in `list_models` and
  `describe_model`; read-only sites give `["view"]` and no actions. REST keeps `perms`.
- **Permission errors point to that list.** A 403 `permission_denied` (or `read_only`) and the 404
  for an action the user may not run add `help`: on MCP "Call list_models to see what you may do
  on each model.", on REST "GET /api/v1/ to see what you may do on each model." Denials before any
  model (site access, CSRF, origin) carry no `help`.
- **`resolve_entities` reads model labels in any case** (`store.Client` is `store.client`, as in
  `list_objects`), in `models` and `for_field`. An unknown or hidden label is an `invalid_arguments`
  error naming it (was `status: none` with `searched_models: []`). A `for_field` that is not a
  relation field adds `help`: pass `models` to find a record by name.
- Instruction line 6, `none`: say nothing matched and ask whether to run it for everyone; run
  nothing more (was: offer the unfiltered answer).
- `AdminMcpSite.excluded_tools` (and `excluded_tools=`): tool names left out of `tools/list`. With
  `read_only=True, excluded_tools=["get_history"]` a question-answering client gets 6 generic tools.
- **Docs:** the README is the front door (quick start, tool table, security model, a comparison with
  the other admin-to-MCP packages, how the library is verified). The reference moved to
  `docs/rest-api.md`, `docs/mcp.md`, `docs/custom-views.md` and `docs/nested-admins.md`. README
  links are absolute GitHub URLs and work on PyPI.
- `server.json` for the MCP Registry and the `mcp-name` line in the README. The release workflow
  checks that its versions equal the tag.
- The nox matrix runs Python 3.11 (Django 5.2, latest MCP SDK), matching the 3.11 classifier.
- Tests hash passwords with MD5 (suite 13.7 s, was 94.7 s); the CI mutation run starts fresh on every push (no `mutants/` cache) and its report names the PR head commit.
- The mutation PR comment adds the coverage of the changed lines and lists survivors in a table capped at 40 rows.
- **Docs:** `docs/confirmation.md` (dry runs, the confirm token and what voids it, delete and action
  previews, REST vs MCP, the settings) and `docs/architecture.md` (the layers from `ModelAdmin` through
  `admin_api_mcp.services` to the REST views and MCP tools, what each tool calls, where permissions and
  validation run), both linked from the README; the dry-run and safer-writes text of `docs/mcp.md` moved
  to the first. The README comparison puts django-admin-fastmcp second, adds a lines-of-code row
  (cloc, latest PyPI wheels) and states that the code is written by coding agents and the design
  decisions by the author.
- The sdist holds the package, `tests/`, `docs/`, README, LICENSE and CHANGELOG; `examples/` is left out. The smoke example is now `examples/erp_smoke/`, run against django-erp-framework's public `api_tests` app.

## 0.1.0a3 (2026-11-19)

- **The MCP `confirm_token` is single-use and bound to the object's state.** It was a stateless
  signature, valid 15 minutes for any number of writes: one dry run allowed repeated writes, from
  any API token of the same user, after the object changed. Now the dry run stores a random `jti`
  in the new `McpConfirmation` model (migration `admin_api.0002`) with a fingerprint of the user,
  the API token, the operation, the exact arguments and the object's stored row. The real write
  spends it in one conditional `UPDATE`, in the same transaction as the write (row read
  `FOR UPDATE`): a failed write leaves the token unspent. A replay, another API token, other
  arguments or a changed object get 409 `invalid_confirm_token`; a call that does not match leaves
  the token unspent. The dry run then confirm flow and the error codes are unchanged. Run
  `migrate`.
- MCP writes check permissions and token scopes before the confirm token: a user who may not
  write gets 403 `permission_denied`, not 409 `dry_run_required` / `invalid_confirm_token`.
- Free-form changelist lookups (REST `?field__lookup=` and MCP `filters`) must start at a field
  the API shows: the pk, `list_display` field columns, `list_filter` fields, `date_hierarchy` and
  the API detail fields (add and change form). Other local fields answer 400 `bad_lookup`.
  `api_lookup_fields` / `get_api_lookup_fields(request)` sets the list explicitly.
- MCP `tools/list` no longer crashes for a non-superuser: tool permissions are checked in the
  sync thread (they query the database).
- Every MCP tool call is logged at INFO to the `admin_api.mcp.audit` logger (tool, user pk, token
  prefix, IP, model, pk, view, action, pks, `all`, `dry_run`, `confirm`, outcome), without `data`,
  `params` or `confirm_token`.
- `AdminApiConfig.default_auto_field = "django.db.models.AutoField"`, matching migration 0001: a
  project with `DEFAULT_AUTO_FIELD = BigAutoField` no longer sees a pending `admin_api` migration.

## 0.1.0a2 (2026-11-19)

- The project is renamed to `django-admin-api-mcp` on PyPI from this release. The import name
  `admin_api` is unchanged.
- The official `mcp` SDK is a core dependency and the `[mcp]` extra is gone: install with
  `pip install --pre django-admin-api-mcp`.
- `ADMIN_API_MCP_ENABLED` setting (default `True`): when `False`, the MCP HTTP view answers 404
  `mcp_disabled` and `manage.py mcp_serve` exits with an error.
- MCP `create_object` / `update_object` (and their dry runs) return the saved document's
  `totals`, declared per admin with `api_totals`. The object is reloaded after the save, so
  values written by signals are included (REST writes get the same reload and a `totals` entry).
- `AdminMcpSite(require_dry_run=True)` and `mcp_require_dry_run` on an admin: a real write
  (create, update, write views) is refused unless it carries the `confirm_token` returned by a
  matching, valid dry run. New error codes `dry_run_required` and `invalid_confirm_token`.
- LogEntry messages of MCP creates and updates end in `Via MCP.`.
- `get_mcp_description(request)` hook on `ApiAdminMixin`: override it to return another attribute
  (e.g. the admin's `description`) as the MCP description. `mcp_description` keeps working.
- `confirm_token` is a reserved view parameter name, next to `pk` and `dry_run`.

## 0.1.0a1 (published)

First alpha. Published as `django-admin-api2` (the `django-admin-api` name on PyPI is taken
by an unrelated package); the import package is `admin_api`.

- REST API from existing `ModelAdmin`s: changelist with admin filters/search/ordering,
  detail, `/schema/`, writes through the admin's own change-form pipeline with inline
  formsets, actions, delete with preview (decisions 8, 10, R4, 11a, 12, 13, R5).
- `api_` twins and `request.is_api` for API-specific behaviour; mixin-less admins are wrapped
  at runtime (§3, R3.4).
- Session + personal-access-token auth, tokens narrowed by scopes (15, R6, R7, §9.3).
- MCP server: Streamable HTTP and stdio transports, generic tools with
  `dry_run`, JSON Schema write payloads, official-client conformance tests (§14).
- Nested admins via django-subadmin; custom admin views via `@admin_api.view` (§15, §16).

Decision ids and section numbers refer to [docs/DESIGN.md](docs/DESIGN.md); the index with
the enforcing tests is [docs/DECISIONS.md](docs/DECISIONS.md).
