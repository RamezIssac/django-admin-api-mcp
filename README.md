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

- **No new layer to keep in sync.** The API reads the `ModelAdmin` you already have: `list_display`,
  `list_filter`, `search_fields`, fieldsets, inlines, actions and `has_*_permission()`.
- **Writes go through the admin pipeline.** JSON becomes change-form data and runs through the admin
  form, inline formsets, `save_model()`, `save_related()` and the LogEntry, as a save in the HTML admin does.
- **Safe for agents.** Validate-only dry runs, delete and action previews, and an optional confirm token for creates,
  updates, write views, actions and deletes, the same on REST and MCP; per-token scopes, and one audit record per
  MCP tool call.
- **A fixed set of MCP tools.** 11 generic tools, whatever the number of models.

Status: **alpha** (`0.1.0a4`). Import name: `admin_api_mcp`. Written by coding agents; the design decisions are
the author's ([design](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md), [decision index](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DECISIONS.md)).

## Quick start

```bash
pip install --pre django-admin-api-mcp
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

## What the agent gets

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

The REST API has the same operations under `/api/v1/<app>/<model>/`, with session or bearer-token auth,
and takes file uploads as base64:
[REST API reference](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md).
Each MCP tool calls the same service function as its REST endpoint, with the same permission checks, admin
validation, dry run and confirm token: [how the MCP is built on top of the API](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/architecture.md).

## Security model

- **The admin decides.** Every call runs as the token's user, through `has_view/add/change/delete_permission()`
  and the admin's queryset. The agent sees the rows that user sees in the HTML admin.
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
- **Audit.** Writes and deletes record the admin's standard LogEntry; MCP ones are marked "Via MCP.". Every MCP tool
  call logs one INFO record to `admin_api_mcp.mcp.audit`, without the submitted data. REST requests log no such
  record.
- **Field values.** Records show the fields of the admin's fieldsets, or of `api_detail_fields` when set.
  Sensitive fields (`password`, `secret`, `token`, `api_key` and similar) come back as `"[redacted]"` in REST and
  MCP, and cannot be filtered or sorted on. `ADMIN_API_SENSITIVE_FIELDS` replaces the list; `api_sensitive_fields` and
  `api_sensitive_exclude` adjust it per admin ([sensitive fields](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md#sensitive-fields)).

Details: [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md).

## Choosing a library

Four packages put the Django admin behind MCP, each with different trade-offs. The table is from each
project's README as of 2026-11-28, except the lines of code; "No" means the README does not describe it.

| | django-admin-api-mcp | [django-admin-fastmcp](https://github.com/edelvalle/django-admin-fastmcp) | [django-admin-mcp](https://github.com/7tg/django-admin-mcp) | [django-admin-mcp-api](https://github.com/MartinCastroAlvarez/django-admin-mcp-api) |
|---|---|---|---|---|
| Opt-in | Every admin on the site; `mcp_enabled = False` hides one | Every admin; allowlist and denylist settings | Mixin plus `mcp_expose = True` per admin | Every admin |
| MCP tools | 11 generic | 11 generic | 12 per model, plus `find_models` | 18 generic |
| REST API from the same admins | Yes | No | No | Yes, with django-admin-rest-api |
| Auth | Bearer tokens with per-token scopes; OAuth documented with django-oauth-toolkit | OAuth built in (login and consent in the admin) | Tokens with their own permissions and groups | Django session |
| Dry run of create and update | Yes, optional confirm token | No | No | No |
| Delete preview | Yes | Yes | No | Yes |
| Name lookup | `resolve_entities`, across models | Autocomplete | Autocomplete per model | Autocomplete |
| Custom views as tools | `@admin_api_mcp.view` | `@mcp_tool` | No | Panels |
| Nested admins (django-subadmin) | Yes | No | No | No |
| Change history tool | Yes | Yes | Yes | Yes |
| File uploads | Yes, base64 | No | Yes | No |
| Bulk writes | No | No | Yes | Yes |
| MCP implementation | Official Python SDK | FastMCP | Own JSON-RPC | Own JSON-RPC |
| Transports | Streamable HTTP, stdio | Streamable HTTP | HTTP, stdio | HTTP |
| Django | 4.2, 5.2, 6.1 | 5.2 to 6.1 | 3.2 to 6.0 | 5.0 to 6.0 |
| Lines of code (Python, tests excluded) | 5,623 (0.1.0a4) | 2,196 (0.5.0) | 4,496 (0.12.0) | 1,477 (1.5.0) |

Lines of code: measured on 2026-11-29 (django-admin-api-mcp on 2026-11-30) with [cloc](https://github.com/AlDanial/cloc) 2.12 on the import
package of each project's latest wheel on PyPI (version in brackets), Python only, the `code` column (blank
lines, comments and docstrings not counted), test files excluded. The django-admin-api-mcp column counts a
wheel built from `main` (`uv build --wheel`). To refresh a column:

```bash
pip download --no-deps --pre --only-binary :all: -d wheels django-admin-fastmcp
unzip -q wheels/django_admin_fastmcp-*.whl -d src
cloc --include-lang=Python --exclude-dir=tests,test --not-match-f='^test_|_test\.py$' src/django_admin_fastmcp
```

## How this library is verified

The code is written by AI coding agents. The design decisions are taken by the author: each one is in
[docs/DESIGN.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md) with the options it rejected, and
[docs/DECISIONS.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DECISIONS.md) maps it to the tests that enforce it.
All of the checks below are in this repository.

**On every pull request and every push to `main`**
([ci.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/ci.yml)):

- `ruff check`, `ruff format --check` and [zizmor](https://docs.zizmor.sh) on the workflows, at the versions
  pinned in the `lint` dependency group.
- The full test suite on Django 4.2, 5.2 and 6.1, each with the lowest and the latest allowed MCP SDK, on
  Python 3.10, 3.12 and 3.13, with django-subadmin on 5.2 and 6.1; one more job runs Python 3.11, and one
  runs the search index on Postgres
  ([noxfile.py](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/noxfile.py)).
- Inside that suite: deprecation, resource and runtime warnings fail the run; the query counts of the REST and
  MCP list and detail paths, `list_models`, `describe_model` and MCP writes are pinned; on an API update, the
  admin's own `process_changeform` replaces the default pipeline, and `save_form`, `save_model`,
  `save_related` and `construct_change_message` get the request, form, formsets and `change=True`; the official MCP client drives the real transports (a live HTTP
  server and a `mcp_serve` subprocess) in both protocol versions
  ([test_mcp_conformance.py](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/tests/test_mcp_conformance.py)).

**Required to merge.** Branch protection on `main` requires the lint job and the six Django x MCP SDK test
jobs (with the job that lists them) to pass.

**On every pull request, as reports** (they do not fail the PR), each posted as one PR comment:

- Mutation testing of the changed lines: [mutmut](https://github.com/boxed/mutmut) mutates the `admin_api_mcp/`
  lines the PR changed and lists each surviving mutant with its `file:line`, next to the coverage of those lines
  ([mutation.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/mutation.yml)).
- Public API changes: every public name the PR adds, removes or changes, with its signature
  ([api-surface.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/api-surface.yml)).

**Design and review.** A behaviour change starts as a numbered decision in DESIGN.md, taken by the author
before an agent writes the code. Pull requests written by an agent open with "As Ramez's Agent:" and list
what was checked; the author reviews them against the decision and merges.

**On release** ([release.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/release.yml)):
the tag must equal the package version, the full CI runs again, and the package is published with PyPI trusted
publishing (no stored token) after the author approves the deployment.

## Shaping the API from the admin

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

## Documentation

- [Connect Claude Code](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/connect-claude-code.md)
- [REST API reference](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md): endpoints, writes, file uploads, authentication
- [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md): site options, audit, business wording, per-user instructions, name resolution, search index
- [How confirmation works](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/confirmation.md): dry runs, the confirm token, delete and action previews, REST vs MCP
- [How the MCP is built on top of the API](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/architecture.md): layers, what each tool calls, where permissions and validation run
- [OAuth in front of the MCP endpoint](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/oauth.md)
- [Custom views](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/custom-views.md)
- [Nested admins](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/nested-admins.md)
- [Design](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md) and
  [decision index](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DECISIONS.md)
- [Changelog](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CHANGELOG.md),
  [Releasing](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/RELEASING.md),
  [Contributing](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CONTRIBUTING.md)

## Development

```bash
uv sync
uv run pytest                  # -m "not conformance" skips the live-server and subprocess tests
uvx nox                        # lint and the Django x MCP SDK matrix
uvx nox -s "tests(django=6.1, mcp=latest)"
```

Mutation testing of a branch's changed lines:
[CONTRIBUTING.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/CONTRIBUTING.md#mutation-testing).

## License

MIT. See [LICENSE](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/LICENSE).
