# MCP guide

`AdminMcpSite` serves the admin to AI agents (Claude Code, Claude Desktop, any MCP client) with the
same permissions, validation, change-form hooks and audit trail as the HTML admin. The quick start
and the tool overview are in the [README](../README.md#quick-start); connecting a client step by step
is in [Connect Claude Code](connect-claude-code.md).

## The site

```python
# urls.py, after api_site = AdminApiSite(admin_site=admin.site)
from admin_api.mcp import AdminMcpSite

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
- `list_objects` pages through the first `AdminMcpSite.list_max_rows` records of a query (default
  1000, `None` for no cap). A larger query adds a `hint` pointing at reports, filters and search, and
  a page past the cap answers `invalid_arguments` with the same hint.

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

## Dry runs validate only

A `create_object` / `update_object` dry run checks permissions and the admin's queryset, then runs
the admin's form and inline validation (`get_form`, `_create_formsets`, `is_valid`). It calls no
`save_form`, `save_model`, `save_related` or `log_*`: no signal or side effect runs and nothing is
written. A write view's dry run checks the permissions and the params and does not call the view.
`totals` and values computed on save come with the real write.

Note: an admin with its own `process_changeform` defines `validate_changeform(request, obj, change)`
too, returning a `writes.ChangeformResult`, because a dry run runs that (or the default validation)
and never `process_changeform`.

## Safer writes

- **Totals.** `api_totals = ["value", "quantity"]` on the admin (field names, admin methods or
  model attributes) adds a `totals` entry to the result of `create_object` and `update_object`.
  The saved document is read back first, so values written by signals are included.
- **Require a dry run.** `AdminMcpSite(api_site, require_dry_run=True)` makes `create_object`,
  `update_object`, `run_action` and write views refuse a real write unless it passes the `confirm_token`
  that a valid dry run of the same arguments returned (for `run_action`: its preview). The token works once, within 15 minutes, for the
  same user, API token, model, ID and data, and only while the object's stored row is unchanged.
  When a write depends on state stored elsewhere (a status log, related rows), the admin returns
  it from `get_mcp_confirm_state(self, request, obj)` (plain values such as the last log row's ID;
  `obj` is `None` for a create) and the token is bound to it too.
  Permissions are checked first: a user who may not write gets 403, not 409.
  An admin overrides the site with `mcp_require_dry_run = True | False`.
- **Deletes and actions.** `delete_object` previews (cascades, protected objects) unless
  `confirm=true` and is not gated. `run_action` previews unless `confirm=true`: `action`, `description`,
  `count`, the first 20 `objects` (`id`, `label`; `more` counts the rest), and for `delete_selected` what
  would be deleted. With `require_dry_run` the preview carries a `confirm_token` bound to the user, API
  token, action, `ids` (or `all` and `filters`) and the records the selection holds: a record that joins
  or leaves it voids the token. A failed action leaves the token unspent.

## Audit

The LogEntry of an MCP create or update reads, for example, `Changed Status. Via MCP.`
A write view (`@admin_api.view(writes=True)`) run on one record logs `Ran <view title>.`, without
its parameter values; write views on no single record log nothing.

Every tool call is logged at INFO to the `admin_api.mcp.audit` logger: tool, user pk, token
prefix, IP, model, pk, view, action, pks, `all`, `dry_run`, `confirm` and the outcome (`ok` or the
error code), without `data`.

## Business wording

The default server instructions ask the agent to talk in business language: kinds of records by
their verbose `name`, records by their `label`, "ID" only when needed. The tools answer the same
way: records carry `id` and `label` (REST keeps `pk` and `str`), related records are
`{"id", "label"}`, and messages use verbose names (`"No sales with ID 9."`, `"You may not change
this sales."`, `"This kind of record is not available here."`). The arguments `pk` and `pks` are
still accepted as aliases of `id` and `ids` for one release. A `list_objects` search that finds
nothing returns `searched_fields`, `id_filters` (e.g. `client__id__exact`) and a `hint` to filter
by a resolved ID.

## Per-user instructions

An admin can write instructions for one user in `McpUserInstructions` (app `admin_api`, migration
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
- `AdminMcpSite(api_site, excluded_models=[...])` takes app labels or `app_label.model_name`; the
  default is `auth`, `sessions`, `contenttypes`, `admin` and `admin_api`. The list replaces the
  default.
- The search runs through `AdminMcpSite.get_entity_backend()`. Without the search index below,
  `LiveEntityBackend` runs each admin's own search; it needs no index and works on any database.

## Search index (`admin_api.contrib.search`)

An opt-in app that keeps one row per (object, search field) and per (model, label, language) in a
search engine. `resolve_entities` then finds names across all models in one query, and catches typos
on Postgres. Installing the app switches `resolve_entities` to the index.

```python
INSTALLED_APPS = [..., "admin_api", "admin_api.contrib.search"]
```

```bash
python manage.py migrate                  # the table, and on Postgres pg_trgm with a GIN index
python manage.py search_index ensure      # every deploy, after migrate
```

- Rows come from each MCP-exposed admin (minus `excluded_models`): its `search_fields` and
  `api_search_fields` that are local text or number fields (relation paths, dates and booleans are
  skipped), plus `verbose_name`, `verbose_name_plural` and `model_name` under every `LANGUAGES` code.
  Text is folded on both sides: accents, case, Arabic letter variants and digits, the Arabic article.
- Admin hooks: `get_search_index_fields()` replaces the derived field list, `search_index_code_fields`
  adds fields whose exact match is `exact_code`, `search_aliases = {"en": ["bills"]}` adds model names.
- Saves update rows on commit. `QuerySet.update()`, bulk writes, `loaddata` and deletes are not seen;
  deleted rows never surface because every hit is checked against the admin's `get_queryset(request)`.
  `search_index ensure` refreshes the label rows and rebuilds the models whose index fields, languages
  or engine changed; it exits non-zero on a Postgres database with a `C` or `POSIX` ctype.
  `rebuild_search_index [--model app.Model] [--models-only] [--batch-size 1000]` rebuilds in batches.
  For a bulk load, save inside `with indexing_suspended():` (`admin_api.contrib.search.indexer`) and
  run `rebuild_search_index` afterwards; only saves in that thread or task skip the index.
- The built-in `db` engine works on every database; on Postgres a trigram pass adds `fuzzy` matches
  (confidence `0.6 x word_similarity`, threshold 0.4). Other engines plug in by settings:

```python
ADMIN_API_SEARCH = {
    "DEFAULT_ENGINE": "db",
    "ENGINES": {
        "db": {"BACKEND": "admin_api.contrib.search.engines.db.DatabaseEngine",
               "OPTIONS": {"TRIGRAM_THRESHOLD": 0.4}},
        # "meilisearch": {"BACKEND": "...", "OPTIONS": {...}},
    },
}
```

An engine subclasses `admin_api.contrib.search.engines.base.SearchEngine`: `upsert`, `delete_rows`,
`replace_model_rows`, `prune`, `search` (hits carry an `engine_score` from 0 to 1), and the flag
`scope_pushdown`. Engines without `scope_pushdown` get their hits filtered through the admin's
`get_queryset(request)`.
