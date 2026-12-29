# Changelog

## Unreleased

### Breaking changes

- **MCP leaves `auth`, `sessions`, `contenttypes`, `admin` and `admin_api_mcp` out by default.** `AdminMcpSite.models`
  (and the `models=` argument) takes the `{"exclude": [...], "include": [...]}` rule of `ADMIN_API_MODELS` and
  applies it after the API site's rule, in every MCP tool, `tools/list` view tools, `resolve_entities` and the
  search index. Its default excludes those five labels; REST is unchanged. A project whose agent reads users or
  groups lists them: `AdminMcpSite(api_site, models={**AdminMcpSite.models, "include": ["auth.user"]})`. Every MCP
  site's rule is checked by `admin_api_mcp.E003` and `admin_api_mcp.E004`; the five default labels pass without their apps.

### Added

- **Search engine hooks** on `contrib.search.engines.base.SearchEngine`, no-ops by default: `prepare()` creates
  the index and applies its settings (`search_index ensure` and `rebuild_search_index` call it before their
  first write), `flush()` waits for queued writes and raises on a failed one (called after the model rows are
  replaced and after each model's rebuild), and `identity()` names the stored index. A non-empty `identity()`
  joins each model's rebuild fingerprint. The `db` engine returns `""` and keeps its 0.1.0 fingerprints:
  an upgrade rebuilds nothing.
- **Throttle hook.** `AdminApiSite.throttle(request, operation)` runs once per authenticated REST request and
  MCP tool call (HTTP and stdio), before the view or tool; it refuses nothing by default. Raising
  `admin_api_mcp.errors.Throttled(retry_after=...)` answers 429 `throttled` with `Retry-After` on REST and the
  same envelope, plus `retry_after`, in an MCP tool error. `operation` is the REST URL name or the MCP tool name.
- **Search sources.** `ADMIN_API_SEARCH["SOURCES"] = {name: {"BACKEND", "OPTIONS", "MODELS"}}` lets a search index
  the project already runs answer `resolve_entities` for the models in `MODELS`, read only. A source subclasses
  `admin_api_mcp.contrib.search.sources.base.SearchSource` and returns `(model, pk)` pairs from
  `search(SourceQuery)`. The core scopes every pk through the admin's `get_queryset(request)`, re-matches it on the
  live values of the request's allowed search fields (a `difflib` similarity floor of 0.7 for typos) and ranks it
  with the engine's hits; a pk found only through a redacted or stale value is dropped. Owned models keep their label
  rows and lose their object rows on the next `search_index ensure`. A model in two sources raises
  `ImproperlyConfigured`. Checks `admin_api_mcp_search.E001` (a `MODELS` entry that is not a model label) and `W002`
  (no MCP site indexes it); `search_index ensure` also stops on a source's own check errors. Sites without
  `SOURCES` keep their fingerprints and do not rebuild.
- **Haystack source.** `admin_api_mcp.contrib.search.sources.haystack.HaystackSource` answers for its `MODELS`
  from a django-haystack index: exact, prefix and fuzzy lookups on the document field of the connection
  `OPTIONS["USING"]` (default `"default"`). Checks `admin_api_mcp_search.E002` (a `MODELS` label the connection has
  no `SearchIndex` for) and `E003` (an unknown connection). django-haystack stays the project's own dependency.
- **modelsearch source.** `admin_api_mcp.contrib.search.sources.modelsearch.ModelSearchSource` reads the index of
  modelsearch (Wagtail search) for the models in `MODELS`: per model `autocomplete()`, then `search()`, then a
  `Fuzzy` search where the backend supports it. `OPTIONS["BACKEND"]` names the modelsearch backend (default
  `"default"`). Its check `admin_api_mcp_search.E002` names a `MODELS` entry modelsearch does not index. modelsearch
  stays the project's own dependency, not admin_api_mcp's.
- **Elasticsearch and OpenSearch sources.** `admin_api_mcp.contrib.search.sources.dsl.ElasticsearchDslSource` and
  `OpenSearchDslSource` read the Documents of django-elasticsearch-dsl and django-opensearch-dsl: per model, a
  `bool` of two lenient `multi_match` clauses over the index's default fields, one with `fuzziness: "AUTO"` (text
  and keyword fields) and one exact (also numbers, dates and booleans), `_source` off, and the hit ids as pks.
  `OPTIONS["DOCUMENTS"]` (`{label: dotted path}`) names the Document of a model that has several. Checks
  `admin_api_mcp_search.E002` (no single Document for a model, or the library is not installed), `E003` (a
  `DOCUMENTS` path that does not import) and `E004` (a Document overrides `generate_id`). The libraries are not
  dependencies of this package; nox session `tests_dsl` and the CI job `dsl` run the adapters against
  Elasticsearch 9.5 and OpenSearch 3.10.
- **Meilisearch engine and source**, with the `django-admin-api-mcp[meilisearch]` extra (`meilisearch>=0.43,<1`).
  `admin_api_mcp.contrib.search.engines.meilisearch.MeilisearchEngine` keeps the search rows in the index
  `OPTIONS["INDEX"]` (default `admin_api_mcp`) on `OPTIONS["URL"]` with `OPTIONS["API_KEY"]` and `OPTIONS["TIMEOUT_MS"]`
  (default 60000, HTTP calls and task waits, shared with the source); it prepares the index
  once per process before its first read or write, and `flush()` raises on a failed document task. Check
  `admin_api_mcp_search.E005`: the server does not answer. `admin_api_mcp.contrib.search.sources.meilisearch.MeilisearchSource`
  reads indexes the project already fills, one per model, keyed by the model's pk (django-meili's default; the
  indexes of django-meilisearch and wagtail-meilisearch read the same with an `INDEXES` entry), in one
  `multi_search` per page.
  `OPTIONS["INDEXES"]` maps a model label to its index uid, default the model's class name. Its server checks, with
  `check --database default` and in `search_index ensure` like the engine's: `W003` (the server does not answer),
  `E002` (no index for a `MODELS` label) and `E006` (the index does not display its primary key).
- **`SearchSource.check_server()`**, a no-op by default: a source's checks that call its server. The database-tagged
  check and `search_index ensure` run it; the plain `check` runs only `check()`.

### Changed

- **One audit trail for REST and MCP.** Every REST request now logs the record MCP tool calls log, on the new
  `admin_api_mcp.audit` logger, with `channel` (`API` or `MCP`) and `operation` (the tool, or the method and URL
  name: `PATCH object`); failed and refused requests included. REST writes and deletes now carry a LogEntry note
  as MCP ones do, and both name the token prefix: `Changed Name. Via API, token 1a2b3c4d.`,
  `Via MCP, token 1a2b3c4d.` (`Via API.` for a session login). REST LogEntry messages are therefore plain text, not
  Django's structured message. Fields and note: [audit](docs/rest-api.md#audit).
- Removed the undocumented `admin_api_mcp.mixins.MCP_NOTE` and `admin_api_mcp.mcp.sites.audit` / `audit_logger`;
  `admin_api_mcp.audit` holds the note and the record.
- **Cost ceilings per call.** `LiveEntityBackend.max_searches` (default 100, `None` for no cap) bounds the
  model searches of one `resolve_entities` call, terms times models; past it the call answers
  `invalid_arguments`. `AdminApiSite.max_page_size` (default 500) now also caps the `pks` of an action (MCP
  `ids`, 400 `invalid_json` past it) and the rows of each inline in a detail, with `inlines_more` counting the
  rows left out per inline prefix.

- **`describe_model` caps a filter's choices.** A filter with more than `AdminMcpSite.filter_max_choices` choices
  (default 50, `None` for no cap) returns its `parameters`, the `name` and `model` of the kind of record and a `hint`
  to pass an ID from `resolve_entities`, without `choices`, and builds no choice past the cap. A model whose filter
  spans 10,008 related records answers in 5,481 characters, down from 674,604. REST `schema/` is unchanged.
- **Read-only MCP sites.** A site with `read_only=True` sends `READ_ONLY_INSTRUCTIONS` where its `instructions`
  hold `DEFAULT_INSTRUCTIONS`: four numbered items, none on writes, dry runs or confirm tokens. Its `run_view` is
  annotated `readOnlyHint: true` and takes no `dry_run` or `confirm_token`.
- **`describe_model` lists `lookups`**: the fields a `'<field>__<operator>'` filter may start from, with their
  types, and the operators (`exact`, `in`, `gt`, `gte`, `lt`, `lte`, `isnull`, `icontains`, `istartswith`). A
  `bad_lookup` from `list_objects` or `run_action` carries the same fields and operators as `help`. A to-many
  relation is not listed: Django takes it as a filter from `list_filter` only.
- **Ordering by the record ID.** `list_objects` takes `id`, `pk` or the primary key's name in `ordering`
  (`["-id"]`), and REST takes `pk` as an `?o=` entry (`?o=-pk`, `?o=2.-pk`). An entry after it is not read.
- **`resolve_entities` answers `unique` for one kind of record.** An exact match next to a candidate of another
  model at confidence 0.7 or more answers `ambiguous`. A term narrowed with `models` or `for_field` is unchanged.
- **The MCP endpoint answers without its trailing slash.** `ApiRequestMiddleware` sends a POST whose path matches
  no URL and, with a slash, an MCP endpoint (`/mcp` for `path("mcp/", mcp_site.urls)`) to that endpoint. Django's
  redirect to the slash reached it as a GET, answered 405 `Use POST.`.

### Deprecated

- The audit logger `admin_api_mcp.mcp.audit` is renamed `admin_api_mcp.audit`, and the record attribute
  `mcp_audit` (key `tool`) is renamed `audit` (key `operation`). While a project configures the old logger or `admin_api_mcp.mcp`
  (a handler or a level), MCP records go to the old logger with both attributes, and it logs one warning. Both names
  stop working in 0.5.0.
- `AdminMcpSite.excluded_models` (argument and attribute) is renamed `resolve_excluded_models`, default empty: it
  narrows only `resolve_entities` and the search index. The old name works with a `DeprecationWarning` until 0.5.0.
- The MCP arguments `pk` and `pks` (aliases of `id` and `ids` since 0.1.0) work until 0.5.0. Each use logs a warning
  on the `admin_api_mcp.mcp` logger, and their schema descriptions name 0.5.0.
- The deprecation policy is in `CONTRIBUTING.md`: a renamed name works, with a warning, through the first minor
  release that warns and the next one.

### Fixed

- **`resolve_entities` finds a multi-table child through its parent.** With `contrib.search`, a search on a
  parent model alone (a `for_field` that points to it, `models` naming it, or a user who may see only the
  parent) found nothing of a child with its own admin, django-polymorphic children included. It now finds the
  child's object once, with the parent's id, the parent admin's search fields and `get_queryset(request)`. A
  child's rows also hold its parent admins' fields, a save through a parent instance writes the child's rows,
  and a parent's rebuild no longer writes a second copy of its children's rows. Run `search_index ensure`
  after upgrading: it rebuilds the parents with an indexed child and the children whose parent admins search
  other fields; every other model keeps its fingerprint.

### CI

- The nox matrix adds Django 6.0 (Python 3.12, latest MCP SDK, without django-subadmin, which has no 6.0
  release) and Python 3.14 (Django 6.1, latest MCP SDK): 9 test jobs. The classifiers name Django 6.0 and
  Python 3.14. CI also runs weekly on `main`, Monday 05:00 UTC.
- CI adds a "Wire contract" section to the PR report: the changes a PR makes to MCP
  `initialize` (instructions) and `tools/list` (names, schemas, annotations), to REST `openapi.json` and to the
  REST and MCP error responses, from snapshots of the merge base and the PR (`scripts/wire_contract.py`).
  The error responses include a throttled REST request and a throttled MCP tool call.
- Release workflow: the tagged commit must be on `main`, and `CHANGELOG.md` must have a dated section for the tag
  (`## X.Y.Z (YYYY-MM-DD)`). After the PyPI upload it creates a GitHub Release with that section as its notes
  and the sdist and wheel attached (`--prerelease` for `a`, `b`, `rc` and `.dev` versions).
- CI's new `build` job runs on every pull request: `uv build`, `twine check --strict`, and the wheel installed
  in a clean environment and imported from outside the checkout. The release publishes that job's `dist/`
  artifact; the publish job holds `id-token: write`, downloads the files and uploads them, with no checkout
  and no build.
- One CI job and nox session per search source and the Meilisearch engine: `haystack`, `modelsearch`, `dsl` (on
  Elasticsearch 9.5 and OpenSearch 3.10) and `meilisearch` (on Meilisearch 1.60), sessions `tests_<source>`. Each
  installs its dependency group of `pyproject.toml` (`haystack-tests`, `modelsearch-tests`, `dsl-tests`,
  `meilisearch-tests`) and runs under `tests/settings_sources.py`, which adds each installed library's apps. The
  `sources` group includes all four; the qa-gates workflow installs it and runs under `tests.settings_sources`
  with a Meilisearch server.
- One PR report, from the qa-gates workflow (`.github/workflows/qa.yml`): changed-line and changed-branch
  coverage with a `branch-coverage-min` floor, mutmut 3 on the changed lines (40 minutes, a fresh run per push),
  the public API names the PR adds, removes or re-signs, and the wire contract section. It replaces the
  `Mutation`, `API surface` and `PR comment` workflows, `scripts/mutate_changed.py` and `scripts/api_surface.py`.
  The run is advisory; a PR from a fork gets the report in the job summary.
- `tests/test_wire_contract.py` holds the MCP parse error's status, code, id and headers on MCP SDK 2.3.0 and 2.4,
  and a message starting "Parse error" with no traceback or request body: SDK 2.4 drops the parser's detail.

### Docs

- `docs/search.md`, the search guide: install, `ADMIN_API_SEARCH` (`DEFAULT_ENGINE`, `ENGINES`, `SOURCES`), the `db`
  and Meilisearch engines, each source (Haystack, modelsearch, Elasticsearch, OpenSearch, Meilisearch) with its install,
  `OPTIONS` and what it needs from the project's index, and every `admin_api_mcp_search` system check. The search
  section of `docs/mcp.md` moved there; README links it. `docs/DESIGN.md` 14.10 gains a Meilisearch engine entry and
  a Sources subsection: the seam, ownership, how a source answers, redaction, checks and each adapter.
- `SECURITY.md`: supported versions and private vulnerability reporting through GitHub security advisories.
- `docs/threat-model.md`: actors and what each is trusted for, prompt injection through record text and what bounds it,
  what a `confirm_token` proves (and that it does not prove a human approved the write), what token scopes cover.

### Development

- **Differential write tests** (`tests/test_differential_writes.py`): one payload per case goes through the HTML
  admin's change form, REST and MCP, and the saved rows, inline rows, LogEntry rows and validation errors are compared
  with the HTML admin's. Cases: a create with inline rows and tags, an update that changes, deletes and adds inline
  rows, an invalid create and an invalid update. MCP LogEntry messages differ only by the documented `Via MCP.` note.

## 0.2.0 (2026-12-14)

### Added

- **`writes.dry_run_changeform(model_admin, request, obj, change)`** is public: it validates a change-form POST
  request with the admin's own `validate_changeform` (else the default) in a transaction that is always rolled
  back, and returns the `ChangeformResult` without raising. REST and MCP dry runs call it.
- **OpenAPI 3.1 document and Swagger UI.** `GET /api/v1/openapi.json` describes the top-level models and
  operations the requesting user and token scopes allow: list parameters (filters, search, ordering, paging),
  create and update bodies (the `input_schema` of `schema/`), delete and its preview, history, actions and custom
  views, `?dry_run` and the `Confirm-Token` header, the error envelope, bearer and session security schemes.
  `/api/v1/docs/` renders it with Swagger UI behind the admin login; `AdminApiSite.swagger_ui_url` points at
  the assets (default: jsDelivr, `swagger-ui-dist@5.36.0`), `None` turns the page off. Nested admins are not
  in the document.
- `ADMIN_API_MODELS = {"exclude": [...], "include": [...]}` and `AdminApiSite(models={...})`: app labels or
  `app_label.model` labels that `AdminApiSite.is_exposed()` removes from, or adds back to, the exposed admins, on
  REST (including `openapi.json`) and MCP alike. Include wins over exclude, the site argument replaces the setting,
  and `api_enabled = False` still hides an admin. Without the setting every registered admin stays exposed, as
  before.
  `AdminMcpSite.excluded_models` keeps its defaults and still narrows only `resolve_entities` and the search index.
- System checks `admin_api_mcp.E003` (malformed `ADMIN_API_MODELS` or `models=`) and `admin_api_mcp.E004` (unknown
  or non-lowercase label).

### Docs

- The README section "How it is built and validated" and `docs/validation.md` define verification as three parts:
  real use in a pilot ERP project and the ecosystem around it, tests kept meaningful by mutation testing, and proof
  of work. CI, required checks and the release workflow are described as the automation that keeps them in place.

## 0.1.0 (2026-11-30)

First release outside the alpha series. Changes since 0.1.0a3:

### Breaking changes

- **The package and its app labels are renamed `admin_api` -> `admin_api_mcp`.** The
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
- **`require_dry_run` moves to `AdminApiSite` and gates REST and MCP alike.**
  `AdminApiSite(admin_site, require_dry_run=True)` replaces `AdminMcpSite(api_site, require_dry_run=True)`;
  `confirm_token_max_age` and `requires_dry_run()` move with it, and `mcp_require_dry_run` and
  `get_mcp_confirm_state` keep their names and govern both surfaces. A gated REST create, update, write view,
  action or delete now answers 409 `dry_run_required` without the confirm token of a dry run or preview, as MCP
  does, for the same API token. REST sends the token in the `Confirm-Token` header; a dry run, a delete preview
  (`GET <pk>/delete-preview/`) and an action preview return it. Tokens are bound to the
  `AdminApiSite` (signing salt `admin_api_mcp.confirm.<name>`): MCP sites over one API site share them, and the
  token of an MCP dry run unlocks the same REST write. The token module is `admin_api_mcp.confirm` (was
  `admin_api_mcp.mcp.confirm`).
- **`require_dry_run` gates deletes.** The delete preview returns a `confirm_token` bound to the record, its row
  and its deletion summary; a delete without it answers 409 `dry_run_required`. A one-call delete is refused on
  gated sites.
- **Admin actions preview first.** REST `POST .../actions/<name>/` and MCP `run_action` run nothing without
  `"confirm": true` / `confirm=true` and return a preview: `action`, `description`, `count`, the first 20
  `objects` (`more` counts the rest), `confirm_required`, and for `delete_selected` without an API twin the
  admin's delete confirmation data as `preview` (`to_delete`, `model_count`, `perms_needed`, `protected`,
  `can_delete`). With `require_dry_run`, the preview carries a `confirm_token` and the run needs it: single use,
  bound to the user, API token, action, `ids` or `all` + `filters`, and the records the selection holds (a record
  joining or leaving it voids the token). A failed run leaves the token unspent. MCP `run_action` takes
  `confirm_token`, REST the `Confirm-Token` header.
- **Admin actions that declare no permissions need `change`** (see Security). An action that only reads
  declares `permissions=["view"]`.
- **MCP keys are `id` and `label`** (REST unchanged): object heads, inline rows, related records
  (`{"id", "label"}`), `list_objects` `columns[0]`, write results, delete previews, view results;
  `describe_model` `pk_field` is now `id_field`. `list_models` items start with `name`. The tool
  arguments are `id` and `ids`; `pk` and `pks` stay accepted as aliases for one release. An inline
  row sent with `id` updates that row, and `describe_model`'s update schema names that key `id`.
- MCP `list_models` and `describe_model` return `can` (the allowed operations of `view`, `add`, `change`,
  `delete`) in place of the `perms` object; read-only sites give `["view"]`. REST keeps `perms`.
- File values read as `{"name", "url"}` (were the name alone).
- Direct callers of `admin_api_mcp.services`: `services.create` and `services.update` with `dry_run=True` return
  the dry-run body (they returned `{}` or raised `ValidationFailed`); `services.update` and `services.run_view`
  lost `obj=`; `services.run_action` lost `delete_preview`, reads `confirm` from the payload and takes
  `confirm_token`; `actions.run_action` is gone; `custom_views.run_view(model_admin, request, spec, obj, data)`
  runs a view whose permissions the caller checked.
- A nested child admin can no longer be named `history`.

### Security

- **Fix for 0.1.0a3 and earlier: the API no longer returns password hashes.** REST
  detail, MCP `get_object`, write responses and changelist columns returned the full stored hash
  of the user model's `password`, also to a view-only user. They now return `"[redacted]"` (the
  sensitive-field list below); with `password` excluded from it, the masked summary the admin shows
  (`{"algorithm", "iterations", "salt", "hash"}` with salt and hash cut to their first characters),
  or `null` for an unusable password. Upgrade if the stock `UserAdmin` (or any admin of the user
  model) is registered on a site the API wraps.
- **Fix: a view-only user or `:view` token no longer runs admin actions that declare no permissions.** REST and
  MCP require `change` (permission and token scope) for such an action, and `list_models`, `describe_model` and
  `/schema/` stop listing it.
- **Sensitive fields are redacted** in REST and MCP output: detail, list (both shapes), inline
  rows, `totals` and write results return `"[redacted]"` and keep the key. Default list
  (`admin_api_mcp.sensitive.DEFAULT_SENSITIVE_FIELDS`): `password`, `passwd`, `secret`, `token`,
  `api_key`, `apikey`, `private_key`, `access_key`, `credential`, `credentials`, matched against
  whole `_`-separated parts of the name. `settings.ADMIN_API_SENSITIVE_FIELDS` replaces the list;
  an admin or inline adds exact keys with `api_sensitive_fields` and shows keys with
  `api_sensitive_exclude` (or `get_api_sensitive_fields(request)` / `get_api_sensitive_exclude(request)`).
  A free-form filter through a sensitive field answers `400 bad_lookup`, and a write that sends
  `"[redacted]"` as a sensitive field's value answers `400 validation_failed`.
- Redaction covers sensitive keys at every level of a JSON value. The REST reference lists what it does not
  cover.
- The search index leaves sensitive fields out (run `manage.py search_index ensure` after upgrading), and
  `resolve_entities` without the index skips the search fields the API redacts.
- A sensitive column cannot be sorted on (`?o=`, MCP `ordering`).
- Filter errors other than a refused lookup answer a fixed detail without field names.
- `McpUserInstructions` is superuser-only in the admin.
- A new API token is shown on the admin's add response, not in a message.

### Added

- **REST dry run.** `?dry_run=1` (or `true`) on `POST`, `PATCH`, `PUT` and on a `POST` to a custom view runs the
  admin's validation, saves nothing and answers 200 with the body of MCP's dry run: `{"dry_run", "valid", "note"}`,
  or `"valid": false` with `"errors"`. `DELETE <pk>/?dry_run=1` answers the delete preview. A value other than
  `1`, `true`, `0` or `false` answers 400 `invalid_arguments`. Before, the parameter was ignored and the write ran.
- **New MCP tool `resolve_entities`** (read-only, §14.9): names the user typed become object ids and model
  labels across every model the user can see. Each term returns an `objects` and a `models` list,
  each with `status` `unique`, `ambiguous` or `none` and ranked candidates (`match`, `confidence`,
  `matched_field`, `label` as `str(obj)`). Terms take `kind` (`any`, `objects`, `models`),
  `models` (a top-level `models` is the default for terms without their own), and `for_field` (a create/update
  relation field or `inlines.<prefix>.<field>`, with the field's `limit_choices_to`). Candidates come from each
  admin's `get_search_results` over its `get_queryset(request)`, with its permissions, token scopes and live
  search fields. The `objects` list names `searched_models` only when its status is `none` or with
  `verbose=true`. Model labels are read in any case (`store.Client` is `store.client`); an unknown or hidden
  label is an `invalid_arguments` error naming it (was `status: none` with `searched_models: []`), and a `for_field` that is not a relation field adds `help`.
- `AdminMcpSite.excluded_models` (and the `excluded_models=` argument): app labels or
  `app_label.model_name` that `resolve_entities` never searches. Default: `auth`, `sessions`,
  `contenttypes`, `admin`, `admin_api_mcp`.
- `AdminMcpSite.get_entity_backend()` / `entity_backend_class`: the backend that finds
  candidates. The default `LiveEntityBackend` uses the admin's own search on any database.
  Backends receive `limit=` in `search_objects` and `search_models`.
- **New opt-in app `admin_api_mcp.contrib.search`** (§14.10): a search index behind `resolve_entities`.
  One row per (object, search field) and per (model, label, language), text folded by `fold()`
  (accents, case, Arabic letter variants, digits, the Arabic article). Rows follow the MCP-exposed
  admins' local `search_fields` / `api_search_fields` and `Meta` labels under every `LANGUAGES` code.
  Saves update rows on commit; `post_migrate` refreshes the label rows. Hits are scoped like the live
  backend (exposure, permissions, token scopes, `excluded_models`, live search fields) and checked
  against the admin's `get_queryset(request)` inside the query. Run `migrate`, then
  `search_index ensure` on every deploy. Installing the app sets `AdminMcpSite.entity_backend_class` to
  `SearchEntityBackend`; sites that set their own keep it.
- Deleting an object removes its search index rows on commit, including `QuerySet.delete()` and bulk deletes
  through the admin, REST and MCP. The `post_delete` receiver turns off Django's fast delete project-wide.
- Pluggable search engines through `ADMIN_API_SEARCH` (`DEFAULT_ENGINE`, `ENGINES`), interface
  `engines.base.SearchEngine`. The built-in `db` engine (`admin_api_mcp_search_entry` table) runs on every
  database; on Postgres the migration installs `pg_trgm` and a GIN index, and a trigram pass adds
  `fuzzy` matches.
- Commands `rebuild_search_index [--model] [--models-only] [--batch-size]` and `search_index ensure`
  (fingerprint-gated rebuild; exits non-zero on a `C` / `POSIX` database ctype). System check
  `admin_api_mcp_search.W001` warns about that ctype.
- `admin_api_mcp.contrib.search.indexer.indexing_suspended()`: a context manager for bulk loads; saves
  inside it (this thread or task) skip the index until `rebuild_search_index` runs.
- Admin hooks `get_search_index_fields()`, `search_index_code_fields`, `search_aliases`.
- **New MCP tool `get_history`** (read-only) and REST `GET <pk>/history/`: one record's admin
  history from `LogEntry`, newest first, each entry with `when`, `user`, `action` (`added`,
  `changed`, `deleted`) and `message` in the admin's own wording. `limit` defaults to 20, at most
  100; a `hint` says when older entries exist. Same permission as the admin's history page
  (`has_view_or_change_permission(obj)` on an object from `get_queryset`).
- **Per-user MCP instructions.** New model `admin_api_mcp.McpUserInstructions` (migration `0003`):
  one instructions text per user, set in the Django admin (`McpUserInstructionsAdmin`). The default
  `AdminMcpSite.get_instructions(request)` appends it to the site's instructions, cut at
  `instructions_max_length` (4,096) with a note.
- `AdminMcpSite.get_instructions(request)` (sent at `initialize`; the HTTP view builds one SDK
  `Server` per request) and `AdminMcpSite.get_language(request)` (default `None`: keep the active
  language), which wraps `call_tool` and `get_tools` in `translation.override`.
- **File and image fields are writable** (REST and MCP, main form and inline rows):
  `{"filename", "content_base64"}` becomes an `UploadedFile` before the admin form runs, and the
  admin's own validation applies. `null` clears an optional file; leaving the field out keeps it.
  `AdminApiSite.max_upload_size` caps each file (default 5 MiB); bad base64, a bad file name or a
  file over the cap is a field error. `input_schema` describes file fields as `{filename, content_base64}`,
  and an MCP dry run validates uploads and stores no file. Before, any write to an admin with a file field
  failed.
- **MCP `list_models` lists the admin actions** each model allows the user (`actions`, from
  `get_actions(request)`), next to `can` and `views`. Read-only sites list no actions.
- **Permission errors point to that list.** A 403 `permission_denied` (or `read_only`) and the 404
  for an action the user may not run add `help`: on MCP "Call list_models to see what you may do
  on each model.", on REST "GET /api/v1/ to see what you may do on each model." Denials before any
  model (site access, CSRF, origin) carry no `help`.
- `AdminMcpSite.excluded_tools` (and `excluded_tools=`): tool names left out of `tools/list`. With
  `read_only=True, excluded_tools=["get_history"]` a question-answering client gets 6 generic tools.
- MCP `list_objects` pages through at most `AdminMcpSite.list_max_rows` records of a query (default
  1000, `None` for no cap). A larger query reports only the reachable `pages` and adds a `hint`
  pointing at reports, filters and search; a page past the cap answers `invalid_arguments`.
- MCP `list_objects` with a `search` that finds nothing adds `searched_fields` (the admin's search
  fields), `id_filters` (the `list_filter` parameters that take a related record's ID, e.g.
  `client__id__exact`) and a `hint`.
- **`get_mcp_confirm_state(request, obj)`** on the admin (default on `ApiAdminMixin`: `None`)
  adds state stored outside the object's row, such as the last row of a status log, to the
  `require_dry_run` confirm-token fingerprint. A concurrent change to that state gets 409
  `invalid_confirm_token`.
- **Write views log a change.** `@admin_api_mcp.view(writes=True)` run on one record (REST and MCP)
  creates a `LogEntry` like create and update do: `Ran <view title>.` (plus `Via MCP.`), without
  parameter values. A dry run rolls it back; write views on no single record log nothing.
- `server.json` for the MCP Registry and the `mcp-name` line in the README. The release workflow
  checks that its versions equal the tag.
- `LICENSE` file (MIT), shipped in the wheel and the sdist.

### Changed

- **One flow for REST and MCP.** MCP deletes, delete previews and actions call `services.delete`,
  `services.delete_preview` and `services.run_action`; REST custom views call `services.run_view`;
  `describe_model` builds the input schema once through `services.schema(instance=, row_id=)`.
- MCP deletes write "Via MCP." in their `LogEntry`, as adds and changes do (`delete_object` and
  `delete_selected`).
- **MCP dry runs validate only.** `dry_run=true` on `create_object` / `update_object` runs the
  permission checks, the admin's queryset and its form and inline validation, and saves nothing:
  no `save_model`, signal, `LogEntry` or e-mail. The validation runs in a transaction that is
  always rolled back: rows a form `clean()` writes are undone. A write view's dry run checks
  permissions and params without calling the view. The result is `dry_run`, `valid`
  and `errors` or `note`; `object` and `totals` come with the real write only.
  `writes.validate_changeform` is the validation half of `default_process_changeform`; an admin
  replaces it for dry runs with its own `validate_changeform(request, obj, change)`.
- **MCP answers in business wording.** The default instructions open with "This server gives you
  the user's business records and documents" and ask the agent to name kinds of records by `name` /
  `name_plural`, records by their label, and to say "ID" only when needed. They say `delete_object` and
  `run_action` preview unless `confirm=true`, and that a required `confirm_token` comes with `run_action`'s
  preview. They are 2,072 characters.
- The default instructions gain a line on `resolve_entities`: resolve names first; reads use any `unique`
  result, writes only an `exact` or `exact_code` one. On `ambiguous`, list each candidate's label and kind of
  record and ask which one before running anything; on `none`, say nothing matched and ask whether to run it
  for everyone. Resolved IDs go in as describe_model's filter for that kind of record (e.g. `client`), not as
  `search` text.
- Messages use verbose names and "ID", wrapped in `gettext`: `"No sales with ID 9."`,
  `"This connection may not change sales."`, `"No view 'x' on sales."`. Unknown, hidden and excluded models
  all answer `"This kind of record is not available here."` (was `No API for app.model` /
  `No MCP access to app.model`).
- `PermissionDeniedError` has a default detail ("You do not have permission to do this."); the
  services pass one per operation (`"You may not change this sales."`). Promoted view tools say
  "(Same as run_view 'post' on sales.)" and "ID of the sales.".
- Action descriptions are formatted like the admin's action menu: `delete_selected` reads
  "Delete selected sales", not "Delete selected %(verbose_name_plural)s".
- MCP `list_objects` names the argument for a reserved filter key (`q` is `search`, `o` is `ordering`, `p` is
  `page`, `_per_page` is `per_page`); `all` points to `page` and `per_page`.
- REST answers an unhandled exception with `500 {"error": "server_error"}` (it was Django's HTML 500) and logs
  it to the new `admin_api_mcp.api` logger. Django's `Http404`, `PermissionDenied`, `MultiPartParserError`,
  `BadRequest` and `SuspiciousOperation` keep Django's answer. REST and MCP share `errors.server_error`: both
  roll back an `ATOMIC_REQUESTS` transaction, and the MCP payload gains `"status": 500` and reads "The request
  failed; see the server log."
- REST authenticates before it checks the method: an anonymous call with a method the route does not take
  answers `401 not_authenticated`, not `405 method_not_allowed`.
- A body over `DATA_UPLOAD_MAX_MEMORY_SIZE` answers `413 payload_too_large` as JSON (REST and MCP
  HTTP), not Django's HTML 400.
- `import admin_api_mcp` works without Django settings: the scope verbs and error default details are
  `gettext_lazy` strings.
- `InvalidArguments` moved to `admin_api_mcp.errors`; `admin_api_mcp.mcp.handlers` still imports it.
- The MCP server reads the SDK's wire types as `mcp.types` (no direct import of the `mcp-types` distribution).
- The GitHub repository is renamed to `RamezIssac/django-admin-api-mcp`; project URLs point to it
  (old URLs redirect).
- The sdist holds the package, `tests/`, `docs/`, README, LICENSE and CHANGELOG; `examples/` is left out.

### Fixed

- The README quick start builds `api_site` before `admin.site.urls` and has its imports: the token
  admin registered after the admin URLs made `GET /admin/` answer 500 (`NoReverseMatch` for
  `app_list`).

### Docs

- The README is the front door (quick start, tool table, security model, a comparison with
  the other admin-to-MCP packages, how the library is verified). The reference moved to
  `docs/rest-api.md`, `docs/mcp.md`, `docs/custom-views.md` and `docs/nested-admins.md`. README
  links are absolute GitHub URLs and work on PyPI.
- `docs/confirmation.md` (dry runs, the confirm token and what voids it, delete and action previews, REST and
  MCP, the settings) and `docs/architecture.md` (the layers from `ModelAdmin` through `admin_api_mcp.services`
  to the REST views and MCP tools, what each tool calls, where permissions and validation run), both linked
  from the README.
- The README comparison puts django-admin-fastmcp second, adds a lines-of-code row (cloc, latest PyPI
  wheels) and states that the code is written by coding agents and the design decisions by the author.
- The README and `docs/DECISIONS.md` state what the write tests check (an API update runs the
  admin's own `process_changeform` and save hooks).
- [docs/oauth.md](docs/oauth.md): OAuth in front of the MCP endpoint. django-oauth-toolkit is the
  authorization server (DCR, CIMD, PKCE, RFC 9728 and RFC 8414 discovery). A project-side
  `OAuthAuthenticator` in `AdminMcpSite.authenticators` maps the access token to its user and its
  scopes to library scopes. A 401 points clients at the resource metadata. A Note covers open client
  registration.

### Development

- CI runs mutation testing on the lines a PR changes (report only, mutmut). Each run starts fresh (no
  `mutants/` cache), names the
  PR head commit, and its PR comment adds the coverage of the changed lines and a survivor table capped at
  40 rows.
- CI posts a per-PR report of public API changes (`scripts/api_surface.py`); one fork-safe workflow posts
  the PR comments.
- The suite turns `DeprecationWarning`, `PendingDeprecationWarning`, `ResourceWarning`,
  `PytestUnraisableExceptionWarning` and `RuntimeWarning` into errors (`RuntimeWarning` also in the stdio
  subprocess).
- Query counts are pinned for REST changelist and detail and MCP `list_objects`, `get_object`,
  `list_models`, `describe_model`, `create_object` and `update_object`.
- ruff and zizmor are pinned in a `lint` dependency group; the lint session also checks `scripts/` and
  the workflows (actions pinned to commit SHAs, checkouts without persisted credentials).
- The nox matrix runs Python 3.11 (Django 5.2, latest MCP SDK), matching the 3.11 classifier. CI runs the
  search tests on Postgres 17 (nox session `tests_postgres`).
- Tests hash passwords with MD5 (suite 13.7 s, was 94.7 s).
- The package is 166 code lines shorter with behaviour unchanged.
- The smoke example is `examples/erp_smoke/`, run against django-erp-framework's public `api_tests` app.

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

Decision ids and section numbers refer to [docs/DESIGN.md](docs/DESIGN.md).
