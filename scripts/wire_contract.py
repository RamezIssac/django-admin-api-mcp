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
MCP_ACCEPT = {"HTTP_ACCEPT": "application/json, text/event-stream"}
MCP = {**MCP_ACCEPT, "HTTP_MCP_PROTOCOL_VERSION": MCP_VERSION}  # pragma: no mutate, these answers ignore it
HEADERS = ("WWW-Authenticate", "Allow", "Retry-After")
THROTTLE = {"HTTP_X_TEST_THROTTLE": "1"}  # tests/urls.py throttles requests that carry it
SALES = "/api/v1/testapp/sales/"


def message(method: str, params: dict) -> dict:
    """One JSON-RPC request."""
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def call(tool: str, arguments: dict) -> dict:
    """A JSON-RPC ``tools/call`` request."""
    return message("tools/call", {"name": tool, "arguments": arguments})


TOOLS_LIST = message("tools/list", {})
UNKNOWN_MODEL = {"model": "testapp.nope"}  # pragma: no mutate, any unknown label
FOREIGN_ORIGIN = {**MCP, "HTTP_ORIGIN": "http://evil.example"}  # pragma: no mutate, any foreign origin
# name: (client, method, path, body, headers); "root" and "staff" (view client only) send API tokens, "anon" none
ERRORS = {
    "REST 400 invalid JSON": ("root", "post", SALES, "{", {}),  # pragma: no mutate, any broken JSON
    "REST 400 validation_failed": ("root", "post", SALES, {}, {}),
    "REST 401 no credentials": ("anon", "get", SALES, None, {}),
    "REST 403 no view permission": ("staff", "get", SALES, None, {}),
    "REST 404 unknown model": ("root", "get", "/api/v1/testapp/nope/", None, {}),
    "REST 405 method": ("root", "delete", SALES, None, {}),
    "REST 429 throttled": ("root", "get", SALES, None, THROTTLE),
    "MCP 400 JSON-RPC parse error": ("root", "post", "/mcp/", "{", MCP),
    "MCP 401 no token": ("anon", "post", "/mcp/", TOOLS_LIST, MCP),
    "MCP 403 origin": ("root", "post", "/mcp/", TOOLS_LIST, FOREIGN_ORIGIN),
    "MCP 405 GET": ("root", "get", "/mcp/", None, {}),
    "MCP tool throttled": ("root", "post", "/mcp/", call("list_models", {}), {**MCP, **THROTTLE}),
    "MCP tool not_found": ("root", "post", "/mcp/", call("describe_model", UNKNOWN_MODEL), MCP),
    "MCP tool validation_failed": (
        "root",
        "post",
        "/mcp/",
        call("create_object", {"model": "testapp.sales", "data": {}}),
        MCP,
    ),
}
# The summary table names an entry one key deep (a tool, an error response); OpenAPI: path and method
DEPTHS = {"REST openapi.json": 3}
MAX_DIFF = 10_000  # pragma: no mutate, characters per surface; four stay under the 65,000 pr-comment.yml posts
MAX_NAMES = 20


def snapshot(root: Path) -> dict:
    """The wire contract of the package and test app under ``root``, as each surface's JSON."""
    sys.path.insert(0, str(root))  # pragma: no mutate, sys.path[0] is scripts/ and holds no package
    os.environ["DJANGO_SETTINGS_MODULE"] = "tests.settings"
    import logging

    import django

    django.setup()
    import admin_api_mcp

    assert Path(admin_api_mcp.__file__).is_relative_to(root), admin_api_mcp.__file__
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
    staff = users.create_user("staff", is_staff=True)  # pragma: no mutate, no response names the user
    staff.user_permissions.add(Permission.objects.get(codename="view_client"))
    logins = {"root": users.create_superuser("root"), "staff": staff}  # pragma: no mutate, no response names the user
    clients = {
        name: Client(HTTP_AUTHORIZATION=f"Bearer {ApiToken.objects.create_token(user, name)[1]}")
        for name, user in logins.items()
    }
    clients["anon"] = Client()

    def send(client: str, method: str, path: str, body: object, headers: dict):
        """One request; a dict body is sent as JSON."""
        data = body if body is None or isinstance(body, str) else json.dumps(body)
        return getattr(clients[client], method)(path, data, content_type="application/json", **headers)

    def respond(*request: object) -> dict:
        """One ERRORS request: status, the HEADERS it sets and the JSON body."""
        response = send(*request)
        found = {name: response[name] for name in HEADERS if response.has_header(name)}
        return {"status": response.status_code, "headers": found, "body": json.loads(response.content)}

    client_info = {"name": "wire", "version": "1"}  # pragma: no mutate, the server echoes no client info
    hello = {"protocolVersion": MCP_VERSION, "capabilities": {}, "clientInfo": client_info}
    initialize = json.loads(send("root", "post", "/mcp/", message("initialize", hello), MCP_ACCEPT).content)["result"]
    del initialize["serverInfo"]["version"]  # the package version, not a contract
    tools = json.loads(send("root", "post", "/mcp/", TOOLS_LIST, MCP).content)["result"]["tools"]
    return {
        "MCP initialize": initialize,
        "MCP tools/list": {tool["name"]: tool for tool in tools},
        "REST openapi.json": send("root", "get", "/api/v1/openapi.json", None, {}).json(),
        "Error responses": {name: respond(*request) for name, request in ERRORS.items()},
    }


def dump(root: Path) -> dict:
    """``snapshot(root)``, taken in a fresh interpreter: each tree imports its own package and test app."""
    cmd = [sys.executable, __file__, "--snapshot", str(root)]
    return json.loads(subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, check=True).stdout)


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
        text = text[:MAX_DIFF].rpartition("\n")[0] + "\n... cut here; rerun locally for the full diff"
    return text


def report(before: dict, after: dict, base: str, base_sha: str) -> str:
    """The comment section: a table of the entries each changed surface adds, removes or changes, and its diff."""
    rows, details = [], []
    for surface, value in after.items():
        depth = DEPTHS.get(surface, 1)
        old, new = entries(before[surface], depth), entries(value, depth)
        changed = [k for k in old.keys() & new.keys() if old[k] != new[k]]
        if not (changed or old.keys() ^ new.keys()):
            continue
        rows.append(
            f"| {surface} | {names(new.keys() - old.keys())} | {names(old.keys() - new.keys())} | {names(changed)} |"
        )
        text = diff(before[surface], value)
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
            f"**{len(rows)} of {len(after)} surfaces changed**: {scope}, {since}.",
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
    parser.add_argument("base", nargs="?", default="origin/main")  # pragma: no mutate, CI passes BASE
    parser.add_argument("--snapshot", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.snapshot:
        print(json.dumps(snapshot(args.snapshot.resolve())))
        return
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
