"""scripts/wire_contract.py: the snapshot of this tree and the PR comment section built from two snapshots."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("wire_contract", ROOT / "scripts" / "wire_contract.py")
wire = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wire)

STATUSES = {
    "REST 400 invalid JSON": 400,
    "REST 400 validation_failed": 400,
    "REST 401 no credentials": 401,
    "REST 403 no view permission": 403,
    "REST 404 unknown model": 404,
    "REST 405 method": 405,
    "MCP 400 JSON-RPC parse error": 400,
    "MCP 401 no token": 401,
    "MCP 403 origin": 403,
    "MCP 405 GET": 405,
    "MCP tool not_found": 200,
    "MCP tool validation_failed": 200,
}


def surfaces(tools=None, paths=None, errors=None):
    """A snapshot with the four surfaces, small enough to read in a test."""
    return {
        "MCP initialize": {"instructions": "Hi", "serverInfo": {"name": "testapp"}},
        "MCP tools/list": tools if tools is not None else {"a": {"name": "a"}, "b": {"name": "b"}},
        "REST openapi.json": {"openapi": "3.1.0", "paths": paths if paths is not None else {"/x/": {"get": {}}}},
        "Error responses": errors if errors is not None else {"REST 404": {"status": 404}},
    }


@pytest.fixture
def head(monkeypatch):
    monkeypatch.setenv("PR_HEAD_SHA", "abcdef1234567")


def test_snapshot_of_this_tree():
    """The tree is snapshotted in its own interpreter: every surface, without the package version."""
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
    assert {name: e["status"] for name, e in errors.items()} == STATUSES
    assert errors["REST 403 no view permission"]["body"]["error"] == "permission_denied"
    assert errors["REST 400 validation_failed"]["body"]["fields"]["slug"] == ["This field is required."]
    assert errors["MCP 400 JSON-RPC parse error"]["body"]["error"]["code"] == -32700
    assert errors["MCP 401 no token"]["headers"] == {"WWW-Authenticate": 'Bearer realm="mcp"'}
    assert errors["MCP 403 origin"]["body"]["error"] == "origin_not_allowed"
    assert errors["MCP 405 GET"]["headers"] == {"Allow": "POST"}
    tool_error = errors["MCP tool not_found"]["body"]["result"]
    assert tool_error["isError"] is True
    assert tool_error["structuredContent"] == {
        "error": "not_found",
        "status": 404,
        "detail": "This kind of record is not available here.",
    }


def test_report_without_changes(head):
    text = wire.report(surfaces(), surfaces(), "origin/main", "1234567890")
    assert text == (
        "\n## Wire contract\n\nNo wire contract changes: MCP `initialize` and `tools/list`, REST `openapi.json` and "
        "12 error responses of the test app, since `origin/main` (merge base `1234567`, commit `abcdef1`).\n"
    )


def test_report_names_added_removed_and_changed_entries(head):
    """Tools and errors are named one key deep, OpenAPI by path and method; unchanged surfaces get no row."""
    before = surfaces()
    after = surfaces(
        tools={"a": {"name": "a", "title": "A"}, "c": {"name": "c"}},
        paths={"/x/": {"get": {}, "post": {}}, "/y/": {"get": {}}},
    )
    text = wire.report(before, after, "origin/main", "1234567890")
    assert "**2 of 4 surfaces changed**: MCP `initialize`" in text
    assert "| MCP tools/list | `c` | `b` | `a` |" in text
    assert "| REST openapi.json | `paths /x/ post`, `paths /y/ get` |  |  |" in text
    assert "MCP initialize |" not in text
    assert "Error responses |" not in text
    assert '-  "b": {' in text
    assert "<details><summary>MCP tools/list diff</summary>" in text
    assert text.count("````diff") == 2
    assert text.endswith("<sub>Advisory. Rerun locally: `uv run python scripts/wire_contract.py origin/main`.</sub>\n")


def test_entries_stop_at_depth_and_at_leaves():
    value = {"a": {"b": {"c": 1}}, "d": 2}
    assert wire.entries(value, 2) == {("a", "b"): {"c": 1}, ("d",): 2}
    assert wire.entries(value, 0) == {(): value}


def test_names_escape_pipes_and_count_the_rest():
    assert wire.names([("a|b",), ("c", "d")]) == "`a\\|b`, `c d`"
    many = [(f"k{i:02}",) for i in range(wire.MAX_NAMES + 3)]
    assert wire.names(many).endswith("`k19` and 3 more")
    assert wire.names(many[: wire.MAX_NAMES]).endswith("`k19`")


def test_diff_is_cut_on_a_line_end(monkeypatch):
    monkeypatch.setattr(wire, "MAX_DIFF", 120)
    text = wire.diff({"a": list(range(40))}, {"a": list(range(5, 45))})
    head, cut = text.rsplit("\n", 1)
    assert cut == "... cut here; rerun locally for the full diff"
    assert len(head) <= 120
    assert head.startswith("--- base\n+++ head\n@@")
    assert wire.diff({"a": 1}, {"a": 2}) == '--- base\n+++ head\n@@ -1,3 +1,3 @@\n {\n-  "a": 1\n+  "a": 2\n }'
