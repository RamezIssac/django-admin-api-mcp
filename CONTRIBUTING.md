# Contributing

Setup, tests and the nox matrix are in the README's [Development](README.md#development) section.

Open a pull request as a draft and mark it ready for review when it is finished: the checks start then.

## PR report

The `qa-gates` workflow (`.github/workflows/qa.yml`, pull requests only) calls the
[qa-gates](https://github.com/RamezIssac/qa-gates) reusable workflow. Besides the hooks on the changed lines, it posts
one PR comment, updated on each push, with these sections:

- **Coverage**: the suite under coverage.py with branch coverage, on `admin_api_mcp`: changed lines run, changed
  branches taken, the totals, and per file the changed lines no test runs. `branch-coverage-min` is the floor for
  the changed branches.
- **Mutation testing**: [mutmut](https://github.com/boxed/mutmut) 3 on the changed lines, a fresh run on each push,
  within `mutation-minutes`. It lists the mutant counts and up to 40 survivors (`file:line`, original and mutant).
- **Public API**: the public names of `admin_api_mcp` the PR adds, removes or re-signs, with kind and signature.
  Public means not underscore-prefixed and outside `tests` and `migrations`; a module's `__all__` wins where present.
- **Wire contract**: `scripts/wire_contract.py`, the workflow's `addon` (below).

The run is advisory: survivors and coverage under the floor show in the comment and the job summary and do not fail
the PR. A PR from a fork gets the report in the job summary only. Run the same report locally:

```bash
# BASE: the branch the PR targets; MEILI_URL adds the Meilisearch tests
pip install 'qa-gates[report] @ git+https://github.com/RamezIssac/qa-gates@v1'
MEILI_URL=http://127.0.0.1:7700 DJANGO_SETTINGS_MODULE=tests.settings_sources qa-gates report --base origin/main \
  --src admin_api_mcp --public --addon 'python scripts/wire_contract.py "$QA_GATES_BASE"' \
  --test-command 'python -m pytest -q -p no:cacheprovider --deselect tests/test_mcp_conformance.py::test_stdio --ignore tests/test_wire_contract.py'
```

The report lands in `qa-report.md`. A survivor means the tests ran the line and asserted nothing that caught the
change: add the assertion.

An equivalent mutant (the change cannot alter behaviour) is marked on its line with a reason after a comma:

```python
chunk = rows[:limit]  # pragma: no mutate, a larger slice is cut again by the caller
```

Note: put a comma after `no mutate`, not a colon or a space, because mutmut reads a first word `block`, `start` or `end`
as a pragma mode.

### Wire contract

The "Wire contract" section lists what the PR changes in the test app's MCP `initialize` result (instructions,
capabilities) and `tools/list` (names, input and output schemas, annotations), the REST `openapi.json` and a fixed
list of error responses (REST and MCP, status, headers and body). It snapshots the merge base and the working tree in
their own interpreter and lists the tools, OpenAPI operations and error responses added, removed or changed, with a
diff per surface. Run it alone:

```bash
uv run python scripts/wire_contract.py origin/main   # BASE: the branch the PR targets
```

The error responses are the `ERRORS` table in the script.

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
