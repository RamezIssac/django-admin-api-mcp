"""Sensitive fields: redacted in REST and MCP output, refused as filters, the placeholder refused as a value."""

import json
from decimal import Decimal

import pytest
from django import forms

import admin_api_mcp
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.sensitive import DEFAULT_SENSITIVE_FIELDS, REDACTED, Redactor
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Sales, SalesItem
from tests.urls import api_site

SALES = "/api/v1/testapp/sales/"
# 2 x PRICE == VALUE: the admin's save_related keeps the value on writes; the dot keeps them out of hex tokens
VALUE, PRICE = Decimal("86435.06"), Decimal("43217.53")
SECRET = "nested-secret-5f1c"


@pytest.fixture
def sale(db):
    sale = Sales.objects.create(slug="S-1", client=Client.objects.create(name="Ahmed"), value=VALUE)
    SalesItem.objects.create(sales=sale, product="Cheese", quantity=2, price=PRICE)
    return sale


@pytest.fixture
def hidden(monkeypatch):
    """Sales redact ``value``, their item rows redact ``price``."""
    monkeypatch.setattr(testadmin.SalesAdmin, "api_sensitive_fields", ("value",), raising=False)
    monkeypatch.setattr(testadmin.SalesItemInline, "api_sensitive_fields", ("price",), raising=False)


@pytest.fixture
def api(client, superuser):
    client.force_login(superuser)

    def call(method, url, payload=None):
        kwargs = {"data": json.dumps(payload), "content_type": "application/json"} if payload is not None else {}
        resp = getattr(client, method)(url, **kwargs)
        return resp.status_code, json.loads(resp.content)

    return call


@pytest.fixture
def mcp(rf, superuser):
    site = AdminMcpSite(api_site)

    def call(name, args):
        request = rf.post("/mcp/")
        request.user = superuser
        result = site.call_tool(request, name, args)
        return result.data, result.is_error

    return call


def assert_hidden(body):
    """Neither the sale's value nor its item's price appears anywhere in ``body``."""
    text = json.dumps(body)
    assert str(VALUE) not in text and str(PRICE) not in text, text


@pytest.fixture
def nested(monkeypatch):
    """The ``doubled`` column returns a JSON value with an ``api_key`` two levels down."""

    @admin_api_mcp.display(description="Doubled")
    def doubled(self, obj):
        return {"label": "ok", "keys": [{"name": "main", "api_key": SECRET}]}

    monkeypatch.setattr(testadmin.SalesAdmin, "doubled", doubled)


# --------------------------------------------------------------------------------------------
# the rule
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    ["password", "Password", "db_password", "secret_key", "client_secret", "access_token", "client__api_key", "apikey"],
)
def test_default_list_matches_whole_name_parts(name, rf):
    assert Redactor(object(), rf.get("/"))(name)


@pytest.mark.parametrize("name", ["secretary", "tokens", "name", "keystone", "api", "passwords_count"])
def test_default_list_leaves_other_names_alone(name, rf):
    assert not Redactor(object(), rf.get("/"))(name)


def test_settings_replace_the_default_list(settings, rf):
    settings.ADMIN_API_SENSITIVE_FIELDS = ["iban"]
    redactor = Redactor(object(), rf.get("/"))
    assert redactor("client_iban") and not redactor("password")
    assert "password" in DEFAULT_SENSITIVE_FIELDS


def test_admin_include_and_exclude_win(rf):
    class Admin:
        api_sensitive_fields = ("value",)
        api_sensitive_exclude = ("token_count",)

    redactor = Redactor(Admin(), rf.get("/"))
    assert redactor("value") and not redactor("token_count") and redactor("token")


def test_getters_win_over_the_attributes(rf):
    request = rf.get("/")

    class Admin:
        api_sensitive_fields = ("value",)

        def get_api_sensitive_fields(self, req):
            assert req is request
            return ("slug",)

        def get_api_sensitive_exclude(self, req):
            return ("password",)

    redactor = Redactor(Admin(), request)
    assert redactor("slug") and not redactor("value") and not redactor("password")


def test_redact_covers_every_nesting_level(rf):
    redactor = Redactor(object(), rf.get("/"))
    value = {"name": "a", "token": "t", "meta": {"auth": [{"password": "p", "user": "u"}, "x"], "secret": {"k": 1}}}
    assert redactor.redact(value) == {
        "name": "a",
        "token": REDACTED,
        "meta": {"auth": [{"password": REDACTED, "user": "u"}, "x"], "secret": REDACTED},
    }
    assert redactor.redact([{"api_key": "k"}, 3]) == [{"api_key": REDACTED}, 3]


def test_holds_placeholder_at_any_level(rf):
    redactor = Redactor(object(), rf.get("/"))
    assert redactor.holds_placeholder(REDACTED, "token")
    assert redactor.holds_placeholder({"a": [{"secret": REDACTED}]}, "data")
    assert not redactor.holds_placeholder(REDACTED, "name")
    assert not redactor.holds_placeholder({"a": [{"note": REDACTED}, REDACTED]}, "data")


def test_without_a_request_only_the_attributes_count(rf):
    class Admin:
        api_sensitive_fields = ("value",)

        def get_api_sensitive_fields(self, req):
            return req.user  # raises without a request

    assert Redactor(Admin(), None)("value")


# --------------------------------------------------------------------------------------------
# REST and MCP output
# --------------------------------------------------------------------------------------------
def test_rest_detail_and_inline_rows_are_redacted(api, sale, hidden):
    status, body = api("get", f"{SALES}{sale.pk}/")
    assert status == 200, body
    assert body["value"] == REDACTED and body["slug"] == "S-1"
    assert [(row["product"], row["price"]) for row in body["inlines"]["items"]] == [("Cheese", REDACTED)]
    assert_hidden(body)


def test_sentinels_show_without_redaction(api, sale):
    _status, body = api("get", f"{SALES}{sale.pk}/")
    text = json.dumps(body)
    assert str(VALUE) in text and str(PRICE) in text


def test_nested_json_keys_are_redacted_in_detail_and_list(api, mcp, sale, nested):
    expected = {"label": "ok", "keys": [{"name": "main", "api_key": REDACTED}]}
    _status, detail = api("get", f"{SALES}{sale.pk}/")
    _status, rows = api("get", SALES)
    _status, columnar = api("get", f"{SALES}?_shape=columnar")
    out, err = mcp("get_object", {"model": "testapp.sales", "id": sale.pk})
    assert not err and detail["doubled"] == rows["results"][0]["doubled"] == out["doubled"] == expected
    assert columnar["rows"][0][columnar["columns"].index("doubled")] == expected
    assert SECRET not in json.dumps([detail, rows, columnar, out])


def test_rest_list_is_redacted_in_both_shapes(api, sale, hidden):
    _status, body = api("get", SALES)
    assert [(r["slug"], r["value"]) for r in body["results"]] == [("S-1", REDACTED)]
    _status, body = api("get", f"{SALES}?_shape=columnar")
    assert body["rows"][0][body["columns"].index("value")] == REDACTED
    assert_hidden(body)


def test_mcp_get_object_and_list_objects_are_redacted(mcp, sale, hidden):
    out, err = mcp("get_object", {"model": "testapp.sales", "id": sale.pk})
    assert not err and out["value"] == REDACTED and out["inlines"]["items"][0]["price"] == REDACTED
    out, err = mcp("list_objects", {"model": "testapp.sales"})
    assert not err and out["rows"][0][out["columns"].index("value")] == REDACTED
    assert_hidden(out)


def test_write_result_is_redacted(mcp, sale, hidden):
    out, err = mcp("update_object", {"model": "testapp.sales", "id": sale.pk, "data": {"status": "posted"}})
    assert not err, out
    assert out["object"]["value"] == REDACTED and out["object"]["inlines"]["items"][0]["price"] == REDACTED


def test_history_carries_no_values(api, mcp, sale, hidden):
    out, err = mcp("update_object", {"model": "testapp.sales", "id": sale.pk, "data": {"slug": "S-77"}})
    assert not err, out
    _status, rest = api("get", f"{SALES}{sale.pk}/history/")
    out, err = mcp("get_history", {"model": "testapp.sales", "id": sale.pk})
    assert not err and [e["action"] for e in rest["history"]] == ["changed"]
    assert_hidden([rest, out])


def test_redaction_adds_no_queries(mcp, sale, hidden, django_assert_num_queries):
    with django_assert_num_queries(4):  # object, client, tags, items
        out, _err = mcp("get_object", {"model": "testapp.sales", "id": sale.pk})
    assert out["value"] == REDACTED


def test_describe_model_and_schema_carry_no_values(api, mcp, sale, hidden):
    out, err = mcp("describe_model", {"model": "testapp.sales", "id": sale.pk})
    assert not err, out
    status, body = api("get", f"{SALES}schema/")
    assert status == 200
    assert_hidden([out, body])


# --------------------------------------------------------------------------------------------
# filters and writes
# --------------------------------------------------------------------------------------------
def test_a_redacted_field_is_no_filter(api, sale, hidden, settings):
    status, body = api("get", f"{SALES}?value__gte=4000")
    assert status == 400 and body["detail"] == "Filtering by value__gte not allowed"
    settings.ADMIN_API_SENSITIVE_FIELDS = ["notes"]
    status, body = api("get", f"{SALES}?client__notes__startswith=x")
    assert status == 400 and body["error"] == "bad_lookup"
    assert api("get", f"{SALES}?status=draft")[0] == 200


def test_the_placeholder_is_refused_as_a_value(api, sale, monkeypatch):
    monkeypatch.setattr(testadmin.SalesAdmin, "api_sensitive_fields", ("slug",), raising=False)
    monkeypatch.setattr(testadmin.SalesItemInline, "api_sensitive_fields", ("product",), raising=False)
    item = sale.items.get()
    payload = {"slug": REDACTED, "inlines": {"items": [{"pk": item.pk, "product": REDACTED}]}}
    status, body = api("patch", f"{SALES}{sale.pk}/", payload)
    assert status == 400 and body["error"] == "validation_failed", body
    assert body["fields"]["slug"] == ["This is the redacted placeholder: send a new value or leave the field out."]
    assert body["inlines"]["items"]["rows"][0]["errors"]["product"]
    sale.refresh_from_db()
    assert sale.slug == "S-1"


def test_the_placeholder_is_refused_inside_a_json_value(api, sale, monkeypatch):
    class Form(testadmin.SalesForm):
        extra = forms.JSONField(required=False)

    monkeypatch.setattr(testadmin.SalesAdmin, "form", Form)
    status, body = api("patch", f"{SALES}{sale.pk}/", {"extra": {"keys": [{"api_key": REDACTED}]}})
    assert status == 400 and body["fields"]["extra"], body
    assert api("patch", f"{SALES}{sale.pk}/", {"extra": {"keys": [{"api_key": "new"}]}})[0] == 200


def test_a_redacted_column_is_no_sort(api, mcp, sale, hidden):
    for o in ("4", "-4", "0.5"):  # value, and doubled whose admin_order_field is value
        status, body = api("get", f"{SALES}?o={o}")
        assert status == 400 and body["detail"].startswith("Ordering by "), (o, body)
    _, schema = api("get", f"{SALES}schema/")
    sortable = {c["name"]: c["sortable"] for c in schema["columns"]}
    assert sortable["value"] is False and sortable["doubled"] is False and sortable["slug"] is True
    out, err = mcp("list_objects", {"model": "testapp.sales", "ordering": "value"})
    assert err and out["detail"].endswith("Sortable columns: id, client, date, slug, status."), out
    assert api("get", f"{SALES}?o=-0")[0] == 200
