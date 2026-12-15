"""What one call may cost: the throttle hook on REST and MCP, action pks and inline rows per call."""

import json
import logging
from decimal import Decimal

import pytest

from admin_api_mcp import AdminApiSite
from admin_api_mcp.errors import Throttled
from admin_api_mcp.models import ApiToken
from tests.testapp.models import Client, Sales, SalesItem
from tests.urls import api_site, mcp_site

SALES = "/api/v1/testapp/sales/"


@pytest.fixture
def token_client(client, superuser):
    """A test client sending the superuser's API token."""
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {ApiToken.objects.create_token(superuser, 't')[1]}"
    return client


@pytest.fixture
def throttled(monkeypatch):
    """Record each throttle call as ``(operation, is_mcp)``; refuse ``changelist`` and ``list_models``."""
    seen = []

    def throttle(request, operation):
        seen.append((operation, getattr(request, "is_mcp", False)))
        if operation in ("changelist", "list_models"):
            raise Throttled(retry_after=30)

    monkeypatch.setattr(api_site, "throttle", throttle)
    return seen


@pytest.fixture
def sale(db):
    """A sale with three items."""
    sale = Sales.objects.create(slug="S-1", client=Client.objects.create(name="Ahmed"), value=Decimal(500))
    SalesItem.objects.bulk_create(SalesItem(sales=sale, product=f"P{i}") for i in range(3))
    return sale


def test_default_throttle_refuses_nothing(rf):
    assert AdminApiSite.throttle(api_site, rf.get("/"), "changelist") is None


def test_throttled_answers_429_with_retry_after():
    response = Throttled(retry_after=30).as_response()
    assert response.status_code == 429 and response["Retry-After"] == "30"
    assert json.loads(response.content) == {
        "error": "throttled",
        "detail": "Too many requests. Wait and try again.",
        "retry_after": 30,
    }
    response = Throttled("Slow down.").as_response({"X-Limit": "120"})
    assert not response.has_header("Retry-After") and response["X-Limit"] == "120"
    assert json.loads(response.content) == {"error": "throttled", "detail": "Slow down."}


def test_rest_throttle_sees_the_url_name_after_authentication(token_client, throttled, client):
    response = token_client.get(SALES)
    assert response.status_code == 429 and response["Retry-After"] == "30"
    assert response.json()["error"] == "throttled"
    assert token_client.get("/api/v1/").status_code == 200
    assert token_client.delete(SALES).status_code == 429  # before the method check
    assert throttled == [("changelist", False), ("index", False), ("changelist", False)]
    client.defaults.pop("HTTP_AUTHORIZATION")
    assert client.get(SALES).status_code == 401 and len(throttled) == 3


def test_mcp_throttle_sees_the_tool_name_and_is_audited(rf, superuser, throttled, caplog):
    request = rf.post("/mcp/")
    request.user = superuser
    with caplog.at_level(logging.INFO, logger="admin_api_mcp.audit"):
        refused = mcp_site.call_tool(request, "list_models", {})
        allowed = mcp_site.call_tool(request, "describe_model", {"model": "testapp.sales"})
    assert refused.is_error and refused.data == {
        "error": "throttled",
        "status": 429,
        "detail": "Too many requests. Wait and try again.",
        "retry_after": 30,
    }
    assert not allowed.is_error
    assert throttled == [("list_models", True), ("describe_model", True)]
    assert [r.audit["outcome"] for r in caplog.records] == ["throttled", "ok"]


def test_action_pks_are_capped_at_max_page_size(client, superuser, sale, monkeypatch):
    monkeypatch.setattr(api_site, "max_page_size", 2)
    client.force_login(superuser)
    pks = list(Sales.objects.bulk_create(Sales(slug=f"S-{i}", client=sale.client) for i in (2, 3)))

    def preview(payload):
        response = client.post(f"{SALES}actions/mark_posted/", payload, content_type="application/json")
        return response.status_code, response.json()

    status, body = preview({"pks": [sale.pk, pks[0].pk, pks[1].pk]})
    assert (status, body) == (
        400,
        {"error": "invalid_json", "detail": "At most 2 records per call; run the action again for the rest."},
    )
    assert preview({"pks": [sale.pk, pks[0].pk]})[1]["count"] == 2
    assert preview({"all": True})[1]["count"] == 3


def test_detail_lists_at_most_max_page_size_inline_rows(client, superuser, sale, monkeypatch):
    client.force_login(superuser)
    monkeypatch.setattr(api_site, "max_page_size", 3)
    body = client.get(f"{SALES}{sale.pk}/").json()
    assert len(body["inlines"]["items"]) == 3 and "inlines_more" not in body
    monkeypatch.setattr(api_site, "max_page_size", 2)
    body = client.get(f"{SALES}{sale.pk}/").json()
    assert [row["product"] for row in body["inlines"]["items"]] == ["P0", "P1"]
    assert body["inlines_more"] == {"items": 1}
