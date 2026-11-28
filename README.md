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
- **Safe for agents.** Validate-only dry runs, an optional confirm token for creates, updates and write views, a delete
  preview, per-token scopes, and one audit record per tool call.
- **A fixed set of MCP tools.** 11 generic tools, whatever the number of models.

Status: **alpha** (`0.1.0a4`). Import name: `admin_api`.

## Quick start

```bash
pip install --pre django-admin-api-mcp
```

```python
# settings.py
INSTALLED_APPS += ["admin_api"]
MIDDLEWARE += ["admin_api.middleware.ApiRequestMiddleware"]
```

```python
# urls.py
from django.contrib import admin
from django.urls import path

from admin_api import AdminApiSite
from admin_api.mcp import AdminMcpSite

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

Note: install `django-admin-api-mcp` and not `django-admin-api`, because the older, unrelated
`django-admin-api` package on PyPI uses the same `admin_api` import name.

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
- **Writes.** A dry run validates and saves nothing. `AdminMcpSite(api_site, require_dry_run=True)` refuses a
  real write without the single-use `confirm_token` of a dry run of the same write. `delete_object` and
  `run_action` preview unless `confirm=true`; with `require_dry_run`, an action runs only with the
  `confirm_token` of its preview, bound to the same selection.
- **Audit.** Writes record the admin's standard LogEntry, marked "Via MCP.". Every tool call logs one INFO record
  to `admin_api.mcp.audit`, without the submitted data.
- **Field values.** Records show the fields of the admin's fieldsets, or of `api_detail_fields` when set.
  Sensitive fields (`password`, `secret`, `token`, `api_key` and similar) come back as `"[redacted]"` in REST and
  MCP, and cannot be filtered on. `ADMIN_API_SENSITIVE_FIELDS` replaces the list; `api_sensitive_fields` and
  `api_sensitive_exclude` adjust it per admin ([sensitive fields](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md#sensitive-fields)).

Details: [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md).

## Choosing a library

Four packages put the Django admin behind MCP, each with different trade-offs. The table is from each
project's README as of 2026-11-28; "No" means the README does not describe it.

| | django-admin-api-mcp | [django-admin-mcp](https://github.com/7tg/django-admin-mcp) | [django-admin-fastmcp](https://github.com/edelvalle/django-admin-fastmcp) | [django-admin-mcp-api](https://github.com/MartinCastroAlvarez/django-admin-mcp-api) |
|---|---|---|---|---|
| Opt-in | Every admin on the site; `mcp_enabled = False` hides one | Mixin plus `mcp_expose = True` per admin | Every admin; allowlist and denylist settings | Every admin |
| MCP tools | 11 generic | 12 per model, plus `find_models` | 11 generic | 18 generic |
| REST API from the same admins | Yes | No | No | Yes, with django-admin-rest-api |
| Auth | Bearer tokens with per-token scopes; OAuth documented with django-oauth-toolkit | Tokens with their own permissions and groups | OAuth built in (login and consent in the admin) | Django session |
| Dry run of create and update | Yes, optional confirm token | No | No | No |
| Delete preview | Yes | No | Yes | Yes |
| Name lookup | `resolve_entities`, across models | Autocomplete per model | Autocomplete | Autocomplete |
| Custom views as tools | `@admin_api.view` | No | `@mcp_tool` | Panels |
| Nested admins (django-subadmin) | Yes | No | No | No |
| Change history tool | Yes | Yes | Yes | Yes |
| File uploads | Yes, base64 | Yes | No | No |
| Bulk writes | No | Yes | No | Yes |
| MCP implementation | Official Python SDK | Own JSON-RPC | FastMCP | Own JSON-RPC |
| Transports | Streamable HTTP, stdio | HTTP, stdio | Streamable HTTP | HTTP |
| Django | 4.2, 5.2, 6.1 | 3.2 to 6.0 | 5.2 to 6.1 | 5.0 to 6.0 |

## How this library is verified

Most of the code is written by AI coding agents, working to a design and to checks the maintainer sets.
All of the checks below are in this repository.

**On every pull request and every push to `main`**
([ci.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/ci.yml)):

- `ruff check` and `ruff format --check`.
- The full test suite on Django 4.2, 5.2 and 6.1, each with the lowest and the latest allowed MCP SDK, on
  Python 3.10, 3.12 and 3.13, with django-subadmin on 5.2 and 6.1; one more job runs Python 3.11, and one
  runs the search index on Postgres
  ([noxfile.py](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/noxfile.py)).
- Inside that suite: deprecation and resource warnings fail the run; the query counts of the REST and MCP list
  and detail paths are pinned; writes are compared against the HTML admin; the official MCP client drives
  the real transports (a live HTTP server and a `mcp_serve` subprocess) in both protocol versions
  ([test_mcp_conformance.py](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/tests/test_mcp_conformance.py)).

**Required to merge.** Branch protection on `main` requires the lint job and the six Django x MCP SDK test
jobs (with the job that lists them) to pass.

**On every pull request, as reports** (they do not fail the PR), each posted as one PR comment:

- Mutation testing of the changed lines: [mutmut](https://github.com/boxed/mutmut) mutates the `admin_api/`
  lines the PR changed and lists each surviving mutant with its `file:line`
  ([mutation.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/mutation.yml)).
- Public API changes: every public name the PR adds, removes or changes, with its signature
  ([api-surface.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/api-surface.yml)).

**Design and review.** A behaviour change starts as a numbered decision in
[docs/DESIGN.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DESIGN.md), with the
options it rejected. [docs/DECISIONS.md](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/DECISIONS.md)
maps each decision to the tests that enforce it. Pull requests written by an agent open with
"As Ramez's Agent:" and list what was checked; the maintainer reviews them against the decision and merges.

**On release** ([release.yml](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/.github/workflows/release.yml)):
the tag must equal the package version, the full CI runs again, and the package is published with PyPI trusted
publishing (no stored token) after the maintainer approves the deployment.

## Shaping the API from the admin

The same `ModelAdmin` drives the HTML admin and the API. Where the API should differ, add an `api_` twin:

```python
class SalesAdmin(admin_api.ApiAdminMixin, admin.ModelAdmin):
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
computing part moves into a method decorated with `@admin_api.view`:
[custom views](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/custom-views.md).
Admins nested with django-subadmin work with no configuration:
[nested admins](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/nested-admins.md).

## Documentation

- [Connect Claude Code](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/connect-claude-code.md)
- [REST API reference](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/rest-api.md): endpoints, writes, file uploads, authentication
- [MCP guide](https://github.com/RamezIssac/django-admin-api-mcp/blob/main/docs/mcp.md): site options, dry runs, safer writes, audit, name resolution, search index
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
