"""scripts/wire_contract.py: the snapshot of this tree and the PR comment section built from two snapshots."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("wire_contract", ROOT / "scripts" / "wire_contract.py")
wire = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wire)

NOT_FOUND = "This kind of record is not available here."
REQUIRED = {"slug": ["This field is required."], "client": ["This field is required."]}
THROTTLED = "Too many requests. Wait and try again."
ERRORS = {
    "REST 400 invalid JSON": (400, {}, {"error": "invalid_json", "detail": "Request body is not valid JSON."}),
    "REST 400 validation_failed": (400, {}, {"error": "validation_failed", "fields": REQUIRED}),
    "REST 401 no credentials": (401, {}, {"error": "not_authenticated"}),
    "REST 403 no view permission": (
        403,
        {},
        {
            "error": "permission_denied",
            "detail": "You may not view sales.",
            "help": "GET /api/v1/ to see what you may do on each model.",
        },
    ),
    "REST 404 unknown model": (404, {}, {"error": "not_found", "detail": NOT_FOUND}),
    "REST 405 method": (405, {}, {"error": "method_not_allowed", "detail": "Allowed: GET, POST"}),
    "REST 429 throttled": (429, {"Retry-After": "30"}, {"error": "throttled", "detail": THROTTLED, "retry_after": 30}),
    "MCP 400 JSON-RPC parse error": (
        400,
        {},
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error: EOF while parsing an object at line 1 column 1"},
        },
    ),
    "MCP 401 no token": (
        401,
        {"WWW-Authenticate": 'Bearer realm="mcp"'},
        {"error": "not_authenticated", "detail": "Send 'Authorization: Bearer <api token>'."},
    ),
    "MCP 403 origin": (403, {}, {"error": "origin_not_allowed", "detail": "Origin not allowed."}),
    "MCP 405 GET": (405, {"Allow": "POST"}, {"error": "method_not_allowed", "detail": "Use POST."}),
}
TOOL_ERRORS = {
    "MCP tool throttled": {"error": "throttled", "status": 429, "detail": THROTTLED, "retry_after": 30},
    "MCP tool not_found": {"error": "not_found", "status": 404, "detail": NOT_FOUND},
    "MCP tool validation_failed": {"error": "validation_failed", "status": 400, "fields": REQUIRED},
}


def surfaces(**changes):
    """A snapshot with the four surfaces, small enough to read in a test."""
    return {
        "MCP initialize": {"instructions": "Hi"},
        "MCP tools/list": {"a": {"name": "a"}, "b": {"name": "b"}},
        "REST openapi.json": {"paths": {"/x/": {"get": {}}}},
        "Error responses": {"REST 404": {"status": 404}},
        **changes,
    }


@pytest.fixture
def head(monkeypatch):
    monkeypatch.setenv("PR_HEAD_SHA", "abcdef1234567")


def test_snapshot_of_this_tree(monkeypatch):
    """The tree is snapshotted in its own interpreter: every surface, without the package version."""
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE")  # the script sets it, as on CI
    data = wire.dump(ROOT)
    assert list(data) == ["MCP initialize", "MCP tools/list", "REST openapi.json", "Error responses"]
    initialize = data["MCP initialize"]
    assert initialize["serverInfo"] == {"name": "testapp"}
    assert initialize["protocolVersion"] == wire.MCP_VERSION
    assert initialize["instructions"].startswith("This server gives you the user's business records")
    tools = data["MCP tools/list"]
    assert len(tools) == 13
    assert tools["delete_object"]["annotations"]["destructiveHint"] is True
    assert data["REST openapi.json"]["openapi"] == "3.1.0"
    errors = data["Error responses"]
    assert list(errors) == [*ERRORS, *TOOL_ERRORS]
    for name, (status, headers, body) in ERRORS.items():
        assert errors[name] == {"status": status, "headers": headers, "body": body}, name
    for name, envelope in TOOL_ERRORS.items():
        result = errors[name]["body"]
        assert (errors[name]["status"], result["id"], result["result"]["isError"]) == (200, 1, True), name
        assert result["result"]["structuredContent"] == envelope, name


def test_report_without_changes(head):
    text = wire.report(surfaces(), surfaces(), "origin/main", "1234567890")
    assert text == (
        "\n## Wire contract\n\nNo wire contract changes: MCP `initialize` and `tools/list`, REST `openapi.json` and "
        "14 error responses of the test app, since `origin/main` (merge base `1234567`, commit `abcdef1`).\n"
    )


def test_report_names_the_head_commit_from_git(monkeypatch):
    monkeypatch.delenv("PR_HEAD_SHA", raising=False)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, check=True, text=True, cwd=ROOT).stdout
    monkeypatch.chdir(ROOT)
    assert f"commit `{sha[:7]}`)" in wire.report(surfaces(), surfaces(), "origin/main", "1234567890")


def test_report_names_added_removed_and_changed_entries(head):
    """Tools and errors are named one key deep, OpenAPI by path and method; unchanged surfaces get no row."""
    after = surfaces(
        **{
            "MCP tools/list": {"a": {"name": "a", "title": "A"}, "c": {"name": "c"}},
            "REST openapi.json": {"paths": {"/x/": {"get": {}, "post": {}}}},
        }
    )
    assert wire.report(surfaces(), after, "origin/main", "1234567890") == "\n".join(
        [
            "",
            "## Wire contract",
            "",
            (
                "**2 of 4 surfaces changed**: MCP `initialize` and `tools/list`, REST `openapi.json` and 14 error "
                "responses of the test app, since `origin/main` (merge base `1234567`, commit `abcdef1`)."
            ),
            "",
            "| Surface | Added | Removed | Changed |",
            "|---|---|---|---|",
            "| MCP tools/list | `c` | `b` | `a` |",
            "| REST openapi.json | `paths /x/ post` |  |  |",
            "",
            "<details><summary>MCP tools/list diff</summary>",
            "",
            "````diff",
            wire.diff(surfaces()["MCP tools/list"], after["MCP tools/list"]),
            "````",
            "",
            "</details>",
            "<details><summary>REST openapi.json diff</summary>",
            "",
            "````diff",
            wire.diff(surfaces()["REST openapi.json"], after["REST openapi.json"]),
            "````",
            "",
            "</details>",
            "",
            "<sub>Advisory. Rerun locally: `uv run python scripts/wire_contract.py origin/main`.</sub>",
            "",
        ]
    )


def test_entries_stop_at_depth_and_at_leaves():
    value = {"a": {"b": {"c": 1}}, "d": 2}
    assert wire.entries(value, 2) == {("a", "b"): {"c": 1}, ("d",): 2}
    assert wire.entries(value, 0) == {(): value}


def test_names_escape_pipes_and_count_the_rest():
    assert wire.names([("a|b",), ("c", "d")]) == "`a\\|b`, `c d`"
    many = [(f"k{i:02}",) for i in range(wire.MAX_NAMES + 3)]
    assert wire.names(many).endswith("`k19` and 3 more")
    assert wire.names(many[: wire.MAX_NAMES]).endswith("`k19`")


def test_diff_ignores_key_order_and_is_cut_on_a_line_end(monkeypatch):
    assert wire.diff({"a": 1, "b": 2}, {"b": 2, "a": 1}) == ""
    full = wire.diff({"a": 1}, {"a": 2})
    assert full == '--- base\n+++ head\n@@ -1,3 +1,3 @@\n {\n-  "a": 1\n+  "a": 2\n }'
    monkeypatch.setattr(wire, "MAX_DIFF", len(full))
    assert wire.diff({"a": 1}, {"a": 2}) == full
    monkeypatch.setattr(wire, "MAX_DIFF", 120)
    head, cut = wire.diff({"a": list(range(40))}, {"a": list(range(5, 45))}).rsplit("\n", 1)
    assert cut == "... cut here; rerun locally for the full diff"
    assert len(head) <= 120
    assert head.startswith("--- base\n+++ head\n@@")


def test_main_compares_the_merge_base_with_the_working_tree(tmp_path, monkeypatch, capsys):
    """A copy of this tree as a one-commit repository, with an uncommitted change to one error detail."""
    ignore = shutil.ignore_patterns("__pycache__")
    for package in ("admin_api_mcp", "tests"):
        shutil.copytree(ROOT / package, tmp_path / package, ignore=ignore)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
        subprocess.run([*git, *cmd], check=True)
    errors = tmp_path / "admin_api_mcp" / "errors.py"
    errors.write_text(errors.read_text().replace(NOT_FOUND, "Gone."))
    (tmp_path / "wire-contract").mkdir()
    summary = tmp_path / "summary.md"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("PR_HEAD_SHA", "abcdef1234567")
    monkeypatch.setattr(sys, "argv", ["wire_contract.py", "HEAD"])
    if os.environ.get("MUTANT_UNDER_TEST") == "stats":  # mutmut's stats run reads [tool.mutmut], absent in the
        monkeypatch.setenv("MUTANT_UNDER_TEST", "")  # temporary trees: their snapshots run the original code
    wire.main()
    text = (tmp_path / "wire-contract" / "comment.md").read_text()
    assert "**1 of 4 surfaces changed**" in text
    assert "| Error responses |  |  | `MCP tool not_found`, `REST 404 unknown model` |" in text
    assert f'-      "detail": "{NOT_FOUND}",\n+      "detail": "Gone.",' in text
    assert summary.read_text() == text
    assert capsys.readouterr().out == text + "\n"


def test_a_failed_snapshot_or_git_command_raises(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        wire.dump(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        wire.git("-C", str(tmp_path), "rev-parse", "HEAD")
