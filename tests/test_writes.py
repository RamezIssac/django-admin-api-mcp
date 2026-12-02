import json
from contextlib import contextmanager
from decimal import Decimal

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry

from tests.testapp.models import Client, Sales, SalesItem, Tag
from tests.urls import api_site

LIST = "/api/v1/testapp/sales/"


@pytest.fixture
def ahmed(db):
    return Client.objects.create(name="Ahmed")


@pytest.fixture
def sale(ahmed):
    s = Sales.objects.create(slug="S-1", client=ahmed, value=Decimal(200), status="posted")
    SalesItem.objects.create(sales=s, product="Cheese", quantity=1, price=Decimal(100))
    SalesItem.objects.create(sales=s, product="Milk", quantity=1, price=Decimal(100))
    return s


@pytest.fixture
def api(client, superuser):
    client.force_login(superuser)

    def call(method, url, payload=None, raw=None):
        body = raw if raw is not None else json.dumps(payload or {})
        resp = getattr(client, method)(url, data=body, content_type="application/json")
        return resp.status_code, json.loads(resp.content)

    call.client = client
    return call


def obj_url(obj):
    return f"{LIST}{obj.pk}/"


@pytest.mark.django_db
class TestCreate:
    def test_create_with_inline_rows(self, api, ahmed):
        status, body = api(
            "post",
            LIST,
            {
                "slug": "S-9",
                "client": ahmed.pk,
                "inlines": {"items": [{"product": "Cheese", "quantity": 2, "price": "10"}]},
            },
        )
        assert status == 201, body
        sale = Sales.objects.get(slug="S-9")
        assert body["pk"] == sale.pk
        assert body["value"] == "20.00"  # recomputed by the admin's save_related
        assert body["status"] == "draft"  # model default for a missing field
        assert [(i["product"], i["quantity"]) for i in body["inlines"]["items"]] == [("Cheese", 2)]
        assert body["messages"] == [{"level": "info", "text": "Saved S-9"}]
        entry = LogEntry.objects.get(object_id=str(sale.pk))
        assert entry.action_flag == ADDITION

    def test_messages_do_not_leak_into_the_session(self, api, ahmed):
        assert api("post", LIST, {"slug": "S-9", "client": ahmed.pk})[0] == 201
        cookie = api.client.cookies.get("messages")
        assert cookie is None or not cookie.value
        assert "_messages" not in api.client.session

    def test_required_field(self, api, db):
        status, body = api("post", LIST, {"slug": "S-9"})
        assert status == 400 and body["error"] == "validation_failed"
        assert body["fields"] == {"client": ["This field is required."]}

    def test_form_clean_non_field_error(self, api, ahmed):
        status, body = api("post", LIST, {"slug": "X-1", "client": ahmed.pk})
        assert status == 400 and body["non_field_errors"] == ["Slug must start with S-."]
        assert not Sales.objects.exists()

    def test_unknown_and_readonly_keys_rejected(self, api, ahmed):
        status, body = api("post", LIST, {"slug": "S-9", "client": ahmed.pk, "nope": 1, "doubled": 2})
        assert status == 400
        assert set(body["fields"]) == {"nope", "doubled"}

    def test_fk_as_object_and_m2m(self, api, ahmed):
        vip, gold = Tag.objects.create(name="vip"), Tag.objects.create(name="gold")
        status, body = api(
            "post", LIST, {"slug": "S-9", "client": {"pk": ahmed.pk, "str": "Ahmed"}, "tags": [vip.pk, gold.pk]}
        )
        assert status == 201, body
        assert {t["str"] for t in body["tags"]} == {"vip", "gold"}

    def test_inline_row_error_rolls_back_everything(self, api, ahmed):
        status, body = api(
            "post",
            LIST,
            {"slug": "S-9", "client": ahmed.pk, "inlines": {"items": [{"product": "Cheese", "quantity": -1}]}},
        )
        assert status == 400
        rows = body["inlines"]["items"]["rows"]
        assert rows[0]["index"] == 0 and "quantity" in rows[0]["errors"]
        assert not Sales.objects.exists() and not SalesItem.objects.exists()

    def test_invalid_json(self, api, db):
        status, body = api("post", LIST, raw="{nope")
        assert status == 400 and body["error"] == "invalid_json"
        assert api("post", LIST, raw="[1, 2]")[0] == 400

    def test_add_permission(self, client, staff_view_clients, ahmed):
        client.force_login(staff_view_clients)
        resp = client.post("/api/v1/testapp/client/", data="{}", content_type="application/json")
        assert resp.status_code == 403
        assert resp.json()["help"] == "GET /api/v1/ to see what you may do on each model."


@pytest.mark.django_db
class TestUpdate:
    def test_patch_keeps_missing_fields(self, api, sale):
        status, body = api("patch", obj_url(sale), {"slug": "S-1b"})
        assert status == 200, body
        sale.refresh_from_db()
        assert (sale.slug, sale.status, sale.client.name) == ("S-1b", "posted", "Ahmed")
        assert SalesItem.objects.filter(sales=sale).count() == 2  # untouched inline rows kept
        entry = LogEntry.objects.get(object_id=str(sale.pk))
        assert entry.action_flag == CHANGE and "Slug" in entry.get_change_message()

    def test_put_resets_missing_fields_to_defaults(self, api, sale):
        status, body = api("put", obj_url(sale), {"slug": "S-1", "client": sale.client.pk})
        assert status == 200, body
        sale.refresh_from_db()
        assert sale.status == "draft"

    def test_inline_update_delete_add(self, api, sale):
        cheese, milk = SalesItem.objects.filter(sales=sale).order_by("pk")
        status, body = api(
            "patch",
            obj_url(sale),
            {
                "inlines": {
                    "items": [
                        {"pk": cheese.pk, "quantity": 5},
                        {"pk": milk.pk, "_delete": True},
                        {"product": "Butter", "quantity": 1, "price": "50"},
                    ]
                }
            },
        )
        assert status == 200, body
        rows = {r["product"]: r["quantity"] for r in body["inlines"]["items"]}
        assert rows == {"Cheese": 5, "Butter": 1}
        assert body["value"] == "550.00"  # 5*100 + 1*50, via save_related

    def test_unknown_inline_row_pk(self, api, sale):
        status, body = api("patch", obj_url(sale), {"inlines": {"items": [{"pk": 9999, "quantity": 1}]}})
        assert status == 400 and body["inlines"]["items"]["rows"][0]["errors"] == {
            "pk": ["No such row in this inline."]
        }

    def test_unknown_inline(self, api, sale):
        status, body = api("patch", obj_url(sale), {"inlines": {"nope": []}})
        assert status == 400 and "nope" in body["inlines"]

    def test_change_permission(self, client, staff_view_clients, ahmed):
        client.force_login(staff_view_clients)
        resp = client.patch(f"/api/v1/testapp/client/{ahmed.pk}/", data="{}", content_type="application/json")
        assert resp.status_code == 403

    def test_request_is_api_inside_hooks(self, api, sale):
        seen = {}
        from tests.testapp.admin import SalesAdmin

        original = SalesAdmin.save_model

        def spy(self, request, obj, form, change):
            seen["is_api"], seen["method"] = request.is_api, request.method
            return original(self, request, obj, form, change)

        SalesAdmin.save_model = spy
        try:
            assert api("patch", obj_url(sale), {"slug": "S-1c"})[0] == 200
        finally:
            SalesAdmin.save_model = original
        assert seen == {"is_api": True, "method": "POST"}

    def test_update_returns_the_admins_messages(self, api, sale):
        """Messages the admin sends while saving an update come back in the response."""
        status, body = api("patch", obj_url(sale), {"slug": "S-1e"})
        assert status == 200 and body["messages"] == [{"level": "info", "text": "Saved S-1e"}]


@pytest.mark.django_db
class TestPipelineHooks:
    def test_admin_process_changeform_is_used(self, api, ahmed):
        """erp_framework hook point: an admin-defined process_changeform replaces the default."""
        from admin_api_mcp.writes import default_process_changeform
        from tests.testapp.admin import ClientAdmin

        calls = []

        def process_changeform(self, request, obj, change):
            calls.append((request.method, change))
            result = default_process_changeform(self, request, obj, change)
            if result.valid and result.obj.name == "Reject":
                raise AssertionError("must not get here for invalid input")
            return result

        def whole_validation_rejects(self, request, obj, change):
            result = default_process_changeform(self, request, obj, change)
            result.form.add_error(None, "Rejected by whole-changeform validation.")
            result.valid = False
            return result

        ClientAdmin.process_changeform = process_changeform
        try:
            status, body = api("patch", f"/api/v1/testapp/client/{ahmed.pk}/", {"name": "Ali"})
            assert status == 200 and calls == [("POST", True)]
            ClientAdmin.process_changeform = whole_validation_rejects
            status, body = api("patch", f"/api/v1/testapp/client/{ahmed.pk}/", {"name": "Zed"})
            assert status == 400 and body["non_field_errors"] == ["Rejected by whole-changeform validation."]
            ahmed.refresh_from_db()
            assert ahmed.name == "Ali"  # invalid result -> rolled back
        finally:
            del ClientAdmin.process_changeform

    def test_rejection_without_error_message_gets_generic_one(self, api, ahmed):
        from admin_api_mcp.writes import default_process_changeform
        from tests.testapp.admin import ClientAdmin

        def silent_reject(self, request, obj, change):
            result = default_process_changeform(self, request, obj, change)
            result.valid = False
            return result

        ClientAdmin.process_changeform = silent_reject
        try:
            status, body = api("patch", f"/api/v1/testapp/client/{ahmed.pk}/", {"name": "Zed"})
        finally:
            del ClientAdmin.process_changeform
        assert status == 400 and body["non_field_errors"] == ["The change was rejected by validation."]

    def test_reversion_context_is_opened(self, api, sale):
        from tests.testapp.admin import SalesAdmin

        opened = []

        @contextmanager
        def create_revision(self, request):
            opened.append(request.user.username)
            yield

        SalesAdmin.create_revision = create_revision
        try:
            assert api("patch", obj_url(sale), {"slug": "S-1d"})[0] == 200
        finally:
            del SalesAdmin.create_revision
        assert opened == ["root"]

    def test_update_hooks_get_the_changeform_arguments(self, api, sale, monkeypatch):
        """On update, the admin's save hooks and process_changeform get the request, form, formsets and
        ``change=True``, as in the admin's changeform_view."""
        from admin_api_mcp.writes import default_process_changeform
        from tests.testapp.admin import SalesAdmin

        seen = {}

        def spy(name):
            original = getattr(SalesAdmin, name)

            def hook(self, request, *args, **kwargs):
                seen[name] = (request.method, *args, *kwargs.values())
                return original(self, request, *args, **kwargs)

            return hook

        for name in ("save_form", "save_model", "save_related", "construct_change_message"):
            monkeypatch.setattr(SalesAdmin, name, spy(name))

        def process_changeform(self, request, obj, change):
            result = default_process_changeform(self, request, obj, change)
            seen["result_change"] = result.change
            return result

        monkeypatch.setattr(SalesAdmin, "process_changeform", process_changeform, raising=False)
        assert api("patch", obj_url(sale), {"slug": "S-1f"})[0] == 200
        form, formsets = seen["save_form"][1], seen["save_related"][2]
        assert len(formsets) == 1
        assert seen == {
            "save_form": ("POST", form, True),
            "save_model": ("POST", sale, form, True),
            "save_related": ("POST", form, formsets, True),
            "construct_change_message": ("POST", form, formsets, False),
            "result_change": True,
        }

    def test_inlines_shown_on_change_only(self, api, rf, superuser, sale, monkeypatch):
        """Inlines the admin shows only for an existing object are validated, saved and logged on update and dry run."""
        from admin_api_mcp import services
        from tests.testapp.admin import SalesAdmin

        monkeypatch.setattr(
            SalesAdmin, "get_inlines", lambda self, request, obj: self.inlines if obj is not None else []
        )
        cheese = sale.items.order_by("pk").first()
        bad = {"inlines": {"items": [{"pk": cheese.pk, "price": "abc"}]}}
        assert api("patch", obj_url(sale), bad)[0] == 400
        request = rf.post("/")
        request.user, request.is_api = superuser, True
        admin = api_site.get_model_admin("testapp", "sales")
        out = services.update(admin, request, sale.pk, bad, partial=True, dry_run=True)
        assert out["valid"] is False and out["errors"]["inlines"]["items"]["rows"][0]["errors"]["price"]
        status, body = api("patch", obj_url(sale), {"inlines": {"items": [{"pk": cheese.pk, "quantity": 5}]}})
        assert status == 200, body
        cheese.refresh_from_db()
        assert cheese.quantity == 5
        assert "Changed Quantity for sales item" in LogEntry.objects.get(object_id=str(sale.pk)).get_change_message()

    def test_admin_validate_changeform_gets_obj_and_change_on_dry_run(self, rf, superuser, sale, monkeypatch):
        """A dry-run update hands the admin's own validate_changeform the object and ``change=True``."""
        from admin_api_mcp import services
        from admin_api_mcp.writes import validate_changeform
        from tests.testapp.admin import SalesAdmin

        seen = []

        def own(self, request, obj, change):
            seen.append((obj, change))
            return validate_changeform(self, request, obj, change)

        monkeypatch.setattr(SalesAdmin, "validate_changeform", own, raising=False)
        request = rf.post("/")
        request.user, request.is_api = superuser, True
        admin = api_site.get_model_admin("testapp", "sales")
        assert services.update(admin, request, sale.pk, {"slug": "S-1g"}, partial=True, dry_run=True)["valid"]
        assert seen == [(sale, True)]

    @pytest.mark.parametrize("name", ["Basem", ""])
    def test_dry_run_rolls_back_writes_made_during_validation(self, rf, superuser, monkeypatch, name):
        """A form clean() that writes leaves no row after a valid or an invalid dry run."""
        from django import forms

        from admin_api_mcp import services
        from tests.testapp.admin import ClientAdmin

        class WritingForm(forms.ModelForm):
            def clean(self):
                Tag.objects.create(name="from clean")
                return super().clean()

        monkeypatch.setattr(ClientAdmin, "form", WritingForm)
        request = rf.post("/")
        request.user, request.is_api = superuser, True
        admin = api_site.get_model_admin("testapp", "client")
        assert services.create(admin, request, {"name": name}, dry_run=True)["valid"] is bool(name)
        assert not Tag.objects.exists() and not Client.objects.exists()


def test_inline_rows_without_permission_are_rejected_not_ignored(client, db, sale):
    """The HTML admin silently ignores inline rows the user may not add/change; the API reports them."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Permission

    user = get_user_model().objects.create_user("clerk", "c@x.io", "pw", is_staff=True)
    user.user_permissions.add(*Permission.objects.filter(codename__in=["view_sales", "change_sales", "view_salesitem"]))
    client.force_login(user)
    item = sale.items.order_by("pk").first()
    for rows, message in [
        ([{"product": "Milk", "quantity": 1, "price": "5.00"}], "You may not add rows to this inline."),
        ([{"pk": item.pk, "quantity": 7}], "You may not change rows of this inline."),
        ([{"pk": item.pk, "_delete": True}], "You may not delete rows of this inline."),
    ]:
        resp = client.patch(
            obj_url(sale), data=json.dumps({"inlines": {"items": rows}}), content_type="application/json"
        )
        assert resp.status_code == 400, rows
        assert message in resp.content.decode()
    assert sale.items.count() == 2
    item.refresh_from_db()
    assert item.quantity == 1


def test_dry_run_changeform_returns_invalid_without_raising_and_saves_nothing(
    rf, superuser, ahmed, sales_admin, monkeypatch
):
    """``dry_run_changeform`` returns the admin's invalid result and rolls back writes made by its hooks."""
    from admin_api_mcp.writes import dry_run_changeform, validate_changeform

    def validate_and_write(request, obj, change):
        Client.objects.create(name="Written by a hook")
        return validate_changeform(sales_admin, request, obj, change)

    monkeypatch.setattr(sales_admin, "validate_changeform", validate_and_write, raising=False)
    request = rf.post("/", {"slug": "X-1", "client": ahmed.pk, "items-TOTAL_FORMS": "0", "items-INITIAL_FORMS": "0"})
    request.user = superuser

    result = dry_run_changeform(sales_admin, request, None, False)

    assert not result.valid
    assert result.form.non_field_errors() == ["Slug must start with S-."]
    assert list(Client.objects.values_list("name", flat=True)) == ["Ahmed"]
    assert not Sales.objects.exists() and not LogEntry.objects.exists()
