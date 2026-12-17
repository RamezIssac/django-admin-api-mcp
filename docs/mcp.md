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
- `describe_model` lists a filter's choices up to `AdminMcpSite.filter_max_choices` (default 50, `None` for
  no cap). A larger filter returns its `parameters`, the `name` and `model` of the kind of record and a
  `hint` to pass an ID from `resolve_entities`.
- A POST to the endpoint without its trailing slash (`/mcp`) is answered like `/mcp/`, by
  `ApiRequestMiddleware`.
- `AdminMcpSite(api_site, read_only=True)` lists no write tool, annotates `run_view` as a read tool without
  `dry_run` and `confirm_token`, and sends `READ_ONLY_INSTRUCTIONS` (`admin_api_mcp.mcp.sites`) where its
  `instructions` hold `DEFAULT_INSTRUCTIONS`: the same text without the items on writes.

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

`describe_model` returns `filters` (each with its `parameters` and `choices`) and `lookups`: the `fields`
`list_objects` filters with `'<field>__<operator>'` (the fields the API shows, minus the sensitive ones, with
their types) and the `operators`. `{"date__gte": "2025-01-01", "date__lt": "2025-02-01"}` lists a month, and a
related field takes the record's ID (`{"client__in": "3,7"}`). A refused filter answers `bad_lookup` with those
fields and operators as `help`. `ordering` takes sortable column names and `id` for the record ID
(`["-id"]`).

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

REST and MCP share one audit trail ([audit](rest-api.md#audit)). Every tool call logs one INFO record to the
`admin_api_mcp.audit` logger with `channel` `MCP` and the tool as `operation`, without `data`. The LogEntry of an
MCP write or delete ends in `Via MCP, token 1a2b3c4d.` (`Via MCP.` for `mcp_serve --user`).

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
  is exactly one of them; otherwise `unique` when exactly one candidate reaches 0.7. For `objects`,
  `unique` also needs every candidate at 0.7 or more to be of one model: an exact client next to an
  invoice whose number starts with the term answers `ambiguous`.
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

An opt-in app that indexes the names `resolve_entities` looks up: one query across all models, with typo
matches. Its engines (`db`, Meilisearch) and its read-only sources over an index the project already runs
(Haystack, modelsearch, Elasticsearch, OpenSearch, Meilisearch) are in the
[search guide](search.md).
