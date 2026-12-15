# MCP guide

`AdminMcpSite` serves the admin to AI agents (Claude Code, Claude Desktop, any MCP client) with the
same permissions, validation, change-form hooks and audit trail as the HTML admin. The quick start
and the tool overview are in the [README](../README.md#quick-start); connecting a client step by step
is in [Connect Claude Code](connect-claude-code.md). How the tools sit on the same service layer as the
REST API: [architecture](architecture.md).

## The site

```python
# urls.py, after api_site = AdminApiSite(admin_site=admin.site)
from admin_api_mcp.mcp import AdminMcpSite

mcp_site = AdminMcpSite(api_site)            # AdminMcpSite(api_site, read_only=True) for reads only
# AdminMcpSite(api_site, read_only=True, excluded_tools=["get_history"]): question answering, 5 tools fewer
urlpatterns += [path("mcp/", mcp_site.urls)]  # Streamable HTTP
```

```bash
# a token for the agent (scopes recommended)
python manage.py create_api_token alice --kind mcp --name claude --scope 'store.*:view'

# local, stdio
claude mcp add shop -e ADMIN_API_TOKEN=aapi_… -- python manage.py mcp_serve
# remote, HTTP
claude mcp add --transport http shop https://shop.example.com/mcp/ --header "Authorization: Bearer aapi_…"
```

- The HTTP endpoint takes bearer tokens only (no session cookies) and checks a browser `Origin`
  against the request's host and `CSRF_TRUSTED_ORIGINS`. OAuth sign-in (claude.ai custom
  connectors): [Put OAuth in front of the MCP endpoint](oauth.md).
- `ADMIN_API_MCP_ENABLED = False` in settings turns the MCP endpoints off: the HTTP view answers
  404 `mcp_disabled`, `manage.py mcp_serve` exits with an error. It defaults to `True`.
- MCP serves the API site's models minus `auth`, `sessions`, `contenttypes`, `admin` and `admin_api_mcp`
  ([MCP models](#mcp-models)).
- `list_objects` pages through the first `AdminMcpSite.list_max_rows` records of a query (default
  1000, `None` for no cap). A larger query adds a `hint` pointing at reports, filters and search, and
  a page past the cap answers `invalid_arguments` with the same hint.

## MCP models

`AdminMcpSite(api_site, models={...})` takes the `{"exclude": [...], "include": [...]}` rule of
[`ADMIN_API_MODELS`](rest-api.md#exposed-models) and applies it after the API site's rule: MCP serves a model only
when both leave it in. Every tool honours it, and a view published with `mcp_tool=` leaves `tools/list` with its
model.

```python
# the default: Django's own apps and this package's are left out of MCP
AdminMcpSite.models = {"exclude": ["auth", "sessions", "contenttypes", "admin", "admin_api_mcp"]}

# keep that default, add the users back
mcp_site = AdminMcpSite(api_site, models={**AdminMcpSite.models, "include": ["auth.user"]})
```

- The argument (or a subclass's `models`) replaces the default, and `include` wins over `exclude`. A model the API
  site hides stays hidden.
- A hidden model answers `not_found`, like a model that does not exist.
- Every MCP site's rule is checked like `ADMIN_API_MODELS` (`admin_api_mcp.E003`, `admin_api_mcp.E004`). The five
  default labels pass the check when their apps are not installed.

## Tools

The README lists the 11 generic tools: [What the agent gets](../README.md#what-the-agent-gets).
Each view published with `mcp_tool=` adds one more ([custom views](custom-views.md)).
`list_models` returns, per model, what the user may do (`can`: view, add, change, delete), its
`actions` and its `views`; a permission error points the agent back to it.

On the admin:

- `mcp_description = "…"`: context for the LLM; a string or a callable of the request. To reuse
  another attribute, override `get_mcp_description(self, request)` (`ApiAdminMixin`):
  `def get_mcp_description(self, request): return self.description`.
- `mcp_enabled = False`: hide the admin from MCP only.
- In hooks: `request.is_mcp` and `request.is_dry_run`.

Results redact [sensitive fields](rest-api.md#sensitive-fields) like REST: `"[redacted]"` in `get_object`,
`list_objects`, inline rows, write results and `totals`.

## Safer writes

Dry runs, the confirm token of `AdminApiSite(require_dry_run=True)` (it gates REST too), and the delete and
action previews: [how confirmation works](confirmation.md).

**Totals.** `api_totals = ["value", "quantity"]` on the admin (field names, admin methods or model
attributes) adds a `totals` entry to the result of `create_object` and `update_object`. The saved
document is read back first: values written by signals are included.

## Audit

The LogEntry of an MCP create or update reads, for example, `Changed Status. Via MCP.`; an MCP delete's reads
`Via MCP.`
A write view (`@admin_api_mcp.view(writes=True)`) run on one record logs `Ran <view title>. Via MCP.`, without
its parameter values; write views on no single record log nothing.

Every tool call is logged at INFO to the `admin_api_mcp.mcp.audit` logger: tool, user pk, token
prefix, IP, model, pk, view, action, pks, `all`, `dry_run`, `confirm` and the outcome (`ok` or the
error code), without `data`.

## Business wording

The default server instructions ask the agent to talk in business language: kinds of records by
their verbose `name`, records by their `label`, "ID" only when needed. The tools answer the same
way: records carry `id` and `label` (REST keeps `pk` and `str`), related records are
`{"id", "label"}`, and messages use verbose names (`"No sales with ID 9."`, `"You may not change
this sales."`, `"This kind of record is not available here."`). The arguments `pk` and `pks` are
still accepted as aliases of `id` and `ids` until 0.5.0; each use logs a warning on the `admin_api_mcp.mcp`
logger ([deprecations](../CONTRIBUTING.md#deprecations)). A `list_objects` search that finds
nothing returns `searched_fields`, `id_filters` (e.g. `client__id__exact`) and a `hint` to filter
by a resolved ID.

## Per-user instructions

A superuser can write instructions for one user in `McpUserInstructions` (app `admin_api_mcp`, migration
`0003`, edited in the Django admin under "MCP user instructions"). They are added after the site's
instructions each time the user connects, for example "Answer in Arabic." or "I am a developer:
model paths, field names and IDs are fine." The whole text is cut at
`AdminMcpSite.instructions_max_length` (4,096 characters) with a note saying so.

Two hooks on `AdminMcpSite` adapt this per request:

```python
class ShopMcpSite(AdminMcpSite):
    def get_instructions(self, request):   # sent at initialize
        return super().get_instructions(request) + "\nThe fiscal year starts in July."

    def get_language(self, request):       # tool calls and tool lists run in it; default None
        return "ar"                        # None keeps the active language (LocaleMiddleware)
```

New instructions apply from the user's next connection.

## Resolving names

`resolve_entities` turns the words a user typed into ids before the agent filters, reports or
writes. Each term returns two lists, `objects` and `models` ("clients" names a model), each with a
`status` of `unique`, `ambiguous` or `none` and ranked candidates (`model`, `id`, `label`,
`confidence`, `match`, `matched_field`).

```json
{"terms": [{"text": "ahmed", "for_field": {"model": "store.payment", "field": "client"}},
           {"text": "S-1", "models": ["store.sales"]},
           {"text": "invoices", "kind": "models"}],
 "models": ["store.client"],
 "limit": 5}
```

A top-level `models` applies to every term without its own `models` or `for_field`.

- Objects come from each admin's own `get_search_results` over its `get_queryset(request)`, with
  its live `get_search_fields(request)`; models must be MCP-exposed, viewable by the user and
  allowed by the token scopes. `for_field` (a relation field, or `inlines.<prefix>.<field>`)
  searches the related admin with the field's `limit_choices_to`.
- Match and confidence: `exact` 1.0, `exact_code` 0.95 (`slug`, `code`, `reference`,
  `ref_number`), `prefix` 0.85, `word` 0.8, `word_prefix` 0.75, `contains` 0.6, `search` 0.5 (found
  by the admin's search, no single field holds the whole term).
- `status`: `none` without candidates; with `exact` or `exact_code` candidates, `unique` when there
  is exactly one of them; otherwise `unique` when exactly one candidate reaches 0.7.
- `AdminMcpSite(api_site, resolve_excluded_models=[...])` takes app labels or `app_label.model` that
  `resolve_entities` and the search index skip; the models stay listed and readable. The default is empty.
  To hide a model from MCP, use [MCP models](#mcp-models). `excluded_models`, the old name, works with a
  `DeprecationWarning` until 0.5.0.
- The search runs through `AdminMcpSite.get_entity_backend()`. Without the search index below,
  `LiveEntityBackend` runs each admin's own search; it needs no index and works on any database.
- `LiveEntityBackend.max_searches` (default 100, `None` for no cap) bounds the model searches of one call,
  terms times the models each term searches; past it the call answers `invalid_arguments`.
- Tool calls pass through `AdminApiSite.throttle` ([cost ceilings and throttling](rest-api.md#cost-ceilings-and-throttling)).

## Search index (`admin_api_mcp.contrib.search`)

An opt-in app that keeps one row per (object, search field) and per (model, label, language) in a
search engine. `resolve_entities` then finds names across all models in one query, and catches typos
on Postgres. Installing the app switches `resolve_entities` to the index.

```python
INSTALLED_APPS = [..., "admin_api_mcp", "admin_api_mcp.contrib.search"]
```

```bash
python manage.py migrate                  # the table, and on Postgres pg_trgm with a GIN index
python manage.py search_index ensure      # every deploy, after migrate
```

- Rows come from each MCP-exposed admin (minus `resolve_excluded_models`): its `search_fields` and
  `api_search_fields` that are local text or number fields (relation paths, dates and booleans are
  skipped), plus `verbose_name`, `verbose_name_plural` and `model_name` under every `LANGUAGES` code.
  Text is folded on both sides: accents, case, Arabic letter variants and digits, the Arabic article.
- Admin hooks: `get_search_index_fields()` replaces the derived field list, `search_index_code_fields`
  adds fields whose exact match is `exact_code`, `search_aliases = {"en": ["bills"]}` adds model names.
- Saves and deletes update rows on commit, including `QuerySet.delete()` and bulk deletes through the
  admin, REST and MCP. The `post_delete` receiver turns off Django's fast delete: every
  `QuerySet.delete()` in the project loads its rows first. `QuerySet.update()`, bulk writes and
  `loaddata` are not seen; every hit is still checked against the admin's `get_queryset(request)`.
  `search_index ensure` refreshes the label rows and rebuilds the models whose index fields, languages
  or engine changed; it exits non-zero on a Postgres database with a `C` or `POSIX` ctype.
  `rebuild_search_index [--model app.Model] [--models-only] [--batch-size 1000]` rebuilds in batches.
  For a bulk load or delete, run it inside `with indexing_suspended():`
  (`admin_api_mcp.contrib.search.indexer`) and run `rebuild_search_index` afterwards; only writes in
  that thread or task skip the index.
- The built-in `db` engine works on every database; on Postgres a trigram pass adds `fuzzy` matches
  (confidence `0.6 x word_similarity`, threshold 0.4). Other engines plug in by settings:

```python
ADMIN_API_SEARCH = {
    "DEFAULT_ENGINE": "db",
    "ENGINES": {
        "db": {"BACKEND": "admin_api_mcp.contrib.search.engines.db.DatabaseEngine",
               "OPTIONS": {"TRIGRAM_THRESHOLD": 0.4}},
        # "meili": {"BACKEND": "admin_api_mcp.contrib.search.engines.meilisearch.MeilisearchEngine",
        #           "OPTIONS": {"URL": "http://127.0.0.1:7700", "API_KEY": "...", "INDEX": "admin_api_mcp"}},
    },
}
```

An engine subclasses `admin_api_mcp.contrib.search.engines.base.SearchEngine`: `upsert`, `delete_rows`,
`replace_model_rows`, `prune`, `search` (hits carry an `engine_score` from 0 to 1), and the flag
`scope_pushdown`. Three hooks default to no-ops: `prepare()` creates the index before `search_index ensure`
and `rebuild_search_index` write, `flush()` waits for queued writes after the model rows and after each
model's rebuild, and `identity()` names the stored index in the rebuild fingerprint. Engines without `scope_pushdown` get their hits filtered through the admin's
`get_queryset(request)`.

A search index the project already runs can answer for some models, read only:

```python
ADMIN_API_SEARCH = {
    "SOURCES": {
        "site": {"BACKEND": "myproject.search.MySource", "OPTIONS": {...}, "MODELS": ["shop.customer"]},
    },
}
```

A source subclasses `admin_api_mcp.contrib.search.sources.base.SearchSource` and implements
`search(query)`, which returns `(model, pk)` pairs best first for `query.text` (the raw term) and
`query.models`, and optionally `check()` and `check_server()` (checks that call its server, run with
`check --database default` and by `search_index ensure`). Their library keeps the index, its signals and its rebuild;
the search index keeps only the label rows of those models. Every pk a source returns goes through the
admin's `get_queryset(request)` and is re-matched on the live values of the fields the request may
search: a pk found only through a redacted or stale value is dropped.

Note: list the fields agents may match in the admin's `search_fields` (or `api_search_fields`) and not
only in their index, because the re-match reads the admin's fields.

Meilisearch, with `pip install 'django-admin-api-mcp[meilisearch]'`: the `MeilisearchEngine` above, and
`admin_api_mcp.contrib.search.sources.meilisearch.MeilisearchSource` for indexes keyed by the model's pk
(django-meili's default). Its `OPTIONS` take `URL`, `API_KEY`, `TIMEOUT_MS` and `INDEXES` (`{label: index uid}`,
default the model's class name).
