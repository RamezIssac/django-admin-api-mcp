# How it is built and validated

The code is written by AI coding agents. The design decisions are Ramez's: each one is recorded as the
current rule in [DESIGN.md](DESIGN.md), and the table at the end of this page names the tests that enforce
it.

Verification has three parts, in this order: real use finds the work, tests with mutation testing pin it, and
proof of work shows it running. CI is the automation that keeps the three in place.

## 1. Real use drives the work

The library runs in a pilot ERP project and in the open-source ecosystem around it:
[django-erp-framework](https://github.com/RamezIssac/django-erp-framework),
[django-slick-reporting](https://github.com/RamezIssac/django-slick-reporting) and
[django-jazzy-tabler](https://github.com/RamezIssac/django-jazzy-tabler). Agents and REST clients work
there through real admins: documents with inline lines, save hooks that post them, custom permissions and
querysets, actions and reports. What that use finds (a missing hook, a wrong error, a slow query, an
awkward tool) becomes the next change, and that change is used back in the project that surfaced it
before it counts as done.

## 2. Each change ships with tests, kept meaningful by mutation testing

A behaviour change ships with the test that pins it; the table below maps each rule to its tests. The suite
runs against the real admin pipeline: an API update runs the admin's own `process_changeform` and save hooks,
query counts are pinned, and the official MCP client drives both transports.

Coverage only says a line ran. Mutation testing checks that a test would fail if the line changed:
[mutmut](https://github.com/boxed/mutmut) mutates the `admin_api_mcp/` lines a pull request changes and lists
each surviving mutant with its `file:line`. A survivor means a missing assertion; the fix is the assertion
([mutation testing](../CONTRIBUTING.md#mutation-testing)).

## 3. Proof of work

A change is done when there is captured evidence of it running: the request and response, the MCP tool
call and its result, the admin page, the before and after numbers. The evidence is collected per piece of
work in a report that names the files changed and what was wrong before. Pull requests carry that evidence
where it applies and makes sense: a changed response or error body, a query count, a screenshot of a
changed page.

## The automation that keeps this in place

- **CI** ([ci.yml](../.github/workflows/ci.yml)), on every pull request and push to `main`: ruff, ruff
  format and [zizmor](https://docs.zizmor.sh); the full suite on Django 4.2, 5.2 and 6.1 with the lowest and
  latest MCP SDK, Django 6.0 with the latest, Python 3.10 to 3.14, django-subadmin and Postgres for the search
  index ([noxfile.py](../noxfile.py)). A weekly run on `main` picks up new releases. Deprecation, resource and
  runtime warnings fail the run.
- **Required to merge**: branch protection on `main` requires the lint job and the six Django x MCP SDK
  test jobs, with the job that lists them.
- **PR reports**, posted as comments and not blocking: the mutation report of the changed lines
  ([mutation.yml](../.github/workflows/mutation.yml)), and the public API names and the wire contract (MCP
  `tools/list` and instructions, REST `openapi.json`, error responses) the PR adds, removes or changes
  ([api-surface.yml](../.github/workflows/api-surface.yml)).
- **Review**: a behaviour change starts as a decision in DESIGN.md, taken by Ramez. Agent-written pull
  requests open with "As Ramez's Agent:"; Ramez reviews them against the decision and merges.
- **Build** (the `build` job in ci.yml): `uv build`, `twine check --strict`, and the wheel installed in a
  clean environment and imported. The release publishes these files.
- **Release** ([release.yml](../.github/workflows/release.yml)): the tagged commit must be on `main`, the tag
  must equal the package version, and `CHANGELOG.md` must have a dated section for it. CI runs again, PyPI
  trusted publishing uploads the built files after Ramez approves the deployment, and a GitHub Release carries
  the changelog section.

## Where each rule is tested

A behaviour change ships with its test. The rule itself is stated once, in the linked DESIGN.md section.

| Rule | Design | Tests |
|---|---|---|
| List query parameters and the lean list response | [§5.1](DESIGN.md#51-list-apichangelist), [§5.2](DESIGN.md#52-response-decision-10-lean--schema) | `tests/test_changelist.py` |
| Object rows by default, `?_shape=columnar` on request, MCP always columnar | [§5.3](DESIGN.md#53-columnar-shape) | `tests/test_changelist.py`, `tests/test_mcp_tools.py` |
| Foreign keys as `{pk, str}`; query count independent of row count | [§5.4](DESIGN.md#54-foreign-keys-and-query-budget-decision-r4) | `tests/test_changelist.py`, `tests/test_detail.py` |
| Sensitive fields redacted in REST, MCP and the search index | [§5.6](DESIGN.md#56-sensitive-fields-010) | `tests/test_sensitive.py` |
| One write pipeline (`process_changeform`) for the HTML admin and the API; reversion | [§6.1](DESIGN.md#61-the-pipeline-refactor-decision-11a-as-built), [§6.2](DESIGN.md#62-request-handling-around-the-pipeline) | `tests/test_writes.py` |
| Inline payload: `pk` updates, `"_delete": true` deletes, no `pk` creates | [§6.3](DESIGN.md#63-inline-payload-decision-12) | `tests/test_writes.py` |
| File uploads as base64 | [rest-api.md](rest-api.md#file-uploads) | `tests/test_files.py` |
| Cost ceilings per call (`max_page_size`, `max_searches`) and the throttle hook | [rest-api.md](rest-api.md#cost-ceilings-and-throttling) | `tests/test_cost_ceilings.py`, `tests/test_mcp_resolve.py` |
| Actions with admin semantics, preview before `confirm` | [§7](DESIGN.md#7-actions-decision-13-as-built) | `tests/test_actions.py` |
| Delete through `get_deleted_objects()`, 409 when protected, delete preview | [§8](DESIGN.md#8-delete-decision-r5) | `tests/test_detail.py` |
| Authenticators; a Bearer request never uses the session; only the token hash stored | [§9](DESIGN.md#9-authentication-decisions-15-r6-r7) | `tests/test_tokens.py` |
| Token scopes only narrow the user's permissions | [§9.3](DESIGN.md#93-token-scopes-milestone-10-as-built) | `tests/test_scopes.py` |
| `request.is_api` from the middleware, system check `admin_api_mcp.E001` | [§13](DESIGN.md#13-request-flags-and-twin-routing) | `tests/test_site.py` |
| Twin routing inside Django's getters; mixin-less admins wrapped at runtime | [§3](DESIGN.md#3-the-api_-convention), [§13](DESIGN.md#13-request-flags-and-twin-routing) | `tests/test_resolver.py` |
| MCP tools and both transports on the official SDK | [§14](DESIGN.md#14-mcp-milestones-915-as-built) | `tests/test_mcp_tools.py`, `tests/test_mcp_http.py`, `tests/test_mcp_stdio.py`, `tests/test_mcp_conformance.py` |
| Write JSON Schema generated from the admin form and inline formsets | [§14.4](DESIGN.md#144-json-schema) | `tests/test_jsonschema.py` |
| Dry runs, confirm token, totals, audit log, history | [§14.7](DESIGN.md#147-write-safety-010a2) | `tests/test_mcp_write_safety.py`, `tests/test_one_flow.py`, `tests/test_history.py` |
| `resolve_entities` scoped by exposure, permissions, scopes and the admin queryset | [§14.9](DESIGN.md#149-resolving-names-010) | `tests/test_mcp_resolve.py` |
| Search index behind `resolve_entities` | [§14.10](DESIGN.md#1410-search-index-admin_api_mcpcontribsearch) | `tests/test_search_*.py` |
| Per-user instructions | [§14.11](DESIGN.md#1411-per-user-instructions-010) | `tests/test_mcp_instructions.py` |
| Nested admins: one path for REST and MCP, every ancestor viewable | [§15](DESIGN.md#15-nested-admins-milestone-17-as-built) | `tests/test_nested.py`, `tests/test_subadmin.py` |
| Custom views declared once with `@admin_api_mcp.view` | [§16](DESIGN.md#16-custom-views-milestone-18-as-built) | `tests/test_custom_views.py` |
