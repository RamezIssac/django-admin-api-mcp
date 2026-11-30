# How it is built and validated

The code is written by AI coding agents. The design decisions are Ramez's: each one is recorded as the
current rule in [DESIGN.md](DESIGN.md), and the table at the end of this page names the tests that enforce
it. All of the checks below are in this repository.

## On every pull request and every push to `main`

[ci.yml](../.github/workflows/ci.yml):

- `ruff check`, `ruff format --check` and [zizmor](https://docs.zizmor.sh) on the workflows, at the versions
  pinned in the `lint` dependency group.
- The full test suite on Django 4.2, 5.2 and 6.1, each with the lowest and the latest allowed MCP SDK, on
  Python 3.10, 3.12 and 3.13, with django-subadmin on 5.2 and 6.1; one more job runs Python 3.11, and one
  runs the search index on Postgres ([noxfile.py](../noxfile.py)).
- Inside that suite: deprecation, resource and runtime warnings fail the run; the query counts of the REST and
  MCP list and detail paths, `list_models`, `describe_model` and MCP writes are pinned; on an API update, the
  admin's own `process_changeform` replaces the default pipeline, and `save_form`, `save_model`,
  `save_related` and `construct_change_message` get the request, form, formsets and `change=True`; the
  official MCP client drives the real transports (a live HTTP server and a `mcp_serve` subprocess) in both
  protocol versions ([test_mcp_conformance.py](../tests/test_mcp_conformance.py)).

## Required to merge

Branch protection on `main` requires the lint job and the six Django x MCP SDK test jobs (with the job that
lists them) to pass.

## On every pull request, as reports

These do not fail the PR. Each is posted as one PR comment.

- Mutation testing of the changed lines: [mutmut](https://github.com/boxed/mutmut) mutates the `admin_api_mcp/`
  lines the PR changed and lists each surviving mutant with its `file:line`, next to the coverage of those lines
  ([mutation.yml](../.github/workflows/mutation.yml)).
- Public API changes: every public name the PR adds, removes or changes, with its signature
  ([api-surface.yml](../.github/workflows/api-surface.yml)).

## Design and review

A behaviour change starts as a decision in DESIGN.md, taken by Ramez before an agent writes the code. Pull
requests written by an agent open with "As Ramez's Agent:" and list what was checked; Ramez reviews them
against the decision and merges.

## On release

[release.yml](../.github/workflows/release.yml): the tag must equal the package version, the full CI runs
again, and the package is published with PyPI trusted publishing (no stored token) after Ramez approves the
deployment.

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
