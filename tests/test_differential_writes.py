"""Differential writes: one payload per case through the HTML admin, REST and MCP, results compared.

Each channel writes inside a rolled-back savepoint; the saved rows, inline rows, LogEntry rows and validation
errors it leaves must equal the HTML admin's.
"""

import datetime
import json
from decimal import Decimal

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.db import transaction

from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.mixins import MCP_NOTE
from tests.testapp.models import Client, Sales, SalesItem, Tag
from tests.urls import api_site

INLINE = "items"  # SalesAdmin's inline prefix in the HTML form and the API payload


@pytest.fixture
def ahmed(db):
    """The client every payload points at."""
    return Client.objects.create(name="Ahmed")


@pytest.fixture
def sale(ahmed):
    """An existing sale with two inline rows, for the update cases."""
    s = Sales.objects.create(slug="S-1", client=ahmed, value=Decimal(200), status="draft")
    SalesItem.objects.create(sales=s, product="Cheese", quantity=1, price=Decimal(100))
    SalesItem.objects.create(sales=s, product="Milk", quantity=1, price=Decimal(100))
    return s


def html_post_data(payload, obj):
    """The admin change-form POST for an API payload: flat fields plus the inline management form."""
    data = {key: value for key, value in payload.items() if key != "inlines"}
    rows = payload.get("inlines", {}).get(INLINE, [])
    existing = [row for row in rows if "pk" in row]
    for index, row in enumerate(existing + [row for row in rows if "pk" not in row]):
        for key, value in row.items():
            if key == "pk":
                data[f"{INLINE}-{index}-id"] = value
                data[f"{INLINE}-{index}-sales"] = obj.pk
            elif key == "_delete":
                data[f"{INLINE}-{index}-DELETE"] = "on"
            else:
                data[f"{INLINE}-{index}-{key}"] = value
    data |= {
        f"{INLINE}-TOTAL_FORMS": len(rows),
        f"{INLINE}-INITIAL_FORMS": len(existing),
        f"{INLINE}-MIN_NUM_FORMS": 0,
        f"{INLINE}-MAX_NUM_FORMS": 1000,
    }
    return data


def saved_state():
    """Sales, inline and LogEntry rows without primary keys, which differ between channels."""
    sales = [
        (s.slug, s.date, s.client.name, s.status, s.value, sorted(t.name for t in s.tags.all()))
        for s in Sales.objects.order_by("slug")
    ]
    items = sorted(SalesItem.objects.values_list("sales__slug", "product", "quantity", "price"))
    logs = [
        (e.action_flag, e.get_change_message(), e.object_repr, e.content_type.model, e.user.username)
        for e in LogEntry.objects.order_by("pk")
    ]
    return {"sales": sales, "items": items, "logs": logs}


def html_errors(context):
    """The form and inline formset errors the HTML admin renders, in the API envelope's shape."""
    form = context["adminform"].form
    errors = {
        "fields": {key: list(msgs) for key, msgs in form.errors.items() if key != "__all__"},
        "non_field_errors": list(form.non_field_errors()),
        "inlines": {},
    }
    for inline in context["inline_admin_formsets"]:
        formset = inline.formset
        rows = {
            index: {("non_field_errors" if key == "__all__" else key): list(msgs) for key, msgs in f.errors.items()}
            for index, f in enumerate(formset.forms)
            if f.errors
        }
        errors["inlines"][formset.prefix] = {"rows": rows, "non_form_errors": list(formset.non_form_errors())}
    return errors


def api_errors(body):
    """The API validation envelope with inline rows keyed by form index."""
    inlines = body.get("inlines", {})
    return {
        "fields": body.get("fields", {}),
        "non_field_errors": body.get("non_field_errors", []),
        "inlines": {
            INLINE: {
                "rows": {row["index"]: row["errors"] for row in inlines.get(INLINE, {}).get("rows", [])},
                "non_form_errors": inlines.get(INLINE, {}).get("non_form_errors", []),
            }
        },
    }


def write_html(client, payload, obj):
    """POST the payload's change form to the HTML admin; return ``(saved, errors)``."""
    url = f"/admin/testapp/sales/{obj.pk}/change/" if obj else "/admin/testapp/sales/add/"
    resp = client.post(url, html_post_data(payload, obj))
    if resp.status_code == 302:
        return True, None
    assert resp.status_code == 200, resp.status_code
    return False, html_errors(resp.context)


def write_rest(client, payload, obj):
    """POST (create) or PUT (update) the payload to REST; return ``(saved, errors)``."""
    url = f"/api/v1/testapp/sales/{obj.pk}/" if obj else "/api/v1/testapp/sales/"
    resp = getattr(client, "put" if obj else "post")(url, json.dumps(payload), content_type="application/json")
    body = resp.json()
    if resp.status_code in (200, 201):
        return True, None
    assert resp.status_code == 400 and body["error"] == "validation_failed", body
    return False, api_errors(body)


def write_mcp(request, payload, obj):
    """Call MCP ``create_object`` or ``update_object`` with the payload; return ``(saved, errors)``."""
    args = {"model": "testapp.sales", "data": payload} | ({"pk": obj.pk} if obj else {})
    result = AdminMcpSite(api_site).call_tool(request, "update_object" if obj else "create_object", args)
    if not result.is_error:
        return True, None
    assert result.data["error"] == "validation_failed", result.data
    return False, api_errors(result.data)


@pytest.fixture
def channels(client, rf, superuser):
    """Write one payload through each channel; return ``{channel: (saved, errors, saved_state())}``."""
    client.force_login(superuser)
    mcp_request = rf.post("/mcp/")
    mcp_request.user = superuser
    writers = {"html": (write_html, client), "rest": (write_rest, client), "mcp": (write_mcp, mcp_request)}

    def run(payload, obj=None):
        out = {}
        for name, (write, via) in writers.items():
            with transaction.atomic():
                saved, errors = write(via, payload, obj)
                out[name] = (saved, errors, saved_state())
                transaction.set_rollback(True)
        return out

    return run


def assert_same_as_html(results):
    """REST leaves exactly what the HTML admin leaves; MCP too, its LogEntry messages ending in the MCP note."""
    saved, errors, state = results["html"]
    mcp_logs = [(flag, f"{message} {MCP_NOTE}", *rest) for flag, message, *rest in state["logs"]]
    assert results["rest"] == results["html"]
    assert results["mcp"] == (saved, errors, state | {"logs": mcp_logs})


@pytest.mark.django_db
class TestDifferentialWrites:
    def test_create_with_inline_rows_and_tags(self, channels, ahmed):
        """A valid create saves the same sale, inline rows, tags and addition LogEntry on every channel."""
        vip = Tag.objects.create(name="vip")
        payload = {
            "slug": "S-9",
            "date": "2025-03-04",
            "client": ahmed.pk,
            "status": "posted",
            "value": "0",
            "tags": [vip.pk],
            "inlines": {
                INLINE: [
                    {"product": "Cheese", "quantity": 2, "price": "10.00"},
                    {"product": "Milk", "quantity": 3, "price": "1.50"},
                ]
            },
        }
        results = channels(payload)
        assert results["html"] == (
            True,
            None,
            {
                "sales": [("S-9", datetime.date(2025, 3, 4), "Ahmed", "posted", Decimal("24.50"), ["vip"])],
                "items": [("S-9", "Cheese", 2, Decimal("10.00")), ("S-9", "Milk", 3, Decimal("1.50"))],
                "logs": [
                    (
                        ADDITION,
                        "Added. Added sales item “2 x Cheese”. Added sales item “3 x Milk”.",
                        "S-9",
                        "sales",
                        "root",
                    )
                ],
            },
        )
        assert_same_as_html(results)

    def test_update_changes_deletes_and_adds_inline_rows(self, channels, sale):
        """A valid update of fields and inline rows (change, delete, add) leaves the same rows and change LogEntry."""
        cheese, milk = sale.items.order_by("pk")
        payload = {
            "slug": "S-1b",
            "date": "2025-01-01",
            "client": sale.client.pk,
            "status": "posted",
            "value": "200.00",
            "tags": [],
            "inlines": {
                INLINE: [
                    {"pk": cheese.pk, "product": "Cheese", "quantity": 5, "price": "100.00"},
                    {"pk": milk.pk, "product": "Milk", "quantity": 1, "price": "100.00", "_delete": True},
                    {"product": "Butter", "quantity": 1, "price": "50.00"},
                ]
            },
        }
        results = channels(payload, sale)
        assert results["html"] == (
            True,
            None,
            {
                "sales": [("S-1b", datetime.date(2025, 1, 1), "Ahmed", "posted", Decimal("550.00"), [])],
                "items": [("S-1b", "Butter", 1, Decimal("50.00")), ("S-1b", "Cheese", 5, Decimal("100.00"))],
                "logs": [
                    (
                        CHANGE,
                        (
                            "Changed Slug and Status. Added sales item “1 x Butter”. "
                            "Changed Quantity for sales item “5 x Cheese”. Deleted sales item “1 x Milk”."
                        ),
                        "S-1b",
                        "sales",
                        "root",
                    )
                ],
            },
        )
        assert_same_as_html(results)

    def test_invalid_create_reports_the_same_errors_and_saves_nothing(self, channels, ahmed):
        """Field, form-level and inline row errors match the HTML admin's, and no channel writes a row."""
        payload = {
            "slug": "X-1",
            "date": "2025-13-40",
            "status": "posted",
            "value": "0",
            "tags": [],
            "inlines": {INLINE: [{"product": "Cheese", "quantity": -1, "price": "abc"}]},
        }
        results = channels(payload)
        saved, errors, state = results["html"]
        assert not saved and state == {"sales": [], "items": [], "logs": []}
        assert errors == {
            "fields": {"date": ["Enter a valid date."], "client": ["This field is required."]},
            "non_field_errors": ["Slug must start with S-."],
            "inlines": {
                INLINE: {
                    "rows": {
                        0: {
                            "quantity": ["Ensure this value is greater than or equal to 0."],
                            "price": ["Enter a number."],
                        }
                    },
                    "non_form_errors": [],
                }
            },
        }
        assert_same_as_html(results)

    def test_invalid_update_reports_the_same_errors_and_changes_nothing(self, channels, sale):
        """An invalid update of an existing inline row is rejected the same way and leaves the sale untouched."""
        cheese, milk = sale.items.order_by("pk")
        payload = {
            "slug": "S-1",
            "date": "2025-01-01",
            "client": sale.client.pk,
            "status": "draft",
            "value": "",
            "tags": [],
            "inlines": {
                INLINE: [
                    {"pk": cheese.pk, "product": "", "quantity": 1, "price": "100.00"},
                    {"pk": milk.pk, "product": "Milk", "quantity": 1, "price": "100.00"},
                ]
            },
        }
        results = channels(payload, sale)
        saved, errors, state = results["html"]
        assert not saved and state == {
            "sales": [("S-1", datetime.date(2025, 1, 1), "Ahmed", "draft", Decimal("200.00"), [])],
            "items": [("S-1", "Cheese", 1, Decimal("100.00")), ("S-1", "Milk", 1, Decimal("100.00"))],
            "logs": [],
        }
        assert errors == {
            "fields": {"value": ["This field is required."]},
            "non_field_errors": [],
            "inlines": {INLINE: {"rows": {0: {"product": ["This field is required."]}}, "non_form_errors": []}},
        }
        assert_same_as_html(results)
