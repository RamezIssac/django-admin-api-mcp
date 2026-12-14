"""REST and MCP run one flow: the same services, dry run, confirm token gate and LogEntry note.
Each test pins a former divergence of the two surfaces (probes D1, D2, D3, D7, D10, D12)."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client as HttpClient

from admin_api_mcp import jsonschema, services
from admin_api_mcp.models import ApiToken
from tests.testapp.models import Client, Sales, SalesItem
from tests.urls import api_site, mcp_site

JSON = "application/json"


@pytest.fixture
def tok(superuser):
    """One ``kind=mcp`` API token, used on both surfaces."""
    return ApiToken.objects.create_token(superuser, "agent", kind="mcp")


@pytest.fixture
def rest(tok):
    """A REST client sending the token as a bearer header."""
    return HttpClient(HTTP_AUTHORIZATION=f"Bearer {tok[1]}")


@pytest.fixture
def call(rf, superuser, tok):
    """Call an MCP tool on the test MCP site with the same token: ``(data, is_error)``."""

    def do(name, args):
        request = rf.post("/mcp/")
        request.user, request.api_token = superuser, tok[0]
        result = mcp_site.call_tool(request, name, args)
        return result.data, result.is_error

    return do


@pytest.fixture
def gated(monkeypatch):
    """``require_dry_run`` on the API site both surfaces of the test project use."""
    monkeypatch.setattr(api_site, "require_dry_run", True)


@pytest.fixture
def sales(db):
    """Two draft sales of client Ahmed, one item each."""
    ahmed = Client.objects.create(name="Ahmed")
    out = []
    for slug in ("S-1", "S-2"):
        sale = Sales.objects.create(slug=slug, client=ahmed, value=Decimal(10), status="draft")
        SalesItem.objects.create(sales=sale, product="Tea", quantity=1, price=Decimal(10))
        out.append(sale)
    return out


def send(rest, method, url, body=None, token=None):
    """A REST request; ``token`` goes in the ``Confirm-Token`` header."""
    headers = {"HTTP_CONFIRM_TOKEN": token} if token else {}
    if body is None:
        return getattr(rest, method)(url, **headers)
    return getattr(rest, method)(url, body, content_type=JSON, **headers)


def status_of(sale) -> str:
    """The stored status of ``sale``."""
    return Sales.objects.get(pk=sale.pk).status


# --------------------------------------------------------------------------------------------
# D1: require_dry_run holds on REST for the token MCP refuses
# --------------------------------------------------------------------------------------------
def test_d1_gate_holds_on_both_surfaces_for_the_same_token(call, rest, gated, sales):
    sale = sales[0]
    out, err = call("delete_object", {"model": "testapp.sales", "id": sale.pk, "confirm": True})
    assert err and out["error"] == "dry_run_required"
    r = rest.delete(f"/api/v1/testapp/sales/{sale.pk}/")
    assert r.status_code == 409 and r.json()["error"] == "dry_run_required"
    out, err = call("update_object", {"model": "testapp.sales", "id": sale.pk, "data": {"status": "posted"}})
    assert err and out["error"] == "dry_run_required"
    r = rest.patch(f"/api/v1/testapp/sales/{sale.pk}/", {"status": "posted"}, content_type=JSON)
    assert r.status_code == 409 and r.json()["error"] == "dry_run_required"
    assert Sales.objects.filter(pk=sale.pk).exists() and status_of(sale) == "draft"


def _flows(sale):
    """Per REST write: ``(check request, write request, done())``; the check issues the token."""
    obj, actions = f"/api/v1/testapp/sales/{sale.pk}/", "/api/v1/testapp/sales/actions/mark_posted/"
    return {
        "create": (
            ("post", "/api/v1/testapp/client/?dry_run=1", {"name": "A new"}),
            ("post", "/api/v1/testapp/client/", {"name": "A new"}),
            lambda: Client.objects.filter(name="A new").exists(),
        ),
        "update": (
            ("patch", f"{obj}?dry_run=1", {"status": "posted"}),
            ("patch", obj, {"status": "posted"}),
            lambda: status_of(sale) == "posted",
        ),
        "write view": (
            ("post", f"{obj}views/post/?dry_run=1", {"note": "n"}),
            ("post", f"{obj}views/post/", {"note": "n"}),
            lambda: status_of(sale) == "posted",
        ),
        "action": (
            ("post", actions, {"pks": [sale.pk]}),
            ("post", actions, {"pks": [sale.pk], "confirm": True}),
            lambda: status_of(sale) == "posted",
        ),
        "delete": (
            ("get", f"{obj}delete-preview/", None),
            ("delete", obj, None),
            lambda: not Sales.objects.filter(pk=sale.pk).exists(),
        ),
    }


@pytest.mark.parametrize("name", list(_flows(SimpleNamespace(pk=0))))
def test_d1_rest_write_needs_the_token_of_its_check(rest, gated, sales, name):
    """REST issues and checks confirm tokens for each kind of write, like MCP."""
    check, write, done = _flows(sales[0])[name]
    r = send(rest, *write)
    assert r.status_code == 409 and r.json()["error"] == "dry_run_required" and not done()
    token = send(rest, *check).json()["confirm_token"]
    assert not done()
    r = send(rest, *write, token="not-a-token")
    assert r.status_code == 409 and r.json()["error"] == "invalid_confirm_token" and not done()
    r = send(rest, *write, token=token)
    assert r.status_code in (200, 201), r.json()
    assert done()


def test_d1_one_token_module_serves_both_surfaces(call, rest, gated, sales):
    """A token from an MCP dry run unlocks the same write over REST; the write voids it."""
    sale, data = sales[0], {"status": "posted"}
    dry, err = call("update_object", {"model": "testapp.sales", "id": sale.pk, "data": data, "dry_run": True})
    assert not err and dry["confirm_token"]
    url = f"/api/v1/testapp/sales/{sale.pk}/"
    assert send(rest, "patch", url, data, token=dry["confirm_token"]).status_code == 200
    assert status_of(sale) == "posted"
    r = send(rest, "patch", url, data, token=dry["confirm_token"])
    assert r.status_code == 409 and r.json()["error"] == "invalid_confirm_token"


def test_d1_scope_reads_parent_ids_as_strings(rf):
    """MCP may send a nested admin's parent IDs as numbers and REST has strings: one scope fits both."""
    request = rf.post("/")
    request.admin_api_target = SimpleNamespace(path=SimpleNamespace(label="testapp.sales/salesitem"), parents=[5])
    scope = services._scope(request, {"pk": "7"})
    assert scope == {"model": "testapp.sales/salesitem", "parents": ["5"], "pk": "7"}


def test_d1_rest_permission_comes_before_the_token(rest, gated, sales):
    """A REST user who may not write gets 403 (a hidden record 404), not the 409 that invites a dry run."""
    viewer = get_user_model().objects.create_user("viewer", "v@x.io", "pw", is_staff=True)
    viewer.user_permissions.add(*Permission.objects.filter(codename__in=["view_sales", "view_client"]))
    http = HttpClient(HTTP_AUTHORIZATION=f"Bearer {ApiToken.objects.create_token(viewer, 'v')[1]}")
    url = f"/api/v1/testapp/sales/{sales[0].pk}/"
    for method, body in (("patch", {"status": "posted"}), ("delete", None)):
        assert send(http, method, url, body).status_code == 403
    hidden = Sales.objects.create(slug="HIDDEN", client=sales[0].client)
    assert rest.delete(f"/api/v1/testapp/sales/{hidden.pk}/").status_code == 404


def test_ungated_rest_issues_no_token_and_writes_at_once(rest, sales):
    url = f"/api/v1/testapp/sales/{sales[0].pk}/"
    assert "confirm_token" not in rest.get(f"{url}delete-preview/").json()
    assert "confirm_token" not in send(rest, "patch", f"{url}?dry_run=1", {"status": "posted"}).json()
    assert rest.delete(url).status_code == 200


# --------------------------------------------------------------------------------------------
# D2: REST ?dry_run=1 validates and saves nothing, with MCP's answer
# --------------------------------------------------------------------------------------------
def test_d2_rest_create_dry_run_answers_like_mcp(call, rest, db):
    r = rest.post("/api/v1/testapp/client/?dry_run=1", {"name": "A zeta"}, content_type=JSON)
    out, err = call("create_object", {"model": "testapp.client", "data": {"name": "A zeta"}, "dry_run": True})
    assert r.status_code == 200 and not err
    assert (
        r.json()
        == out
        == {
            "dry_run": True,
            "valid": True,
            "note": "Valid. Nothing was saved; totals come with the real write.",
        }
    )
    assert not Client.objects.exists()


def test_d2_rest_invalid_dry_run_answers_like_mcp(call, rest, sales):
    data = {"slug": "X-1", "client": sales[0].client.pk}
    r = rest.post("/api/v1/testapp/sales/?dry_run=true", data, content_type=JSON)
    out, err = call("create_object", {"model": "testapp.sales", "data": data, "dry_run": True})
    assert r.status_code == 200 and not err
    assert (
        r.json()
        == out
        == {"dry_run": True, "valid": False, "errors": {"non_field_errors": ["Slug must start with S-."]}}
    )
    assert Sales.objects.count() == 2


@pytest.mark.parametrize("method", ["patch", "put"])
def test_d2_rest_update_dry_run_saves_nothing(rest, sales, method):
    sale = sales[0]
    body = {"slug": "S-1", "client": sale.client.pk, "status": "posted", "value": "10"}
    r = send(rest, method, f"/api/v1/testapp/sales/{sale.pk}/?dry_run=1", body)
    assert r.status_code == 200 and r.json()["valid"] is True, r.json()
    assert status_of(sale) == "draft" and not LogEntry.objects.exists()


def test_d2_rest_dry_run_value_is_strict(rest, db):
    """A misspelled dry_run answers 400 and writes nothing; 0 and false write."""
    r = rest.post("/api/v1/testapp/client/?dry_run=yes", {"name": "A zeta"}, content_type=JSON)
    assert r.status_code == 400 and r.json()["error"] == "invalid_arguments"
    assert not Client.objects.exists()
    assert rest.post("/api/v1/testapp/client/?dry_run=0", {"name": "A zeta"}, content_type=JSON).status_code == 201


def test_d2_rest_delete_dry_run_is_the_preview(rest, sales):
    url = f"/api/v1/testapp/sales/{sales[0].pk}/"
    r = rest.delete(f"{url}?dry_run=1")
    assert r.status_code == 200 and r.json() == rest.get(f"{url}delete-preview/").json()
    assert Sales.objects.filter(pk=sales[0].pk).exists()


# --------------------------------------------------------------------------------------------
# D3: REST and MCP deletes carry the channel note and the token prefix, as adds and changes do
# --------------------------------------------------------------------------------------------
def test_d3_deletes_carry_the_channel_and_token_note(call, rest, tok):
    rest_del, mcp_del = Client.objects.create(name="A rest"), Client.objects.create(name="A mcp")
    bulk = [Client.objects.create(name=f"A bulk {i}") for i in (1, 2)]
    assert rest.delete(f"/api/v1/testapp/client/{rest_del.pk}/").status_code == 200
    assert not call("delete_object", {"model": "testapp.client", "id": mcp_del.pk, "confirm": True})[1]
    action = {"model": "testapp.client", "action": "delete_selected", "ids": [c.pk for c in bulk], "confirm": True}
    assert not call("run_action", action)[1]
    entries = LogEntry.objects.filter(action_flag=DELETION).order_by("object_repr")
    assert [(e.object_repr, e.change_message) for e in entries] == [
        ("A bulk 1", f"Via MCP, token {tok[0].prefix}."),
        ("A bulk 2", f"Via MCP, token {tok[0].prefix}."),
        ("A mcp", f"Via MCP, token {tok[0].prefix}."),
        ("A rest", f"Via API, token {tok[0].prefix}."),
    ]


# --------------------------------------------------------------------------------------------
# D7: each MCP tool calls the same service as its REST endpoint, once
# --------------------------------------------------------------------------------------------
SPIED = ("create", "update", "delete", "delete_preview", "run_action", "run_view", "detail", "history", "schema")


@pytest.fixture
def service_calls(monkeypatch):
    """Counts calls of the services in ``SPIED``; ``clear()`` before each request."""
    counts = {}
    for name in SPIED:
        original = getattr(services, name)

        def spy(*args, _name=name, _original=original, **kwargs):
            counts[_name] = counts.get(_name, 0) + 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(services, name, spy)
    return counts


def _paths(sale):
    """Per operation: ``(REST request, MCP tool and arguments)``."""
    obj, model = f"/api/v1/testapp/sales/{sale.pk}/", {"model": "testapp.sales"}
    record = {**model, "id": sale.pk}
    return {
        "create": (
            ("post", "/api/v1/testapp/client/", {"name": "A new"}),
            ("create_object", {"model": "testapp.client", "data": {"name": "A newer"}}),
        ),
        "update": (("patch", obj, {"value": "3"}), ("update_object", {**record, "data": {"value": "4"}})),
        "action preview": (
            ("post", "/api/v1/testapp/sales/actions/mark_posted/", {"pks": [sale.pk]}),
            ("run_action", {**model, "action": "mark_posted", "ids": [sale.pk]}),
        ),
        "view": (
            ("get", "/api/v1/testapp/client/views/names/?prefix=A&limit=5", None),
            ("run_view", {"model": "testapp.client", "view": "names", "params": {"prefix": "A", "limit": 5}}),
        ),
        "write view dry run": (
            ("post", f"{obj}views/post/?dry_run=1", {}),
            ("run_view", {**record, "view": "post", "dry_run": True}),
        ),
        "delete preview": (("get", f"{obj}delete-preview/", None), ("delete_object", record)),
        "schema": (("get", "/api/v1/testapp/sales/schema/", None), ("describe_model", model)),
        "detail": (("get", obj, None), ("get_object", record)),
        "history": (("get", f"{obj}history/", None), ("get_history", record)),
    }


@pytest.mark.parametrize("name", list(_paths(SimpleNamespace(pk=0))))
def test_d7_both_surfaces_call_the_same_service(call, rest, sales, service_calls, name):
    rest_request, (tool, args) = _paths(sales[0])[name]
    r = send(rest, *rest_request)
    assert r.status_code < 300, r.json()
    via_rest = dict(service_calls)
    service_calls.clear()
    out, err = call(tool, args)
    assert not err, out
    assert via_rest == service_calls and sum(via_rest.values()) == 1, (via_rest, service_calls)


def test_d7_deletes_call_services_delete(call, rest, sales, service_calls):
    assert rest.delete(f"/api/v1/testapp/sales/{sales[0].pk}/").status_code == 200
    assert service_calls == {"delete": 1}
    service_calls.clear()
    assert not call("delete_object", {"model": "testapp.sales", "id": sales[1].pk, "confirm": True})[1]
    assert service_calls == {"delete": 1}


# --------------------------------------------------------------------------------------------
# D10: the input schema is built once per call; MCP only reshapes it
# --------------------------------------------------------------------------------------------
def test_d10_input_schema_is_built_once(call, rest, sales, monkeypatch):
    built = []
    original = jsonschema.input_schemas

    def spy(*args, **kwargs):
        built.append(kwargs.get("row_id"))
        return original(*args, **kwargs)

    monkeypatch.setattr(jsonschema, "input_schemas", spy)
    schema = rest.get("/api/v1/testapp/sales/schema/").json()
    out, err = call("describe_model", {"model": "testapp.sales", "id": sales[0].pk})
    assert not err and built == ["pk", "id"]
    rest_row = schema["input_schema"]["update"]["properties"]["inlines"]["properties"]["items"]["items"]
    mcp_row = out["input_schema"]["update"]["properties"]["inlines"]["properties"]["items"]["items"]
    assert "pk" in rest_row["properties"] and "id" in mcp_row["properties"]


# --------------------------------------------------------------------------------------------
# D12: a REST write view takes ?dry_run=1 and does not run, as in MCP
# --------------------------------------------------------------------------------------------
def test_d12_rest_write_view_dry_run_answers_like_mcp(call, rest, sales):
    r = rest.post(f"/api/v1/testapp/sales/{sales[0].pk}/views/post/?dry_run=1", {"note": "n"}, content_type=JSON)
    args = {"model": "testapp.sales", "view": "post", "id": sales[1].pk, "params": {"note": "n"}, "dry_run": True}
    out, err = call("run_view", args)
    assert r.status_code == 200 and not err
    assert (
        r.json() == out == {"dry_run": True, "valid": True, "note": "Valid. The view did not run; nothing was saved."}
    )
    assert status_of(sales[0]) == status_of(sales[1]) == "draft"


def test_d12_rest_write_view_dry_run_checks_the_params(call, rest, sales):
    r = rest.post(f"/api/v1/testapp/sales/{sales[0].pk}/views/post/?dry_run=1", {"note": 5}, content_type=JSON)
    args = {"model": "testapp.sales", "view": "post", "id": sales[0].pk, "params": {"note": 5}, "dry_run": True}
    out, _ = call("run_view", args)
    assert r.json() == out == {"dry_run": True, "valid": False, "errors": {"fields": {"note": ["Expected string."]}}}


def test_d12_rest_read_view_dry_run_runs(call, rest, db):
    Client.objects.create(name="Ahmed")
    r = rest.post("/api/v1/testapp/client/views/names/?dry_run=1", {"prefix": "A"}, content_type=JSON)
    args = {"model": "testapp.client", "view": "names", "params": {"prefix": "A"}, "dry_run": True}
    out, err = call("run_view", args)
    assert r.status_code == 200 and not err
    assert r.json() == out and out["result"]["names"] == ["Ahmed"]
    assert out["note"] == "A read-only view; it ran and changed nothing."
