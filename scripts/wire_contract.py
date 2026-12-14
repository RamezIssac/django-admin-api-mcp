"""Report what a PR changes on the wire: the test app's MCP and REST contract at BASE against the working tree.

    uv run python scripts/wire_contract.py [BASE]

Snapshots MCP ``initialize`` and ``tools/list``, REST ``openapi.json`` and the ERRORS responses of each tree and
writes the differences to wire-contract/comment.md. Report only, like scripts/api_surface.py; see CONTRIBUTING.md.
"""

import argparse
import difflib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

MCP_VERSION = "2025-06-18"
MCP_HEADERS = {"HTTP_ACCEPT": "application/json, text/event-stream", "HTTP_MCP_PROTOCOL_VERSION": MCP_VERSION}
HEADERS = ("WWW-Authenticate", "Allow")
SALES = "/api/v1/testapp/sales/"
# name: (client, method, path, body, headers); method "tool" calls the MCP tool named in path with body.
# Clients: "root" and "staff" (view client only) send API tokens, "anon" sends none.
ERRORS = {
    "REST 400 invalid JSON": ("root", "post", SALES, "{", {}),
    "REST 400 validation_failed": ("root", "post", SALES, {}, {}),
    "REST 401 no credentials": ("anon", "get", SALES, None, {}),
    "REST 403 no view permission": ("staff", "get", SALES, None, {}),
    "REST 404 unknown model": ("root", "get", "/api/v1/testapp/nope/", None, {}),
    "REST 405 method": ("root", "delete", SALES, None, {}),
    "MCP 400 JSON-RPC parse error": ("root", "post", "/mcp/", "{", MCP_HEADERS),
    "MCP 401 no token": ("anon", "post", "/mcp/", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, MCP_HEADERS),
    "MCP 403 origin": ("root", "post", "/mcp/", {}, {**MCP_HEADERS, "HTTP_ORIGIN": "http://evil.example"}),
    "MCP 405 GET": ("root", "get", "/mcp/", None, {}),
    "MCP tool not_found": ("root", "tool", "describe_model", {"model": "testapp.nope"}, {}),
    "MCP tool validation_failed": ("root", "tool", "create_object", {"model": "testapp.sales", "data": {}}, {}),
}
# The depth at which the summary table names an entry: a tool, an OpenAPI path and method, an error response
DEPTHS = {"MCP initialize": 1, "MCP tools/list": 1, "REST openapi.json": 3, "Error responses": 1}
MAX_DIFF = 10_000  # characters per surface; four stay under the 65,000 pr-comment.yml posts
MAX_NAMES = 20


def snapshot(root: Path) -> dict:
    """The wire contract of the package and test app under ``root``, as each surface's JSON."""
    sys.path.insert(0, str(root))
    os.environ["DJANGO_SETTINGS_MODULE"] = "tests.settings"
    import logging

    import django

    django.setup()
    import admin_api_mcp

    assert Path(admin_api_mcp.__file__).is_relative_to(root), f"admin_api_mcp loads from {admin_api_mcp.__file__}"
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Permission
    from django.core.management import call_command
    from django.test import Client
    from django.test.utils import setup_test_environment

    from admin_api_mcp.models import ApiToken

    setup_test_environment()
    logging.disable(logging.CRITICAL)
    call_command("migrate", verbosity=0)
    users = get_user_model().objects
    staff = users.create_user("staff", "s@example.com", "pw", is_staff=True)
    staff.user_permissions.add(Permission.objects.get(codename="view_client"))
    logins = {"root": users.create_superuser("root", "r@example.com", "pw"), "staff": staff}
    clients = {
        name: Client(HTTP_AUTHORIZATION=f"Bearer {ApiToken.objects.create_token(user, name)[1]}")
        for name, user in logins.items()
    }
    clients["anon"] = Client()

    def rpc(method: str, params: dict, headers: dict = MCP_HEADERS):
        """POST one JSON-RPC message to ``/mcp/`` as root."""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        return clients["root"].post("/mcp/", body, content_type="application/json", **headers)

    def respond(client: str, method: str, path: str, body: object, headers: dict) -> dict:
        """One ERRORS request: status, the HEADERS it sets and the JSON body."""
        if method == "tool":
            response = rpc("tools/call", {"name": path, "arguments": body})
        else:
            data = body if body is None or isinstance(body, str) else json.dumps(body)
            response = getattr(clients[client], method)(path, data, content_type="application/json", **headers)
        found = {name: response[name] for name in HEADERS if response.has_header(name)}
        return {"status": response.status_code, "headers": found, "body": json.loads(response.content)}

    hello = {"protocolVersion": MCP_VERSION, "capabilities": {}, "clientInfo": {"name": "wire", "version": "1"}}
    initialize = json.loads(rpc("initialize", hello, {"HTTP_ACCEPT": MCP_HEADERS["HTTP_ACCEPT"]}).content)["result"]
    del initialize["serverInfo"]["version"]  # the package version, not a contract
    tools = json.loads(rpc("tools/list", {}).content)["result"]["tools"]
    return {
        "MCP initialize": initialize,
        "MCP tools/list": {tool["name"]: tool for tool in tools},
        "REST openapi.json": clients["root"].get("/api/v1/openapi.json").json(),
        "Error responses": {name: respond(*request) for name, request in ERRORS.items()},
    }


def dump(root: Path) -> dict:
    """``snapshot(root)``, taken in a fresh interpreter: each tree imports its own package and test app."""
    cmd = [sys.executable, __file__, "--snapshot", str(root)]
    return json.loads(subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, check=True, text=True).stdout)


def git(*cmd: str) -> bytes:
    """The stdout of one git command."""
    return subprocess.run(["git", *cmd], capture_output=True, check=True).stdout


def entries(value: object, depth: int, key: tuple = ()) -> dict:
    """``value`` flattened to ``depth`` levels of dict keys: {key tuple: value}."""
    if not depth or not isinstance(value, dict):
        return {key: value}
    return {k: v for name, item in value.items() for k, v in entries(item, depth - 1, (*key, name)).items()}


def names(keys: set | list) -> str:
    """Up to MAX_NAMES entry keys as code, then a count of the rest."""
    shown = ", ".join("`" + " ".join(key).replace("|", "\\|") + "`" for key in sorted(keys)[:MAX_NAMES])
    return shown + (f" and {len(keys) - MAX_NAMES} more" if len(keys) > MAX_NAMES else "")


def diff(before: object, after: object) -> str:
    """The unified diff of two JSON values, cut at MAX_DIFF characters on a line end."""
    lines = difflib.unified_diff(
        *(json.dumps(v, indent=2, sort_keys=True).splitlines() for v in (before, after)), "base", "head", lineterm=""
    )
    text = "\n".join(lines)
    if len(text) > MAX_DIFF:
        text = text[: text.rfind("\n", 0, MAX_DIFF)] + "\n... cut here; rerun locally for the full diff"
    return text


def report(before: dict, after: dict, base: str, base_sha: str) -> str:
    """The comment section: a table of the entries each changed surface adds, removes or changes, and its diff."""
    rows, details = [], []
    for surface, depth in DEPTHS.items():
        old, new = entries(before[surface], depth), entries(after[surface], depth)
        changed = [k for k in old.keys() & new.keys() if old[k] != new[k]]
        if not (changed or old.keys() ^ new.keys()):
            continue
        rows.append(
            f"| {surface} | {names(new.keys() - old.keys())} | {names(old.keys() - new.keys())} | {names(changed)} |"
        )
        text = diff(before[surface], after[surface])
        details += [f"<details><summary>{surface} diff</summary>", "", "````diff", text, "````", "", "</details>"]
    head = os.environ.get("PR_HEAD_SHA") or git("rev-parse", "HEAD").decode()
    scope = f"MCP `initialize` and `tools/list`, REST `openapi.json` and {len(ERRORS)} error responses of the test app"
    since = f"since `{base}` (merge base `{base_sha[:7]}`, commit `{head[:7]}`)"
    lines = ["", "## Wire contract", ""]
    if not rows:
        return "\n".join([*lines, f"No wire contract changes: {scope}, {since}.", ""])
    footer = f"Advisory. Rerun locally: `uv run python scripts/wire_contract.py {base}`."
    return "\n".join(
        [
            *lines,
            f"**{len(rows)} of {len(DEPTHS)} surfaces changed**: {scope}, {since}.",
            "",
            "| Surface | Added | Removed | Changed |",
            "|---|---|---|---|",
            *rows,
            "",
            *details,
            "",
            f"<sub>{footer}</sub>",
            "",
        ]
    )


def main() -> None:
    """Snapshot the merge base of BASE and HEAD and the working tree, and write the report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("base", nargs="?", default="origin/main")
    parser.add_argument("--snapshot", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.snapshot:
        return print(json.dumps(snapshot(args.snapshot.resolve())))
    base_sha = git("merge-base", args.base, "HEAD").decode().strip()
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(git("archive", base_sha, "admin_api_mcp", "tests"))) as tar:
            tar.extractall(tmp, filter="data")
        before = dump(Path(tmp))
    text = report(before, dump(Path.cwd()), args.base, base_sha)
    out = Path("wire-contract/comment.md")
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    with Path(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull)).open("a") as summary:
        summary.write(text)
    print(text)


if __name__ == "__main__":
    main()
