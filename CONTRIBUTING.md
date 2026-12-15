# Contributing

Setup, tests and the nox matrix are in the README's [Development](README.md#development) section.

## Mutation testing

The `mutation` workflow (`.github/workflows/mutation.yml`, pull requests only) runs
[mutmut](https://github.com/boxed/mutmut) on the `admin_api_mcp/` lines the PR changed and measures their coverage
(the suite under coverage.py). It posts the mutant counts, the changed-lines coverage, up to 40 survivors (`file:line`,
original and mutant) and the changed lines no test runs to the job summary and a PR comment. It is a report: survivors and uncovered lines do not fail the PR. Run the same check locally:

```bash
# BASE: the branch the PR targets; the sources group, tests.settings_sources and MEILI_URL add the search source tests
MEILI_URL=http://127.0.0.1:7700 DJANGO_SETTINGS_MODULE=tests.settings_sources \
  uv run --extra meilisearch --group sources --with mutmut==3.8.1 python scripts/mutate_changed.py origin/main
```

The report prints at the end and stays in `mutants/comment.md`. `uv run --with mutmut==3.8.1 mutmut browse` opens the
results. A survivor means the tests ran the line and asserted nothing that caught the change: add the assertion.

An equivalent mutant (the change cannot alter behaviour) is marked on its line with a reason after a comma:

```python
chunk = rows[:limit]  # pragma: no mutate, a larger slice is cut again by the caller
```

Note: put a comma after `no mutate`, not a colon or a space, because mutmut reads a first word `block`, `start` or `end`
as a pragma mode.

Note: delete `mutants/` after weakening a test, not only after changing source, because mutmut keeps a cached kill until
the function under test changes. Survivors are always re-tested.

## Deprecations

A renamed setting, argument, attribute, logger or MCP tool argument keeps its old name working through the first
minor release that warns about it and the next one; the minor release after that removes it (warned in 0.3.0, gone
in 0.5.0).

- Python names: the old name emits a `DeprecationWarning` that names the new name and the removal release
  (`admin_api_mcp.deprecation.warn_renamed`), pointing at the caller's line.
- MCP tool arguments: the input schema describes the old argument as a deprecated alias with its removal release,
  and each call that uses it logs a warning on the `admin_api_mcp.mcp` logger (`admin_api_mcp.deprecation.renamed`).
- The CHANGELOG lists the rename under "Deprecated" with its removal release, and the removing release lists it
  under "Breaking changes".
- A test calls the old name, asserts the warning, and asserts it does what the new name does.

Note: keep the old name working with its warning until the removal release, not remove it in the release that
renames it, because projects upgrade one release at a time and read the warnings on the way.

## Public API changes

The `API surface` workflow (`.github/workflows/api-surface.yml`, pull requests only) lists the public names of
`admin_api_mcp` the PR adds, removes or changes: modules, classes, functions, methods and module-level constants, each with
its kind (`constant (dict)`, `method`, ...) and signature. Public means not underscore-prefixed and outside `tests` and
`migrations`, and a module's `__all__` wins where present. It is a report: it fails only when the tool itself fails.
Run the same check locally:

```bash
uv run scripts/api_surface.py origin/main   # BASE: the branch the PR targets; griffe is pinned in the script header
```

The report prints and stays in `api-surface/comment.md`.

The same workflow appends a "Wire contract" section: what the PR changes in the test app's MCP `initialize` result
(instructions, capabilities) and `tools/list` (names, input and output schemas, annotations), the REST
`openapi.json` and a fixed list of error responses (REST and MCP, status, headers and body). It snapshots the merge
base and the working tree in their own interpreter and lists the tools, OpenAPI operations and error responses
added, removed or changed, with a diff per surface. Run the same check locally:

```bash
uv run python scripts/wire_contract.py origin/main   # BASE: the branch the PR targets
```

The section prints and stays in `wire-contract/comment.md`. The error responses are the `ERRORS` table in the script.

The `PR comment` workflow (`.github/workflows/pr-comment.yml`) posts both reports on the PR, fork PRs included: one
comment per report, found by the marker on its first line and updated on each push.

Note: test a change to `pr-comment.yml` after it reaches `main` and not on the PR that edits it, because `workflow_run`
workflows always run from the default branch.
