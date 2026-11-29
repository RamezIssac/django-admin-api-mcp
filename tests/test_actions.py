import json
from decimal import Decimal

import pytest
from django.contrib.admin.models import DELETION, LogEntry

from tests.testapp.models import Client, Sales

URL = "/api/v1/testapp/sales/actions/"


@pytest.fixture
def sales(db):
    c = Client.objects.create(name="Ahmed")
    return [
        Sales.objects.create(slug=f"S-{i}", client=c, value=Decimal(v), status="draft")
        for i, v in enumerate(["100", "2000", "3000"], start=1)
    ]


@pytest.fixture
def api(client, superuser):
    client.force_login(superuser)

    def post(name, payload, query=""):
        resp = client.post(f"{URL}{name}/{query}", data=json.dumps(payload), content_type="application/json")
        return resp.status_code, json.loads(resp.content)

    return post


@pytest.mark.django_db
class TestActions:
    def test_run_on_selected_pks(self, api, sales):
        status, body = api("mark_posted", {"pks": [sales[0].pk, sales[1].pk], "confirm": True})
        assert status == 200, body
        assert body == {
            "action": "mark_posted",
            "count": 2,
            "messages": [{"level": "info", "text": "2 posted."}],
            "result": None,
        }
        assert sorted(Sales.objects.filter(status="posted").values_list("slug", flat=True)) == ["S-1", "S-2"]

    def test_all_with_changelist_filters(self, api, sales):
        status, body = api("mark_posted", {"all": True, "confirm": True}, query="?band=high")
        assert status == 200 and body["count"] == 2
        assert set(Sales.objects.filter(status="posted").values_list("slug", flat=True)) == {"S-2", "S-3"}

    def test_api_queryset_limits_selection(self, api, sales):
        hidden = Sales.objects.create(slug="HIDDEN", client=sales[0].client)
        status, body = api("mark_posted", {"pks": [hidden.pk]})
        assert status == 400 and body["error"] == "nothing_selected"

    def test_http_response_action_is_rolled_back(self, client, superuser, sales):
        from tests.testapp.admin import SalesAdmin

        twin = SalesAdmin.api_export_csv
        del SalesAdmin.api_export_csv
        try:
            client.force_login(superuser)
            Sales.objects.update(status="posted")
            payload = {"all": True, "confirm": True}
            resp = client.post(f"{URL}export_csv/", data=json.dumps(payload), content_type="application/json")
        finally:
            SalesAdmin.api_export_csv = twin
        assert resp.status_code == 400 and json.loads(resp.content)["error"] == "action_not_supported"
        assert not Sales.objects.filter(status="draft").exists()  # side effect rolled back

    def test_api_twin_returns_data(self, api, sales):
        status, body = api("export_csv", {"pks": [sales[1].pk, sales[0].pk], "confirm": True})
        assert status == 200 and body["result"] == {"rows": [{"slug": "S-1"}, {"slug": "S-2"}]}

    def test_delete_selected_completes(self, api, sales):
        status, body = api("delete_selected", {"pks": [sales[0].pk], "confirm": True})
        assert status == 200, body
        assert not Sales.objects.filter(pk=sales[0].pk).exists()
        assert LogEntry.objects.filter(action_flag=DELETION).count() == 1
        assert "Successfully deleted 1" in body["messages"][0]["text"]

    def test_permission_denied_inside_action(self, api, sales):
        status, body = api("boom", {"pks": [sales[0].pk], "confirm": True})
        assert status == 403 and body["detail"] == "nope"

    def test_unknown_action(self, api, sales):
        assert api("nope", {"pks": [sales[0].pk]})[0] == 404

    def test_nothing_selected(self, api, sales):
        assert api("mark_posted", {})[1]["error"] == "nothing_selected"

    def test_allowed_permissions_filter(self, client, sales):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission

        user = get_user_model().objects.create_user("viewer", "v@x.io", "pw", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_sales"))
        client.force_login(user)
        resp = client.post(
            f"{URL}mark_posted/", data=json.dumps({"pks": [sales[0].pk]}), content_type="application/json"
        )
        assert resp.status_code == 404  # mark_posted requires change permission
        resp = client.post(
            f"{URL}reopen/", data=json.dumps({"pks": [sales[0].pk], "confirm": True}), content_type="application/json"
        )
        assert resp.status_code == 404  # no declared permissions: change is required

    def test_one_declared_permission_is_enough_for_the_user(self, client, superuser, sales, monkeypatch):
        """As in the admin, the user needs one declared permission; the token needs a scope for each."""
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission

        from admin_api_mcp.models import ApiToken
        from tests.testapp.admin import SalesAdmin

        monkeypatch.setattr(SalesAdmin.mark_posted, "allowed_permissions", ("change", "delete"))
        user = get_user_model().objects.create_user("editor", "e@x.io", "pw", is_staff=True)
        user.user_permissions.add(*Permission.objects.filter(codename__in=["view_sales", "change_sales"]))
        client.force_login(user)
        payload = json.dumps({"pks": [sales[0].pk]})
        assert client.post(f"{URL}mark_posted/", data=payload, content_type="application/json").status_code == 200
        client.logout()
        raw = ApiToken.objects.create_token(superuser, "t", scopes=["testapp.sales:change"])[1]
        resp = client.post(
            f"{URL}mark_posted/", data=payload, content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {raw}"
        )
        assert resp.status_code == 404

    def test_api_actions_twin(self, api, sales):
        from tests.testapp.admin import SalesAdmin

        SalesAdmin.api_actions = ["mark_posted"]
        try:
            assert api("boom", {"pks": [sales[0].pk]})[0] == 404
            assert api("mark_posted", {"pks": [sales[0].pk], "confirm": True})[0] == 200
        finally:
            del SalesAdmin.api_actions

    def test_schema_lists_actions(self, client, superuser, sales):
        client.force_login(superuser)
        body = json.loads(client.get("/api/v1/testapp/sales/schema/").content)
        actions = {a["name"]: a for a in body["actions"]}
        assert {"delete_selected", "mark_posted", "export_csv", "boom"} <= set(actions)
        assert actions["export_csv"]["api_twin"] is True and actions["mark_posted"]["api_twin"] is False
        assert actions["delete_selected"]["description"] == "Delete selected sales"


@pytest.mark.django_db
def test_unknown_action_is_named_in_the_error(api, sales):
    """The 404 for an action the user may not run names it."""
    status, body = api("nope", {"pks": [sales[0].pk]})
    assert status == 404 and body["detail"] == "No action 'nope' (or no permission)."


def test_delete_preview_names_the_action_and_deletes_nothing(api, sales):
    """``delete_selected`` without confirm returns the action, the count and the admin's delete data, and deletes nothing."""
    status, body = api("delete_selected", {"pks": [sales[0].pk]})
    assert status == 200, body
    assert (body["action"], body["count"], body["confirm_required"]) == ("delete_selected", 1, True)
    assert body["preview"]["model_count"] == {"sales": 1} and body["preview"]["can_delete"] is True
    assert Sales.objects.count() == 3


@pytest.mark.django_db
def test_preview_runs_nothing_and_names_the_objects(api, sales):
    """Without confirm an action previews: its description, count and the selected objects, and nothing changes."""
    status, body = api("mark_posted", {"pks": [sales[1].pk, sales[0].pk]})
    assert status == 200, body
    assert body == {
        "action": "mark_posted",
        "description": "Mark as posted",
        "count": 2,
        "objects": [{"pk": sales[0].pk, "str": "S-1"}, {"pk": sales[1].pk, "str": "S-2"}],
        "confirm_required": True,
    }
    assert not Sales.objects.filter(status="posted").exists()


@pytest.mark.django_db
def test_preview_names_the_first_objects_and_counts_the_rest(api, sales, monkeypatch):
    """A large selection names the first ``PREVIEW_OBJECTS`` objects and counts the others under ``more``."""
    monkeypatch.setattr("admin_api_mcp.actions.PREVIEW_OBJECTS", 2)
    status, body = api("mark_posted", {"all": True})
    assert status == 200, body
    assert [o["str"] for o in body["objects"]] == ["S-1", "S-2"] and body["more"] == 1 and body["count"] == 3


@pytest.mark.django_db
def test_preview_checks_permissions_and_the_selection(api, sales):
    """A preview refuses what the run would refuse: unknown actions and empty selections."""
    assert api("nope", {"pks": [sales[0].pk]})[0] == 404
    assert api("mark_posted", {"pks": [999]})[1]["error"] == "nothing_selected"


@pytest.mark.django_db
def test_confirm_must_be_a_boolean(api, sales):
    """``"confirm": "yes"`` is refused, not read as a yes."""
    status, body = api("delete_selected", {"pks": [sales[0].pk], "confirm": "yes"})
    assert status == 400 and body["error"] == "invalid_json"
    assert Sales.objects.count() == 3
