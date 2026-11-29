"""Smoke test: admin_api_mcp over django-erp-framework admins (`api_tests`: Order with OrderLine inline)."""

import json
from decimal import Decimal

from api_tests.models import Customer, Item, Order, OrderLine
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from admin_api_mcp.models import ApiToken

LIST = "/api/v1/api_tests/order/"


def make_fixtures(cls):
    """Create a superuser, a customer and two items on the test class."""
    cls.user = get_user_model().objects.create_superuser("admin", "a@x.io", "pw")
    stamp = {"owner": cls.user, "lastmod_user": cls.user, "lastmod": timezone.now()}
    cls.customer = Customer.objects.create(name="Test Customer", slug="c1", **stamp)
    cls.widget = Item.objects.create(name="Widget", slug="i1", **stamp)
    cls.gadget = Item.objects.create(name="Gadget", slug="i2", **stamp)


def order_data(customer, widget, gadget):
    """Return a create payload for an order with two lines (2 x 50 + 1 x 30)."""
    return {
        "slug": "INV-1",
        "date": "2025-04-01T09:00:00+00:00",
        "customer": customer.pk,
        "inlines": {
            "lines": [
                {"item": widget.pk, "quantity": "2", "price": "50"},
                {"item": gadget.pk, "quantity": "1", "price": "30"},
            ]
        },
    }


class ErpApiSmoke(TestCase):
    """The REST flow with a bearer token: registry, schema, create, search, detail, patch, delete."""

    @classmethod
    def setUpTestData(cls):
        """Create the fixtures and a token."""
        make_fixtures(cls)
        _, cls.raw = ApiToken.objects.create_token(cls.user, "smoke")

    def call(self, method, url, payload=None):
        """Send one request with the token, print it and return (status, body)."""
        kwargs = {"HTTP_AUTHORIZATION": f"Bearer {self.raw}"}
        if method == "get":
            resp = self.client.get(url, **kwargs)
        else:
            resp = getattr(self.client, method)(
                url, data=json.dumps(payload or {}), content_type="application/json", **kwargs
            )
        body = json.loads(resp.content) if resp.content else None
        print(f"\n{method.upper()} {url} -> {resp.status_code}\n{json.dumps(body, indent=1)[:1500]}")
        return resp.status_code, body

    def test_end_to_end(self):
        """Run the whole REST flow against the erp admin site."""
        status, registry = self.call("get", "/api/v1/")
        self.assertEqual(status, 200)
        self.assertIn("order", {m["model"] for a in registry["apps"] for m in a["models"]})

        status, schema = self.call("get", f"{LIST}schema/")
        self.assertEqual(status, 200)
        self.assertEqual(schema["form"]["inlines"][0]["prefix"], "lines")

        status, created = self.call("post", LIST, order_data(self.customer, self.widget, self.gadget))
        self.assertEqual(status, 201, created)
        order = Order.objects.get(pk=created["pk"])
        self.assertEqual(order.lines.count(), 2)
        self.assertEqual(order.owner, self.user)
        self.assertEqual(order.value, Decimal("130.00"))  # post_save recomputes it from the lines

        status, listing = self.call("get", f"{LIST}?q=INV")
        self.assertEqual(status, 200)
        self.assertEqual(listing["count"], 1)

        status, detail = self.call("get", f"{LIST}{order.pk}/")
        self.assertEqual(status, 200)
        rows = detail["inlines"]["lines"]
        self.assertEqual(len(rows), 2)

        widget_row = next(r for r in rows if r["item"]["pk"] == self.widget.pk)
        gadget_row = next(r for r in rows if r["item"]["pk"] == self.gadget.pk)
        status, patched = self.call(
            "patch",
            f"{LIST}{order.pk}/",
            {
                "notes": "via api",
                "inlines": {
                    "lines": [{"pk": widget_row["pk"], "quantity": "5"}, {"pk": gadget_row["pk"], "_delete": True}]
                },
            },
        )
        self.assertEqual(status, 200, patched)
        order.refresh_from_db()
        self.assertEqual(order.notes, "via api")
        lines = OrderLine.objects.filter(order=order)
        self.assertEqual([(line.item_id, line.quantity) for line in lines], [(self.widget.pk, Decimal(5))])

        status, preview = self.call("get", f"{LIST}{order.pk}/delete-preview/")
        self.assertEqual(status, 200)
        self.assertTrue(preview["can_delete"])
        status, _ = self.call("delete", f"{LIST}{order.pk}/")
        self.assertEqual(status, 200)
        self.assertFalse(Order.objects.filter(pk=order.pk).exists())


class ErpMcpSmoke(TestCase):
    """The same flow through MCP: the official client, in-process, against erp_mcp_site."""

    @classmethod
    def setUpTestData(cls):
        """Create the fixtures and an MCP token."""
        make_fixtures(cls)
        _, cls.raw = ApiToken.objects.create_token(cls.user, "smoke-mcp", kind="mcp")

    def test_agent_session(self):
        """Describe, dry run, create, update, search and delete an order as an agent would."""
        from asgiref.sync import async_to_sync, sync_to_async
        from django.contrib.admin.models import LogEntry
        from erp_framework.api import erp_mcp_site
        from mcp.client import Client as McpClient

        from admin_api_mcp.mcp.server import build_server
        from admin_api_mcp.mcp.stdio import StdioRequestFactory

        server = build_server(erp_mcp_site, StdioRequestFactory(erp_mcp_site, raw_token=self.raw))
        log = []
        model = "api_tests.order"

        @sync_to_async
        def counts():
            """Count orders, lines and LogEntry rows."""
            return Order.objects.count(), OrderLine.objects.count(), LogEntry.objects.count()

        async def call(c, name, args):
            """Call one tool, print it and return its structured content."""
            result = await c.call_tool(name, args)
            log.append((name, result.is_error))
            print(
                f"\n{name} {json.dumps(args)[:200]} -> error={result.is_error}\n"
                f"{json.dumps(result.structured_content, indent=1)[:1200]}"
            )
            return result.structured_content

        async def session():
            """Run the agent session and collect each step's result."""
            async with McpClient(server, mode="auto") as c:
                out = {}
                described = await call(c, "describe_model", {"model": model})
                self.assertIn("lines", described["input_schema"]["create"]["properties"]["inlines"]["properties"])
                data = order_data(self.customer, self.widget, self.gadget)
                out["dry"] = await call(c, "create_object", {"model": model, "data": data, "dry_run": True})
                out["after_dry_run"] = await counts()
                out["created"] = await call(c, "create_object", {"model": model, "data": data})
                order_id = out["created"]["object"]["id"]
                rows = out["created"]["object"]["inlines"]["lines"]
                gadget = next(r for r in rows if r["item"]["id"] == self.gadget.pk)
                out["updated"] = await call(
                    c,
                    "update_object",
                    {
                        "model": model,
                        "id": order_id,
                        "data": {"inlines": {"lines": [{"id": gadget["id"], "_delete": True}]}},
                    },
                )
                out["listed"] = await call(c, "list_objects", {"model": model, "search": "INV"})
                out["preview"] = await call(c, "delete_object", {"model": model, "id": order_id})
                out["deleted"] = await call(c, "delete_object", {"model": model, "id": order_id, "confirm": True})
                return out

        out = async_to_sync(session)()
        self.assertEqual([err for _, err in log], [False] * len(log), log)
        self.assertTrue(out["dry"]["valid"])
        self.assertEqual(out["after_dry_run"], (0, 0, 0))  # nothing left behind by the dry run
        self.assertEqual(out["created"]["object"]["value"], "130.00")
        self.assertEqual(len(out["updated"]["object"]["inlines"]["lines"]), 1)
        self.assertEqual(out["listed"]["count"], 1)
        self.assertTrue(out["preview"]["confirm_required"])
        self.assertTrue(out["deleted"]["deleted"])
        self.assertFalse(Order.objects.exists())
