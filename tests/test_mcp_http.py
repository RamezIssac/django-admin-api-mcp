"""The Streamable HTTP endpoint (/mcp/), spoken as raw JSON-RPC through Django's test client."""

import json

import pytest
from asgiref.sync import async_to_sync
from django.test import AsyncClient, override_settings
from django.test import Client as HttpClient

from admin_api_mcp.mcp.sites import DEFAULT_INSTRUCTIONS, USER_INSTRUCTIONS_HEADING
from admin_api_mcp.models import ApiToken, McpUserInstructions
from tests.testapp.models import Client, Sales

VERSION = "2025-06-18"
ACCEPT = "application/json, text/event-stream"


@pytest.fixture
def token(superuser):
    return ApiToken.objects.create_token(superuser, "mcp", kind="mcp")[1]


def post(client, body, *, token=None, version=VERSION, **extra):
    headers = {"HTTP_ACCEPT": ACCEPT, **extra}
    if token:
        headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    if version:
        headers["HTTP_MCP_PROTOCOL_VERSION"] = version
    return client.post("/mcp/", data=json.dumps(body), content_type="application/json", **headers)


def rpc(client, token, method, params=None, id=1):
    body = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    resp = post(client, body, token=token, version=None if method == "initialize" else VERSION)
    assert resp.status_code == 200, resp.content
    return json.loads(resp.content)


def call_tool(client, token, name, arguments):
    result = rpc(client, token, "tools/call", {"name": name, "arguments": arguments})["result"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"], result["isError"]


def test_initialize(client, token):
    out = rpc(
        client,
        token,
        "initialize",
        {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
    )["result"]
    assert out["protocolVersion"] == VERSION
    assert out["serverInfo"]["name"] == "testapp"
    assert out["capabilities"]["tools"] is not None
    assert out["instructions"].startswith("This server gives you the user's business records and documents.")


def test_initialize_sends_the_users_instructions(client, token, superuser):
    McpUserInstructions.objects.create(user=superuser, instructions="Answer in Arabic.")
    params = {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}
    out = rpc(client, token, "initialize", params)["result"]
    assert out["instructions"] == f"{DEFAULT_INSTRUCTIONS}\n{USER_INSTRUCTIONS_HEADING}\nAnswer in Arabic."


def test_tools_list(client, token):
    tools = {t["name"]: t for t in rpc(client, token, "tools/list", {})["result"]["tools"]}
    assert len(tools) == 13  # 11 generic + 2 views published with mcp_tool=
    assert tools["list_models"]["annotations"]["readOnlyHint"] is True
    assert tools["delete_object"]["annotations"]["destructiveHint"] is True
    assert tools["create_object"]["inputSchema"]["required"] == ["model", "data"]


def test_tools_call_read_and_write(client, token, db):
    ahmed = Client.objects.create(name="Ahmed")
    out, err = call_tool(client, token, "list_models", {})
    assert not err and "testapp.sales" in {m["model"] for m in out["models"]}

    payload = {"slug": "S-1", "client": ahmed.pk}
    out, err = call_tool(client, token, "create_object", {"model": "testapp.sales", "data": payload, "dry_run": True})
    assert not err and out["valid"] is True
    assert not Sales.objects.exists()
    out, err = call_tool(client, token, "create_object", {"model": "testapp.sales", "data": payload})
    assert not err and Sales.objects.get().slug == "S-1"


def test_tool_error_is_a_result(client, token, db):
    out, err = call_tool(client, token, "get_object", {"model": "testapp.sales", "pk": 404})
    assert err is True and out["error"] == "not_found"


def test_scoped_token(client, superuser, db):
    _, raw = ApiToken.objects.create_token(superuser, "ro", scopes=["testapp.client:view"])
    out, _ = call_tool(client, raw, "list_models", {})
    assert [m["model"] for m in out["models"]] == ["testapp.client"]
    out, err = call_tool(client, raw, "list_objects", {"model": "testapp.sales"})
    assert err and out["error"] == "permission_denied"


# --------------------------------------------------------------------------------------------
# HTTP-level gatekeeping (before the SDK)
# --------------------------------------------------------------------------------------------
PING = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}


def test_requires_token(client, superuser):
    resp = post(client, PING)
    assert resp.status_code == 401 and resp["WWW-Authenticate"] == 'Bearer realm="mcp"'
    assert json.loads(resp.content)["detail"] == "Send 'Authorization: Bearer <api token>'."
    client.force_login(superuser)  # a session is not enough
    assert post(client, PING).status_code == 401


def test_invalid_token(client, db):
    resp = post(client, PING, token="aapi_dead_beef")
    assert resp.status_code == 401 and json.loads(resp.content)["error"] == "invalid_token"


def test_non_staff_token(client, plain_user):
    _, raw = ApiToken.objects.create_token(plain_user, "t")
    assert post(client, PING, token=raw).status_code == 403


def test_get_and_delete_not_allowed(client, token):
    for method in ("get", "delete"):
        resp = getattr(client, method)("/mcp/", HTTP_AUTHORIZATION=f"Bearer {token}")
        assert resp.status_code == 405 and resp["Allow"] == "POST"


def post_to(client, path, token):
    """POST a tools/list to ``path`` with the token."""
    headers = {"HTTP_ACCEPT": ACCEPT, "HTTP_AUTHORIZATION": f"Bearer {token}", "HTTP_MCP_PROTOCOL_VERSION": VERSION}
    return client.post(path, data=json.dumps(PING), content_type="application/json", **headers)


COMMON = "django.middleware.common.CommonMiddleware"


@pytest.mark.parametrize("with_common_middleware", [False, True])
def test_the_endpoint_answers_without_its_trailing_slash(client, token, settings, with_common_middleware):
    """POST /mcp answers like POST /mcp/, with or without Django's redirect to the slash installed."""
    if with_common_middleware:
        settings.MIDDLEWARE = [COMMON, *settings.MIDDLEWARE]
    resp = post_to(client, "/mcp", token)
    assert resp.status_code == 200, resp
    assert json.loads(resp.content) == json.loads(post_to(client, "/mcp/", token).content)
    assert json.loads(resp.content)["result"]["tools"][0]["name"] == "list_models"
    assert client.post("/mcp", data="{}", content_type="application/json").status_code == 401  # still needs a token


def test_only_a_post_to_an_mcp_endpoint_gets_the_slash(client, token, superuser, settings):
    """Other methods, other views and unknown paths keep Django's handling of a missing slash."""
    assert client.get("/mcp", HTTP_AUTHORIZATION=f"Bearer {token}").status_code == 404
    assert post_to(client, "/mcp/nope", token).status_code == 404
    assert post_to(client, "/nope", token).status_code == 404
    client.force_login(superuser)
    assert client.get("/api/v1/testapp/client/").status_code == 200
    assert client.post("/api/v1/testapp/client", data={}, content_type="application/json").status_code == 404
    settings.MIDDLEWARE = [COMMON, *settings.MIDDLEWARE]
    settings.DEBUG = False
    redirecting = HttpClient()  # a client loads its middleware once
    assert redirecting.get("/mcp").status_code == 301
    assert redirecting.post("/api/v1/testapp/client", data={}, content_type="application/json").status_code == 301


def test_the_slash_follows_the_urlconf_of_the_request(rf):
    """The request's own URLconf decides: its /mcp view is left alone, its MCP mount gets the slash."""
    from django.urls import path as url_path

    from admin_api_mcp.middleware import ApiRequestMiddleware
    from tests.urls import mcp_site

    class Urls:
        """A URLconf with a view at /mcp next to MCP endpoints at /mcp/ and /agents/mcp/."""

        urlpatterns = [
            url_path("mcp", lambda request: None, name="own"),
            url_path("mcp/", mcp_site.urls),
            url_path("agents/mcp/", mcp_site.urls),
            url_path("plain/", lambda request: None, name="plain"),
        ]

    seen = []
    middleware = ApiRequestMiddleware(lambda request: seen.append((request.path_info, request.path)))
    cases = [
        (Urls, "/mcp", "/mcp"),  # the project's own view
        (None, "/mcp", "/mcp/"),
        (Urls, "/agents/mcp", "/agents/mcp/"),
        (None, "/agents/mcp", "/agents/mcp"),  # no such mount in the root URLconf
        (Urls, "/plain", "/plain"),  # not an MCP endpoint
    ]
    for urlconf, path, expected in cases:
        request = rf.post(path)
        request.urlconf = urlconf
        middleware(request)
        assert seen.pop() == (expected, expected), (urlconf, path)


def test_origin_check(client, token):
    assert post(client, PING, token=token, HTTP_ORIGIN="https://evil.example").status_code == 403
    assert post(client, PING, token=token, HTTP_ORIGIN="http://testserver").status_code == 200
    with override_settings(CSRF_TRUSTED_ORIGINS=["https://app.example"]):
        assert post(client, PING, token=token, HTTP_ORIGIN="https://app.example").status_code == 200


def test_csrf_not_required(token):
    from django.test import Client as HttpClient

    assert post(HttpClient(enforce_csrf_checks=True), PING, token=token).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_under_asgi(superuser):
    _, raw = ApiToken.objects.create_token(superuser, "asgi")
    Client.objects.create(name="Ahmed")

    async def go():
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_objects", "arguments": {"model": "testapp.client"}},
        }
        return await AsyncClient().post(
            "/mcp/",
            data=json.dumps(body),
            content_type="application/json",
            headers={"Accept": ACCEPT, "Authorization": f"Bearer {raw}", "MCP-Protocol-Version": VERSION},
        )

    resp = async_to_sync(go)()
    assert resp.status_code == 200, resp.content
    out = json.loads(resp.content)["result"]["structuredContent"]
    assert out["count"] == 1 and out["rows"][0][1] == "Ahmed"


@override_settings(ADMIN_API_MCP_ENABLED=False)
def test_endpoint_off_when_mcp_disabled(client, token):
    resp = post(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=token)
    assert resp.status_code == 404
    assert json.loads(resp.content)["error"] == "mcp_disabled"


def test_endpoint_on_by_default(client, token):
    assert rpc(client, token, "tools/list", {})["result"]["tools"]


def test_tools_list_for_a_non_superuser(client, staff_view_clients):
    """Regression: permissions were loaded in the async handler and tools/list crashed."""
    raw = ApiToken.objects.create_token(staff_view_clients, "mcp", kind="mcp")[1]
    response = rpc(client, raw, "tools/list", {})
    assert "error" not in response, response
    names = {t["name"] for t in response["result"]["tools"]}
    assert {"list_models", "list_objects"} <= names
