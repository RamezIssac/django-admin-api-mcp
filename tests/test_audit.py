"""One audit trail for REST and MCP: the record on ``admin_api_mcp.audit``, the deprecated logger name, and the
channel note on LogEntry."""

import io
import logging

import pytest
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, SuspiciousOperation
from django.http import Http404, JsonResponse
from django.test import Client as HttpClient
from django.urls import ResolverMatch

from admin_api_mcp import audit
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.models import ApiToken
from tests.testapp.models import Client, Sales
from tests.urls import api_site

JSON = "application/json"


@pytest.fixture
def tok(superuser):
    """A token and its raw string."""
    return ApiToken.objects.create_token(superuser, "agent")


@pytest.fixture
def rest(tok):
    """A REST client sending the token as a bearer header."""
    return HttpClient(HTTP_AUTHORIZATION=f"Bearer {tok[1]}")


@pytest.fixture
def records(caplog):
    """The audit records logged while the test runs."""
    caplog.set_level(logging.INFO, logger="admin_api_mcp.audit")
    return lambda: [r.audit for r in caplog.records if r.name == "admin_api_mcp.audit"]


def test_a_rest_write_is_recorded_like_an_mcp_call(rest, tok, superuser, records, caplog):
    ahmed = Client.objects.create(name="Ahmed")
    resp = rest.patch(f"/api/v1/testapp/client/{ahmed.pk}/?dry_run=1", {"name": "s3cret"}, content_type=JSON)
    assert resp.status_code == 200, resp.content
    [record] = records()
    assert record == {
        "channel": "API",
        "operation": "PATCH object",
        "user": superuser.pk,
        "token": tok[0].prefix,
        "ip": "127.0.0.1",
        "model": "testapp.client",
        "pk": str(ahmed.pk),
        "view": None,
        "action": None,
        "pks": None,
        "all": False,
        "dry_run": True,
        "confirm": False,
        "outcome": "ok",
    }
    assert caplog.records[-1].getMessage().startswith("API 'PATCH object' user=")
    assert "s3cret" not in caplog.text


def test_a_rest_action_records_its_ids_and_confirm_token(rest, records):
    sale = Sales.objects.create(slug="S-1", client=Client.objects.create(name="Ahmed"))
    url = "/api/v1/testapp/sales/actions/mark_posted/"
    assert rest.post(url, {"pks": [sale.pk]}, content_type=JSON).status_code == 200
    assert rest.post(url, "[1", content_type=JSON, HTTP_CONFIRM_TOKEN="x").status_code == 400
    assert rest.post(url, {"all": True}, content_type=JSON).status_code == 200
    assert [(r["action"], r["pks"], r["all"], r["confirm"], r["outcome"]) for r in records()] == [
        ("mark_posted", [sale.pk], False, False, "ok"),
        ("mark_posted", None, False, True, "invalid_json"),
        ("mark_posted", None, True, False, "ok"),
    ]


def test_refused_and_unresolved_rest_requests_are_recorded(db, records):
    anonymous = HttpClient(HTTP_AUTHORIZATION="Bearer aapi_dead_beef")
    assert anonymous.get("/api/v1/testapp/client/").status_code == 401
    assert anonymous.get("/api/v1/testapp/client/1/nochild/7/views/v/").status_code == 401
    assert [(r["operation"], r["user"], r["model"], r["pk"], r["view"], r["outcome"]) for r in records()] == [
        ("GET changelist", None, "testapp.client", None, None, "invalid_token"),
        ("GET nested", None, "testapp.client/nochild", "7", "v", "invalid_token"),
    ]


def test_a_nested_target_is_recorded_by_its_path(rest, records):
    assert rest.get("/api/v1/testapp/client/1/no_such_child/").status_code == 404
    assert rest.get("/api/v1/testapp/client/1/Bad-Child/").status_code == 404
    assert rest.get("/api/v1/testapp/client/1/").status_code == 404
    assert [(r["model"], r["pk"], r["outcome"]) for r in records()] == [
        ("testapp.client/no_such_child", None, "not_found"),
        ("testapp.client", None, "not_found"),
        ("testapp.client", "1", "not_found"),
    ]


@pytest.mark.parametrize(
    "exc, outcome",
    [
        (Http404(), "not_found"),
        (PermissionDenied(), "permission_denied"),
        (SuspiciousOperation(), "bad_request"),
        (RuntimeError(), "server_error"),
    ],
)
def test_every_exit_of_a_rest_view_is_recorded(rf, superuser, records, exc, outcome):
    def view(request):
        raise exc

    request = rf.get("/x/")
    request.user = superuser
    try:
        response = api_site.api_view(view)(request)
    except (Http404, PermissionDenied, SuspiciousOperation):
        response = None
    assert response is None or response.status_code == 500
    assert [(r["operation"], r["model"], r["outcome"]) for r in records()] == [("GET None", None, outcome)]


@pytest.mark.parametrize("query, dry_run", [("?dry_run=maybe", False), ("?dry_run=true", True), ("", False)])
def test_a_rest_view_answering_normally_is_ok(rf, superuser, records, query, dry_run):
    request = rf.get(f"/x/{query}")
    request.user = superuser
    assert api_site.api_view(lambda request: JsonResponse({}))(request).status_code == 200
    assert [(r["outcome"], r["dry_run"]) for r in records()] == [("ok", dry_run)]


def test_an_mcp_call_with_bad_arguments_or_a_raising_tool_is_recorded(rf, superuser, records, monkeypatch):
    request = rf.post("/mcp/")
    request.user = superuser
    site = AdminMcpSite(api_site)
    assert site.call_tool(request, "list_models", ["x"]).is_error
    monkeypatch.setattr(site, "_call_tool", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        site.call_tool(request, "list_models", {"model": "testapp.client"})
    assert [(r["model"], r["outcome"]) for r in records()] == [
        (None, "invalid_arguments"),
        ("testapp.client", "server_error"),
    ]


def test_a_query_or_body_django_refuses_is_recorded_without_it(rest, settings, records):
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 1
    settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 10
    assert rest.get("/api/v1/?a=1&b=2&dry_run=1").status_code == 200
    body = {"pks": [1, 2, 3, 4, 5]}
    assert rest.post("/api/v1/testapp/sales/actions/mark_posted/", body, content_type=JSON).status_code == 413
    assert [(r["dry_run"], r["pks"], r["outcome"]) for r in records()] == [
        (False, None, "ok"),
        (False, None, "payload_too_large"),
    ]


# --- the logger admin_api_mcp.mcp.audit, renamed admin_api_mcp.audit until 0.5.0 -------------------
@pytest.fixture
def legacy_handler():
    """A handler on the deprecated logger, as a project configured it in 0.2.0."""
    handler = logging.Handler()
    handler.records = []
    handler.emit = handler.records.append
    legacy = logging.getLogger("admin_api_mcp.mcp.audit")
    legacy.addHandler(handler)
    legacy.setLevel(logging.INFO)
    audit._warned.clear()
    yield handler
    legacy.removeHandler(handler)
    legacy.setLevel(logging.NOTSET)


def test_the_deprecated_logger_still_takes_mcp_records(rf, superuser, legacy_handler, records):
    request = rf.post("/mcp/")
    request.user = superuser
    site = AdminMcpSite(api_site)
    site.call_tool(request, "list_models", {})
    site.call_tool(request, "get_object", {"model": "testapp.client", "id": 404})
    warning, first, second = legacy_handler.records
    assert (warning.levelno, warning.getMessage()) == (
        logging.WARNING,
        "The logger admin_api_mcp.mcp.audit is renamed admin_api_mcp.audit and stops working in 0.5.0.",
    )
    assert first.mcp_audit == {"tool": "list_models", **first.audit} and first.audit["operation"] == "list_models"
    assert (second.mcp_audit["tool"], second.mcp_audit["outcome"]) == ("get_object", "not_found")
    assert records() == []


def test_the_deprecated_logger_configured_by_level_only_still_takes_mcp_records(rf, superuser, caplog):
    audit._warned.clear()
    request = rf.post("/mcp/")
    request.user = superuser
    with caplog.at_level(logging.INFO, logger="admin_api_mcp.mcp.audit"):
        AdminMcpSite(api_site).call_tool(request, "list_models", {})
    assert [(r.name, r.levelname) for r in caplog.records] == [
        ("admin_api_mcp.mcp.audit", "WARNING"),
        ("admin_api_mcp.mcp.audit", "INFO"),
    ]


def test_a_handler_on_the_0_2_0_parent_logger_still_takes_mcp_records(rf, superuser, records):
    audit._warned.clear()
    handler = logging.Handler()
    handler.records = []
    handler.emit = handler.records.append
    parent = logging.getLogger("admin_api_mcp.mcp")
    parent.addHandler(handler)
    request = rf.post("/mcp/")
    request.user = superuser
    try:
        AdminMcpSite(api_site).call_tool(request, "list_models", {})
    finally:
        parent.removeHandler(handler)
    assert [(r.name, r.levelname) for r in handler.records] == [("admin_api_mcp.mcp.audit", "WARNING")]
    assert records() == []


def test_rest_records_skip_the_deprecated_logger(rest, legacy_handler, records):
    assert rest.get("/api/v1/").status_code == 200
    assert legacy_handler.records == [] and [r["operation"] for r in records()] == ["GET index"]


# --- LogEntry --------------------------------------------------------------------------------------
def test_a_session_rest_write_notes_the_api_without_a_token(client, superuser):
    client.force_login(superuser)
    ahmed = Client.objects.create(name="Ahmed")
    resp = client.patch(f"/api/v1/testapp/client/{ahmed.pk}/", {"name": "B"}, content_type=JSON)
    assert resp.status_code == 200, resp.content
    assert LogEntry.objects.get().change_message == "Changed Name. Via API."


def test_a_request_outside_the_api_has_no_channel(rf):
    assert (audit.channel(rf.get("/")), audit.note(rf.get("/"))) == (None, None)


def test_deletion_notes_take_one_entry_and_skip_other_values(api_request, superuser):
    ahmed = Client.objects.create(name="Ahmed")
    ct = ContentType.objects.get_for_model(Client)
    entry = LogEntry.objects.create(
        user=superuser, content_type=ct, object_id=str(ahmed.pk), object_repr="Ahmed", action_flag=DELETION
    )
    assert audit.note_deletions(api_request, entry) is entry
    assert audit.note_deletions(api_request, [entry, "not an entry"]) == [entry, "not an entry"]
    assert LogEntry.objects.get().change_message == "Via API."


def test_a_body_a_csrf_check_already_read_still_answers_json_and_is_recorded(superuser, records):
    session = HttpClient(enforce_csrf_checks=True)
    session.force_login(superuser)
    session.cookies["csrftoken"] = "a" * 32
    resp = session.post("/api/v1/testapp/sales/actions/mark_posted/", {"csrfmiddlewaretoken": "a" * 32, "pks": 1})
    assert resp.status_code == 500 and resp.json()["error"] == "server_error"
    assert [(r["action"], r["pks"], r["outcome"]) for r in records()] == [("mark_posted", None, "server_error")]


def test_a_body_that_cannot_be_read_is_recorded_without_it(rf):
    class BrokenStream(io.BytesIO):
        def read(self, *args):
            raise OSError("connection reset")

    request = rf.post("/x/", {"pks": [1]})
    request._stream = BrokenStream()
    request.resolver_match = ResolverMatch(
        lambda: None, (), {"app_label": "testapp", "model_name": "sales", "action_name": "mark_posted"}
    )
    arguments = audit.rest_arguments(request)
    assert (arguments["model"], arguments["action"], "ids" in arguments) == ("testapp.sales", "mark_posted", False)


def test_the_html_admin_keeps_the_structured_message(html_request, api_request):
    message = [{"changed": {"fields": ["Name"]}}]
    assert audit.with_note(html_request, message) is message
    assert audit.note(html_request) is None
    assert audit.with_note(api_request, message) == "Changed Name. Via API."
    assert audit.with_note(api_request, "") == "Via API."
