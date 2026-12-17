# django-admin-api-mcp

<!-- mcp-name: io.github.RamezIssac/django-admin-api-mcp -->

[![PyPI](https://img.shields.io/pypi/v/django-admin-api-mcp)](https://pypi.org/project/django-admin-api-mcp/)
[![Python](https://img.shields.io/pypi/pyversions/django-admin-api-mcp)](https://pypi.org/project/django-admin-api-mcp/)
[![Django](https://img.shields.io/pypi/frameworkversions/django/django-admin-api-mcp)](https://pypi.org/project/django-admin-api-mcp/)
[![CI](https://github.com/RamezIssac/django-admin-api-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RamezIssac/django-admin-api-mcp/actions/workflows/ci.yml)
[![MCP](https://img.shields.io/badge/MCP-2025--11--25%20%7C%202026--07--28-6E56CF)](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/tests/test_mcp_conformance.py)
[![License: MIT](https://img.shields.io/pypi/l/django-admin-api-mcp)](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/LICENSE)

Your Django `ModelAdmin`s, as a REST API and an [MCP](https://modelcontextprotocol.io) server for AI
agents (Claude Code, Claude Desktop, any MCP client). The agent works with the admin's own permissions,
forms, validation, actions and audit log.

Version: `0.1.0`. Import name: `admin_api_mcp`. From the author: [a message from the author](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/message-from-the-author.md);
why it exists: [motivation](#why-this-exists);
how it is checked: [validation](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/validation.md); what comes next: [roadmap](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/roadmap.md).

## Quick start

```bash
pip install django-admin-api-mcp
```

```python
# settings.py
INSTALLED_APPS += ["admin_api_mcp"]
MIDDLEWARE += ["admin_api_mcp.middleware.ApiRequestMiddleware"]
```

```python
# urls.py
from django.contrib import admin
from django.urls import path

from admin_api_mcp import AdminApiSite
from admin_api_mcp.mcp import AdminMcpSite

api_site = AdminApiSite(admin_site=admin.site)
mcp_site = AdminMcpSite(api_site)  # AdminMcpSite(api_site, read_only=True) for reads only

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", api_site.urls),  # REST: /api/v1/
    path("mcp/", mcp_site.urls),  # MCP: Streamable HTTP
]
```

```bash
python manage.py migrate
python manage.py create_api_token alice --kind mcp --name claude --scope 'shop.*:view'
claude mcp add --transport http shop http://localhost:8000/mcp/ --header "Authorization: Bearer aapi_…"
```

Then ask the agent: "Which orders from last week are still unpaid?" Local stdio works too:
`claude mcp add shop -e ADMIN_API_TOKEN=aapi_… -- python manage.py mcp_serve`.
Step by step, with `.mcp.json` and troubleshooting:
[Connect Claude Code](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/connect-claude-code.md).

Note: install `django-admin-api-mcp` and not `django-admin-api`, because
`django-admin-api` on PyPI is an older, unrelated project (import name `admin_api`).

Upgrading from 0.1.0a3 or earlier: the package and app labels are now `admin_api_mcp`, and
`manage.py migrate_from_admin_api` copies an existing database's data to them (steps in the
[CHANGELOG](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CHANGELOG.md)).

## How to use it

### From Claude Code and other MCP clients

Claude Code connects over HTTP or stdio as in the quick start. Claude Desktop and other MCP clients use the
same URL and `Authorization: Bearer` header, or start `python manage.py mcp_serve` with `ADMIN_API_TOKEN` in
their environment: [other clients](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/connect-claude-code.md#other-clients). Read-only sites, hidden
tools, business wording and per-user instructions are in the [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md).

### What the agent gets

| MCP tool | Does |
|---|---|
| `list_models` | The models this user may use, with what they may do on each (`can`), its actions and custom views |
| `describe_model` | Columns, filters with their parameters, search, ordering, actions, custom views, JSON Schema for create and update |
| `list_objects` | The admin changelist: admin filters, search, ordering, paging; columns from `list_display`, related records with their label |
| `resolve_entities` | Names the user typed ("ahmed", "invoices") turned into record IDs and models, through each admin's own search |
| `get_object` | One record: fieldsets and inlines |
| `get_history` | Who changed one record, when and how: the admin's history page |
| `create_object`, `update_object` | Through the admin form and inline formsets; `dry_run=true` runs the admin's validation and saves nothing |
| `delete_object` | A preview of what would be deleted; deletes only with `confirm=true` |
| `run_action` | A registered admin action on selected records, or on everything a filter matches; a preview (what it does, how many records, which) unless `confirm=true` |
| `run_view` | A custom admin view (a report, a statement, "post this invoice"), plus one tool per view published with `mcp_tool=` |

`resolve_entities` runs each admin's own search by default. Add `admin_api_mcp.contrib.search` to `INSTALLED_APPS`
for an index: one query across all models, with typo matches, on the `db` engine or Meilisearch
(`pip install 'django-admin-api-mcp[meilisearch]'`). An index the project already runs (Haystack, modelsearch,
Elasticsearch, OpenSearch, Meilisearch) can answer for its models, read only; every candidate is checked against
the admin's `get_queryset(request)` and its allowed fields:
[search guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/search.md).

### Over REST

```bash
python manage.py create_api_token bob --name reports --scope 'blog.post:view'
curl -H "Authorization: Bearer aapi_…" "http://localhost:8000/api/v1/blog/post/?q=john+doe"
```

The REST API has the same operations under `/api/v1/<app>/<model>/`, with session or bearer-token auth,
and takes file uploads as base64:
[REST API reference](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md).
`/api/v1/openapi.json` is its OpenAPI 3.1 document for the signed-in user, and `/api/v1/docs/` shows it in Swagger UI.
Each MCP tool calls the same service function as its REST endpoint, with the same permission checks, admin
validation, dry run and confirm token: [how the MCP is built on top of the API](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/architecture.md).

### Shaping the API from the admin

The same `ModelAdmin` drives the HTML admin and the API. Where the API should differ, add an `api_` twin:

```python
class SalesAdmin(admin_api_mcp.ApiAdminMixin, admin.ModelAdmin):
    list_display = ["slug", "client", "get_stats_icon", "value"]
    api_list_display = ["slug", "client", "value"]  # attribute twin
    mcp_description = "Sales invoices. Totals include tax."  # context for the agent

    def get_api_queryset(self, request):  # method twin
        return super().get_queryset(request).select_related("client")
```

Lookup order: `get_api_X(request)`, then `api_X`, then `get_X(request)`, then `X`; the hooks with twins are
listed in [DESIGN.md §3](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md#3-the-api_-convention).
Hooks can branch on `request.is_api`, `request.is_mcp` and `request.is_dry_run`. The mixin is optional:
admins without it are wrapped at runtime.

A custom admin page (a statement, "post this invoice") becomes a REST endpoint and an MCP tool when its
computing part moves into a method decorated with `@admin_api_mcp.view`:
[custom views](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/custom-views.md).
Admins nested with django-subadmin work with no configuration:
[nested admins](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/nested-admins.md).

## Security model

- **The admin decides.** Every call runs as the token's user, through `has_view/add/change/delete_permission()`
  and the admin's queryset. The agent sees the rows that user sees in the HTML admin.
- **Exposed models.** Every registered admin is exposed by default. `ADMIN_API_MODELS = {"exclude": ["auth"],
  "include": ["auth.user"]}` narrows REST and MCP alike (include wins), and `api_enabled = False` hides one admin
  ([exposed models](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md#exposed-models)).
  MCP also leaves out `auth`, `sessions`, `contenttypes`, `admin` and `admin_api_mcp` unless `AdminMcpSite(models=...)`
  lists them ([MCP models](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md#mcp-models)).
- **Tokens.** `aapi_<prefix>_<secret>`, created in the admin or with `manage.py create_api_token`. Only a hash
  is stored. Tokens can expire, and scopes (`--scope 'shop.order:view'`, `*` allowed) narrow a token below its
  user's permissions; a scope never adds a permission.
- **MCP over HTTP takes bearer tokens only.** Session cookies are refused there and a browser `Origin` is
  checked. OAuth sign-in can be added in front with django-oauth-toolkit
  ([guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/oauth.md)).
  `ADMIN_API_MCP_ENABLED = False` turns MCP off.
- **Writes.** Dry runs, previews and the single-use `confirm_token` of `AdminApiSite(require_dry_run=True)`, which
  holds on REST and MCP alike, for any token kind:
  [how confirmation works](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/confirmation.md).
- **Audit.** Writes and deletes record the admin's standard LogEntry, marked with the channel and token prefix
  ("Via API, token 1a2b3c4d.", "Via MCP, token 1a2b3c4d."). Every REST request and MCP tool call logs one INFO record
  to `admin_api_mcp.audit`, without the submitted data
  ([audit](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md#audit)).
- **Field values.** Records show the fields of the admin's fieldsets, or of `api_detail_fields` when set.
  Sensitive fields (`password`, `secret`, `token`, `api_key` and similar) come back as `"[redacted]"` in REST and
  MCP, and cannot be filtered or sorted on. `ADMIN_API_SENSITIVE_FIELDS` replaces the list; `api_sensitive_fields` and
  `api_sensitive_exclude` adjust it per admin ([sensitive fields](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md#sensitive-fields)).

Details: [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md). The
[threat model](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/threat-model.md) covers prompt
injection, what a confirm token proves and what scopes cover. Report vulnerabilities as described in
[SECURITY.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/SECURITY.md).

## Why this exists

The package grew out of [django-erp-framework](https://github.com/RamezIssac/django-erp-framework) and an ERP
built on it. In both, the business rules live in the `ModelAdmin`s: the change form validates a document
with its lines, the save hooks post it, and the admin's permissions and querysets decide who sees which rows.
Ramez Issac wanted agents and REST clients to work through those same rules, with one `ModelAdmin` driving the
HTML admin, the REST API and the MCP server, and no serializers or second admin class to keep in sync.

- **No new layer to keep in sync.** The API reads the `ModelAdmin` you already have: `list_display`,
  `list_filter`, `search_fields`, fieldsets, inlines, actions and `has_*_permission()`.
- **Writes go through the admin pipeline.** JSON becomes change-form data and runs through the admin
  form, inline formsets, `save_model()`, `save_related()` and the LogEntry, as a save in the HTML admin does.
- **Safe for agents.** Validate-only dry runs, delete and action previews, and an optional confirm token for creates,
  updates, write views, actions and deletes, the same on REST and MCP; per-token scopes, and one audit record per
  REST request and MCP tool call.
- **A fixed set of MCP tools.** 11 generic tools, whatever the number of models.

How the other packages that put the Django admin behind MCP compare: [choosing a library](#choosing-a-library).

## Choosing a library

Six packages put the Django admin behind MCP, each with different trade-offs. Each column is read from the
source of the project's latest release on PyPI (version in the last row), django-admin-api-mcp from `main`, on
2026-12-14; "No" means that source has no such feature.

| | django-admin-api-mcp | [django-admin-fastmcp](https://github.com/edelvalle/django-admin-fastmcp) | [django-admin-mcp](https://github.com/7tg/django-admin-mcp) | [django-admin-mcp-api](https://github.com/MartinCastroAlvarez/django-admin-mcp-api) | [django-admin-oauth-mcp](https://github.com/Tirzono/django-admin-oauth-mcp) | [django-xprez-mcp](https://github.com/s-cape/django_xprez_mcp) |
|---|---|---|---|---|---|---|
| Opt-in | Every admin on the site; `ADMIN_API_MODELS` include and exclude lists, narrowed for MCP by `AdminMcpSite(models=...)` (Django's own apps out by default); `mcp_enabled = False` hides one | Every admin; allowlist and denylist settings | Mixin plus `mcp_expose = True` per admin | Every admin | Every admin; each connection is granted read, change or delete per admin section | `register_admin()` for a whole site, or one provider per admin; reads only until writes are listed |
| MCP tools | 11 generic | 11 generic | 12 per model, plus `find_models` | 18 generic | 13 generic, 2 of them for django-guardian object permissions | 11 generic, or tools per model |
| REST API from the same admins | Yes | No | No | Yes, with django-admin-rest-api | No | No |
| Auth | Bearer tokens with per-token scopes; OAuth documented with django-oauth-toolkit | OAuth built in (login and consent in the admin) | Tokens with their own permissions and groups | Django session | OAuth built in (django-oauth-toolkit, consent page) | OAuth built in, or bearer tokens |
| Dry run of create and update | Yes, optional confirm token | No | No | No | No | No |
| Delete preview | Yes | Yes | No | Yes | Yes | No |
| Name lookup: what a typed name turns into | `resolve_entities`: up to 20 names per call, matched against records of every model the user may see and against model names | `autocomplete` on one relation field: up to 20 pk and label pairs from the related admin's search | `autocomplete_<model>`: up to `limit` (default 10) id and text pairs from the admin's search, else `icontains` on up to 3 text fields | `admin.autocomplete` on one model: 20 id and label pairs per page from the admin's search | `search` in `query_records` on one model: a page of records from the admin's search | `query` in `records_search` on one model: a page of records from the admin's search |
| Several matches or none | Each name answers `unique`, `ambiguous` or `none`, with each candidate's match type and confidence; the server instructions tell the agent to ask the user on `ambiguous` and `none` ([resolving names](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md#resolving-names)) | The matches, no match status; an empty list for none | The matches and their `count`, no match status; `count: 0` for none | The matches and `has_more`, no match status; an empty list for none; a 400 error when the admin has no `search_fields` | The records with `total` and `more`, no match status; `total: 0` for none; an error when the admin has no search fields | The records with `count` and a cursor, no match status; `count: 0` for none; an error when the admin has no search fields |
| Custom views as tools | `@admin_api_mcp.view` | `@mcp_tool` | No | Panels | No | `@mcp.tool` functions and providers |
| Nested admins (django-subadmin) | Yes | No | No | No | No | No |
| Change history tool | Yes | Yes | Yes | Yes | No | No |
| File uploads | Yes, base64 | No | Yes | REST only (multipart) | Yes, base64 or data URL | Yes, one-time upload URLs |
| Bulk writes | No | No | Yes | Yes | No | No |
| MCP implementation | Official Python SDK | FastMCP | Own JSON-RPC | Own JSON-RPC | Own JSON-RPC on `mcp-types` | Own JSON-RPC |
| Transports | Streamable HTTP, stdio | Streamable HTTP | HTTP, stdio | HTTP | HTTP | HTTP |
| Django (PyPI classifiers) | 4.2, 5.2, 6.0, 6.1 | 5.2 to 6.1 | 3.2 to 6.0 | 4.2 to 6.0 | 5.2 to 6.1 | 4.1, 4.2, 5.2 |
| Lines of code (Python, tests excluded) | 5,947 (main) | 2,208 (0.6.0) | 4,496 (0.12.0) | 1,477 (1.5.0) | 2,641 (0.2.0) | 7,306 (0.9.2) |

Lines of code: measured on 2026-12-14 with [cloc](https://github.com/AlDanial/cloc) 2.12 on the import
package of each project's latest wheel on PyPI (version in brackets), Python only, the `code` column (blank
lines, comments and docstrings not counted), test files excluded. The django-admin-api-mcp column counts a
wheel built from `main` (`uv build --wheel`). django-admin-mcp-api counts the MCP adapter alone
(django-admin-rest-api 1.8.1: 4,765); django-xprez-mcp counts its whole package, of which the admin provider is one
part. To refresh a column:

```bash
pip download --no-deps --pre --only-binary :all: -d wheels django-admin-fastmcp
unzip -q wheels/django_admin_fastmcp-*.whl -d src
cloc --include-lang=Python --exclude-dir=tests,test --not-match-f='^test_|_test\.py$' src/django_admin_fastmcp
```

## How it is built and validated

The code is written by AI coding agents; the design decisions are Ramez's, each one recorded as the current
rule in [DESIGN.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md). Verification has three parts:

1. **Real use drives the work.** The library runs in a pilot ERP project and the open-source ecosystem around
   it (django-erp-framework, django-slick-reporting, django-jazzy-tabler). What that use finds becomes the
   next change, and the change is used back there before it counts as done.
2. **Each change ships with tests, kept meaningful by mutation testing.** mutmut mutates the lines a pull
   request changes and reports every mutant the tests miss.
3. **Proof of work.** A change is done when there is captured evidence of it running; pull requests show
   that evidence where it applies.

CI, the checks required to merge and the release workflow keep these in place. Details and the rule-to-test
map: [validation](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/validation.md).

## Roadmap

More tests and stress tests, TOON output for MCP list results, a review against agent-ergonomics ideas, and
smaller candidates: [roadmap](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/roadmap.md).

## Documentation

- [A message from the author](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/message-from-the-author.md): the author's recorded intro, transcribed and lightly edited
- [Connect Claude Code](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/connect-claude-code.md)
- [REST API reference](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md): endpoints, writes, file uploads, authentication
- [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md): site options, audit, business wording, per-user instructions, name resolution
- [Search index and sources](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/search.md): the `db` and Meilisearch engines, sources over Haystack, modelsearch, Elasticsearch, OpenSearch and Meilisearch, settings and checks
- [How confirmation works](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/confirmation.md): dry runs, the confirm token, delete and action previews, REST vs MCP
- [How the MCP is built on top of the API](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/architecture.md): layers, what each tool calls, where permissions and validation run
- [Threat model](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/threat-model.md): prompt injection, what a confirm token proves, what token scopes cover
- [OAuth in front of the MCP endpoint](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/oauth.md)
- [Custom views](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/custom-views.md)
- [Nested admins](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/nested-admins.md)
- [Design](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md): principles, the `api_` convention, read and write sides, MCP layers
- [Validation](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/validation.md): real use, tests and mutation testing, proof of work, the CI that keeps them, where each rule is tested
- [Roadmap](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/roadmap.md)
- [Changelog](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CHANGELOG.md),
  [Releasing](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/RELEASING.md),
  [Contributing](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CONTRIBUTING.md),
  [Security policy](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/SECURITY.md)

## Development

```bash
uv sync
uv run pytest                  # -m "not conformance" skips the live-server and subprocess tests
uvx nox                        # lint and the Django x MCP SDK matrix
uvx nox -s "tests(django=6.1, mcp=latest)"
```

Coverage, mutation testing and the public API of a branch's changed lines:
[CONTRIBUTING.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CONTRIBUTING.md#pr-report).

## License

MIT. See [LICENSE](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/LICENSE).
