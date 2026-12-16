"""The SDK-free MCP tool layer, driven through AdminMcpSite.call_tool."""

import json
from decimal import Decimal

import pytest
from django.contrib import admin
from django.contrib.admin import RelatedFieldListFilter
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType

from admin_api_mcp import AdminApiSite, services
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.models import ApiToken
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Sales, SalesItem, Voucher
from tests.urls import api_site


@pytest.fixture
def mcp():
    return AdminMcpSite(api_site)


@pytest.fixture
def call(rf, superuser, mcp):
    def do(name, args=None, *, user=superuser, site=mcp, scopes=None):
        request = rf.post("/mcp/")
        request.user = user
        if scopes is not None:
            request.api_token = ApiToken.objects.create_token(user, "t", scopes=scopes)[0]
        result = site.call_tool(request, name, args or {})
        return result.data, result.is_error

    return do


@pytest.fixture
def data(db):
    ahmed = Client.objects.create(name="Ahmed")
    sales = [
        Sales.objects.create(slug=f"S-{i}", client=ahmed, value=Decimal(100 * i), status="posted" if i % 2 else "draft")
        for i in range(1, 6)
    ]
    SalesItem.objects.create(sales=sales[0], product="Cheese", quantity=1, price=Decimal(100))
    testadmin.SAVE_LOG.clear()
    testadmin.ON_COMMIT_LOG.clear()
    return {"client": ahmed, "sales": sales}


# --------------------------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------------------------
def test_tools_catalogue(mcp):
    names = [t.name for t in mcp.get_tools()]
    assert names == [
        "list_models",
        "describe_model",
        "list_objects",
        "resolve_entities",
        "get_object",
        "get_history",
        "create_object",
        "update_object",
        "delete_object",
        "run_action",
        "run_view",
        "client_statement",  # @admin_api_mcp.view(mcp_tool=...)
        "post_sale",
    ]
    ro = AdminMcpSite(api_site, read_only=True)
    assert [t.name for t in ro.get_tools()] == [
        "list_models",
        "describe_model",
        "list_objects",
        "resolve_entities",
        "get_object",
        "get_history",
        "run_view",
        "client_statement",  # post_sale writes: hidden
    ]


def test_run_view_on_a_read_only_site_is_a_read_tool(mcp):
    """A read-only site hides write views: its run_view is annotated read-only and takes no write arguments."""
    ro = AdminMcpSite(api_site, read_only=True).get_tool("run_view")
    assert ro.annotations == {"readOnlyHint": True, "openWorldHint": False}
    assert list(ro.input_schema["properties"]) == ["model", "parents", "view", "id", "pk", "params"]
    assert ro.input_schema["required"] == ["model", "view"]
    assert "writes=true" not in ro.description and "dry_run" not in ro.description
    assert ro.description.endswith("Views with detail=true run on one record (give id).")
    rw = mcp.get_tool("run_view")
    assert rw.annotations == {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False}
    assert list(rw.input_schema["properties"])[-2:] == ["dry_run", "confirm_token"]
    assert (
        rw.description == ro.description + " Views with writes=true change data: use dry_run=true first to check them."
    )
    assert (ro.name, ro.title, ro.handler, ro.writes) == (rw.name, rw.title, rw.handler, False)


def test_run_view_runs_a_read_view_on_a_read_only_site(call, data):
    """The read-only run_view runs read views and refuses a write view by name."""
    ro = AdminMcpSite(api_site, read_only=True)
    out, err = call("run_view", {"model": "testapp.client", "view": "names", "params": {"prefix": "Ah"}}, site=ro)
    assert not err and out["result"]["names"] == ["Ahmed"]
    out, err = call("run_view", {"model": "testapp.sales", "view": "post", "id": data["sales"][1].pk}, site=ro)
    assert err and out["error"] == "not_found"


def test_list_models(call, data):
    out, err = call("list_models")
    assert not err
    models = {m["model"]: m for m in out["models"]}
    assert "testapp.sales" in models and "testapp.client" in models
    assert "testapp.tag" not in models  # mcp_enabled = False
    assert "testapp.secret" not in models  # api_enabled = False
    assert "admin_api_mcp.apitoken" not in models
    assert models["testapp.client"]["description"] == "Customers. Sales point to a client."


def test_get_mcp_description_hook(rf, superuser, monkeypatch):
    request = rf.get("/")
    request.user = superuser
    admin = api_site.get_api_admin(testadmin.ClientAdmin(Client, testadmin.site))
    monkeypatch.setattr(type(admin), "get_mcp_description", lambda self, request: "From the hook.")
    assert AdminMcpSite(api_site).get_model_description(admin, request) == "From the hook."


def test_mcp_description_attribute_still_works(rf, superuser):
    request = rf.get("/")
    mcp = AdminMcpSite(api_site)
    plain = type("PlainAdmin", (), {"mcp_description": lambda self, request: "Callable."})()
    assert mcp.get_model_description(plain, request) == "Callable."
    assert mcp.get_model_description(type("NoDescription", (), {})(), request) is None


def test_list_models_read_only_perms(call, data):
    out, _ = call("list_models", site=AdminMcpSite(api_site, read_only=True))
    sales = {m["model"]: m for m in out["models"]}["testapp.sales"]
    assert sales["can"] == ["view"] and "actions" not in sales


def test_list_models_says_what_the_user_may_do(call, data):
    out, _ = call("list_models")
    sales = {m["model"]: m for m in out["models"]}["testapp.sales"]
    assert sales["can"] == ["view", "add", "change", "delete"]
    assert sales["actions"] == ["delete_selected", "mark_posted", "export_csv", "boom", "reopen"]

    clerk = get_user_model().objects.create_user("clerk", "c@x.io", "pw", is_staff=True)
    clerk.user_permissions.add(*Permission.objects.filter(codename__in=["view_sales", "add_client"]))
    out, _ = call("list_models", user=clerk)
    models = {m["model"]: m for m in out["models"]}
    assert models["testapp.sales"]["can"] == ["view"]
    assert models["testapp.sales"]["actions"] == ["export_csv"]  # the others need change
    assert models["testapp.client"]["can"] == ["add"] and "actions" not in models["testapp.client"]
    clerk.user_permissions.add(Permission.objects.get(codename="view_client"))
    clerk = get_user_model().objects.get(pk=clerk.pk)  # drop the permission cache
    out, _ = call("list_models", user=clerk)
    assert "actions" not in {m["model"]: m for m in out["models"]}["testapp.client"]  # no action allowed

    out, _ = call("list_models", scopes=["testapp.sales:view", "testapp.sales:change"])
    sales = {m["model"]: m for m in out["models"]}["testapp.sales"]
    assert sales["can"] == ["view", "change"] and "delete_selected" not in sales["actions"]
    out, _ = call("describe_model", {"model": "testapp.sales"}, scopes=["testapp.sales:view"])
    assert out["can"] == ["view"]


def test_describe_model(call, data):
    out, err = call("describe_model", {"model": "testapp.sales"})
    assert not err
    assert out["model"] == "testapp.sales" and out["id_field"] == "id"
    assert {c["name"] for c in out["columns"]} >= {"slug", "status", "doubled"}
    status_filter = next(f for f in out["filters"] if f["title"] == "status")
    assert {"display": "Posted", "params": {"status__exact": "posted"}} in status_filter["choices"]
    assert out["input_schema"]["create"]["required"] == ["slug", "client"]
    assert {a["name"] for a in out["actions"]} >= {"mark_posted", "delete_selected"}
    assert out["per_page"] == {"default": 25, "max": 500}


def _client_filter(call, **kwargs):
    """The 'client' filter of describe_model on sales."""
    out, err = call("describe_model", {"model": "testapp.sales"}, **kwargs)
    assert not err, out
    return next(f for f in out["filters"] if f["title"] == "client")


def test_describe_model_names_a_large_filter_without_its_choices(call, data):
    """A filter with more choices than filter_max_choices returns its parameters, the kind of record and a hint."""
    Client.objects.bulk_create(Client(name=f"A{i:04}") for i in range(2000))
    out, err = call("describe_model", {"model": "testapp.sales"})
    assert not err, out
    assert next(f for f in out["filters"] if f["title"] == "client") == {
        "title": "client",
        "parameters": ["client__id__exact", "client__isnull"],
        "name": "client",
        "model": "testapp.client",
        "hint": "More than 50 choices. Find the client with resolve_entities and pass its ID as 'client__id__exact'.",
    }
    status_filter = next(f for f in out["filters"] if f["title"] == "status")
    assert {"display": "Posted", "params": {"status__exact": "posted"}} in status_filter["choices"]
    assert len(json.dumps(out)) < 12_000


def test_describe_model_lists_choices_up_to_the_cap(call, data, mcp):
    """filter_max_choices choices are listed in full, one more is not; None lists every choice."""
    Client.objects.create(name="Amal")  # Django shows a relation filter from two related records up
    mcp.filter_max_choices = 3
    assert [c["display"] for c in _client_filter(call)["choices"]] == ["All", "Ahmed", "Amal"]
    Client.objects.create(name="Aziz")
    assert "choices" not in _client_filter(call)
    assert "More than 3 choices." in _client_filter(call)["hint"]
    mcp.filter_max_choices = None
    assert [c["display"] for c in _client_filter(call)["choices"]] == ["All", "Ahmed", "Amal", "Aziz"]


def test_a_large_filter_reads_only_the_choices_it_lists(call, data, mcp, monkeypatch):
    """Past the cap the filter's remaining choices are not built."""
    built = []
    choices = RelatedFieldListFilter.choices

    def counting(self, changelist):
        """Count each choice the filter yields."""
        for choice in choices(self, changelist):
            built.append(choice)
            yield choice

    monkeypatch.setattr(RelatedFieldListFilter, "choices", counting)
    Client.objects.bulk_create(Client(name=f"A{i}") for i in range(20))
    mcp.filter_max_choices = 5
    assert "choices" not in _client_filter(call)
    assert len(built) == 6


def test_a_large_filter_over_records_resolve_entities_cannot_find_asks_for_the_value(call, data, mcp, monkeypatch):
    """Without a search on the related kind of record the hint names the parameter only."""
    Client.objects.create(name="Amal")
    mcp.filter_max_choices = 1
    monkeypatch.setattr(testadmin.ClientAdmin, "search_fields", [])
    assert _client_filter(call) == {
        "title": "client",
        "parameters": ["client__id__exact", "client__isnull"],
        "hint": "More than 1 choices. Pass the value as 'client__id__exact'.",
    }
    monkeypatch.undo()
    mcp.resolve_excluded_models = ("testapp.client",)
    assert _client_filter(call)["hint"] == "More than 1 choices. Pass the value as 'client__id__exact'."


def test_a_large_filter_that_is_not_a_relation_asks_for_the_value(call, data, mcp):
    """A filter over plain values has no kind of record to resolve."""
    mcp.filter_max_choices = 2
    out, _ = call("describe_model", {"model": "testapp.sales"})
    assert next(f for f in out["filters"] if f["title"] == "status") == {
        "title": "status",
        "parameters": ["status__exact", "status__isnull"],
        "hint": "More than 2 choices. Pass the value as 'status__exact'.",
    }


def test_rest_schema_keeps_every_filter_choice(client, superuser, data):
    """The REST schema has no cap on filter choices."""
    Client.objects.bulk_create(Client(name=f"A{i}") for i in range(60))
    client.force_login(superuser)
    filters = client.get("/api/v1/testapp/sales/schema/").json()["filters"]
    assert len(next(f for f in filters if f["title"] == "client")["choices"]) == 62


def test_describe_model_with_an_id_describes_that_record(call, data, monkeypatch):
    """With an id, input_schema is the update schema of that record (its per-object read-only
    fields), and no create schema."""

    def get_readonly_fields(self, request, obj=None):
        return ["badge", "doubled", *(["status"] if obj is not None and obj.status == "posted" else [])]

    monkeypatch.setattr(testadmin.SalesAdmin, "get_readonly_fields", get_readonly_fields)
    posted, draft = data["sales"][0], data["sales"][1]
    out, err = call("describe_model", {"model": "testapp.sales", "id": posted.pk})
    assert not err and out["input_schema"]["create"] is None
    assert "status" not in out["input_schema"]["update"]["properties"]
    out, _ = call("describe_model", {"model": "testapp.sales", "id": draft.pk})
    assert "status" in out["input_schema"]["update"]["properties"]


def test_describe_hidden_model(call, data):
    out, err = call("describe_model", {"model": "testapp.tag"})
    assert err and out["error"] == "not_found"


# --------------------------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------------------------
def test_list_objects_columnar_filters_ordering(call, data, django_assert_num_queries):
    with django_assert_num_queries(4):  # filter choices, 2 counts, rows
        out, err = call(
            "list_objects",
            {"model": "testapp.sales", "filters": {"status__exact": "posted"}, "ordering": ["-slug"], "per_page": 2},
        )
    assert not err, out
    assert out["count"] == 3 and out["pages"] == 2 and out["per_page"] == 2
    assert out["columns"][:2] == ["id", "slug"]
    assert [row[1] for row in out["rows"]] == ["S-5", "S-3"]
    assert "next" not in out

    out, _ = call("list_objects", {"model": "testapp.sales", "ordering": "-slug", "per_page": 2, "page": 2})
    assert [row[1] for row in out["rows"]] == ["S-3", "S-2"]


ROW_CAP_HINT = (
    "list_objects pages through the first 3 records of a query. For totals, counts or groupings run a report "
    "(a view under 'views' in list_models); to find records, add filters or search."
)


def test_list_objects_caps_paging_of_a_large_query(call, data, mcp):
    """Past list_max_rows a query reports only the reachable pages, adds a hint, and refuses deeper pages."""
    assert AdminMcpSite.list_max_rows == 1000
    mcp.list_max_rows = 3
    out, err = call("list_objects", {"model": "testapp.sales", "ordering": "slug", "per_page": 2})
    assert not err, out
    assert (out["count"], out["pages"], out["hint"]) == (5, 2, ROW_CAP_HINT)
    out, err = call("list_objects", {"model": "testapp.sales", "ordering": "slug", "per_page": 2, "page": 2})
    assert not err and [row[1] for row in out["rows"]] == ["S-3", "S-4"]
    out, err = call("list_objects", {"model": "testapp.sales", "per_page": 2, "page": 3})
    assert err and out["error"] == "invalid_arguments" and out["detail"] == ROW_CAP_HINT

    mcp.list_max_rows = 4
    out, err = call("list_objects", {"model": "testapp.sales", "per_page": 2, "page": 3})
    assert err and out["error"] == "invalid_arguments"
    out, err = call("list_objects", {"model": "testapp.sales", "per_page": 4})
    assert not err and (out["pages"], len(out["rows"])) == (1, 4)


def test_list_objects_under_the_row_cap_or_without_one_pages_everything(call, data, mcp):
    mcp.list_max_rows = 5
    out, err = call("list_objects", {"model": "testapp.sales", "per_page": 2, "page": 3})
    assert not err and (out["count"], out["pages"], len(out["rows"])) == (5, 3, 1) and "hint" not in out
    mcp.list_max_rows = None
    out, err = call("list_objects", {"model": "testapp.sales", "per_page": 1, "page": 5})
    assert not err and out["pages"] == 5 and "hint" not in out


def test_list_objects_search_and_bad_args(call, data):
    out, _ = call("list_objects", {"model": "testapp.sales", "search": "S-4"})
    assert out["count"] == 1
    out, err = call("list_objects", {"model": "testapp.sales", "ordering": ["badge"]})
    assert err and out["error"] == "invalid_arguments" and "Sortable columns" in out["detail"]
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"q": "x"}})
    assert err and out["detail"] == "'q' is not a filter; pass the 'search' argument."
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"all": ""}})
    assert err and out["detail"] == (
        "'all' is not a filter; list_objects returns one page; pass 'page' and 'per_page' for the others."
    )
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"nope__exact": 1}})
    assert err and out["error"] == "bad_lookup"
    out, err = call("list_objects", {"model": "sales"})
    assert err and out["error"] == "bad_model"
    out, err = call("list_objects", {})
    assert err and out["error"] == "invalid_arguments"


def test_lookups_on_hidden_fields_are_refused(call, data, monkeypatch):
    """A free-form lookup on a field the API does not show is refused (a prefix oracle on secrets)."""
    Client.objects.filter(pk=data["client"].pk).update(notes="pin 4711")
    monkeypatch.setattr(testadmin.ClientAdmin, "api_fields", ["name"], raising=False)
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"notes__startswith": "pin 4"}})
    assert err and out["error"] == "bad_lookup", out
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"name__startswith": "Ah"}})
    assert not err and out["count"] == 1


def test_lookups_follow_api_lookup_fields(call, data, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_fields", ["name"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_lookup_fields", ["notes"], raising=False)
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"notes__startswith": "x"}})
    assert not err and out["count"] == 0
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"name__startswith": "Ah"}})
    assert err and out["error"] == "bad_lookup"


def test_lookups_on_change_form_fields_are_allowed(call, data, monkeypatch):
    """Fields shown only on the change form (UserAdmin's add_fieldsets pattern) stay filterable."""
    monkeypatch.setattr(testadmin.ClientAdmin, "api_fields", ["name"], raising=False)
    monkeypatch.setattr(
        testadmin.ClientAdmin,
        "get_fieldsets",
        lambda self, request, obj=None: [(None, {"fields": ["name"] if obj is None else ["name", "notes"]})],
    )
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"notes__startswith": "x"}})
    assert not err and out["count"] == 0


def test_lookups_on_shown_fields_are_allowed(call, data):
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"value__gte": 300, "slug__startswith": "S"}})
    assert not err and out["count"] == 3


LOOKUPS_HELP = (
    "Filter with a parameter of describe_model's 'filters', or with '<field>__<operator>' on one of: client, date, "
    "id, slug, status, value. Operators: exact, in, gt, gte, lt, lte, isnull, icontains, istartswith."
)


def test_describe_model_lists_the_free_lookups(call, data):
    """describe_model names the fields a '<field>__<operator>' filter may start from, with their types."""
    out, err = call("describe_model", {"model": "testapp.sales"})
    assert not err and out["lookups"] == {
        "fields": {
            "client": "related",
            "date": "date",
            "id": "integer",
            "slug": "string",
            "status": "string",
            "value": "decimal",
        },
        "operators": ["exact", "in", "gt", "gte", "lt", "lte", "isnull", "icontains", "istartswith"],
    }
    assert list(out).index("lookups") == list(out).index("filters") + 1


def test_lookups_leave_to_many_relations_out(call, data, monkeypatch):
    """A many-to-many field and a relation another model points here are filters of list_filter only."""
    out, _ = call("describe_model", {"model": "testapp.sales"})
    assert "tags" not in out["lookups"]["fields"]
    monkeypatch.setattr(testadmin.ClientAdmin, "api_lookup_fields", ["name", "sales"], raising=False)
    out, _ = call("describe_model", {"model": "testapp.client"})
    assert out["lookups"]["fields"] == {"name": "string"}


@pytest.mark.parametrize(
    "filters, slugs",
    [
        ({"date__gte": "2025-02-01", "date__lt": "2025-04-01"}, ["S-2", "S-3"]),
        ({"date__exact": "2025-05-01"}, ["S-5"]),
        ({"value__gt": 300, "value__lte": 500}, ["S-4", "S-5"]),
        ({"slug__in": "S-1,S-4"}, ["S-1", "S-4"]),
        ({"slug__icontains": "s-2"}, ["S-2"]),
        ({"slug__istartswith": "s-"}, ["S-1", "S-2", "S-3", "S-4", "S-5"]),
        ({"date__isnull": True}, []),
        ({"id": 0}, []),
    ],
)
def test_every_listed_operator_filters(call, data, filters, slugs):
    """Each operator of describe_model's lookups works in list_objects, alone or combined."""
    for month, sale in enumerate(data["sales"], 1):
        Sales.objects.filter(pk=sale.pk).update(date=f"2025-{month:02}-01")
    out, err = call("list_objects", {"model": "testapp.sales", "filters": filters, "per_page": 10})
    assert not err, out
    assert [row[1] for row in out["rows"]] == slugs


def test_related_lookups_take_ids(call, data):
    """A related field's lookup takes the record's ID, one or several."""
    other = Client.objects.create(name="Amal")
    Sales.objects.create(slug="S-9", client=other)
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"client": other.pk}})
    assert not err and [row[1] for row in out["rows"]] == ["S-9"]
    both = f"{other.pk},{data['client'].pk}"
    out, err = call("list_objects", {"model": "testapp.sales", "filters": {"client__in": both}, "per_page": 10})
    assert not err and out["count"] == 6


def test_lookups_leave_redacted_and_hidden_fields_out(call, data, monkeypatch):
    """A redacted field or one the API does not show is not listed as a lookup."""
    sensitive = lambda self, request: ["value"] if request.is_mcp else []
    monkeypatch.setattr(testadmin.SalesAdmin, "get_api_sensitive_fields", sensitive, raising=False)
    out, _ = call("describe_model", {"model": "testapp.sales"})
    assert "value" not in out["lookups"]["fields"] and "slug" in out["lookups"]["fields"]
    monkeypatch.setattr(testadmin.ClientAdmin, "api_fields", ["name"], raising=False)
    out, _ = call("describe_model", {"model": "testapp.client"})
    assert out["lookups"]["fields"] == {"id": "integer", "name": "string"}


def test_a_bad_filter_answers_with_the_allowed_lookups(call, data, monkeypatch):
    """An unknown, hidden or malformed filter gets the lookup fields and operators, and no other field name."""
    for filters in ({"nope__exact": 1}, {"slug__nope": "x"}, {"date__gte": "October 2026"}):
        out, err = call("list_objects", {"model": "testapp.sales", "filters": filters})
        assert err and out == {
            "error": "bad_lookup",
            "status": 400,
            "detail": "Invalid filter, ordering or page parameter.",
            "help": LOOKUPS_HELP,
        }
    monkeypatch.setattr(testadmin.ClientAdmin, "api_fields", ["name"], raising=False)
    out, err = call("list_objects", {"model": "testapp.client", "filters": {"notes__startswith": "pin 4"}})
    assert err and out["detail"] == "Filtering by notes__startswith not allowed"
    assert "on one of: id, name. Operators" in out["help"] and "notes" not in out["help"]


def test_a_bad_filter_of_run_action_answers_with_the_allowed_lookups(call, data):
    """run_action's filters are the changelist's: a bad one gets the same help."""
    args = {"model": "testapp.sales", "action": "mark_posted", "all": True, "filters": {"nope__exact": 1}}
    out, err = call("run_action", args)
    assert err and out["error"] == "bad_lookup" and out["help"] == LOOKUPS_HELP


def test_ordering_accepts_the_record_id(call, data):
    """'id', 'pk' or the primary key's name sorts on the record ID, alone or after other columns."""
    ids = [sale.pk for sale in data["sales"]]

    def listed(ordering):
        """The IDs list_objects returns in this ordering."""
        out, err = call("list_objects", {"model": "testapp.sales", "ordering": ordering, "per_page": 10})
        assert not err, out
        return [row[0] for row in out["rows"]]

    assert listed(["-id"]) == ids[::-1]
    assert listed("-pk") == ids[::-1]
    assert listed(["id"]) == ids
    Sales.objects.filter(pk=ids[0]).update(slug="S-9")  # the default order is by slug
    assert listed(["id"]) == ids and listed(None) == [*ids[1:], ids[0]]
    # posted: S-9 (ids[0]), S-3, S-5; draft: S-2, S-4
    assert listed(["status", "-id"]) == [ids[3], ids[1], ids[4], ids[2], ids[0]]
    assert listed(["-status", "id", "-slug"]) == [ids[0], ids[2], ids[4], ids[1], ids[3]]


def test_the_default_order_asks_the_admin_with_the_request(call, data, monkeypatch):
    """Without an 'ordering' argument the changelist calls the admin's get_ordering with the request."""
    Client.objects.create(name="Amal")
    monkeypatch.setattr(testadmin.ClientAdmin, "get_api_queryset", lambda self, request: Client.objects.all())
    by_channel = lambda self, request: ["name"] if request.is_mcp else ["-name"]
    monkeypatch.setattr(testadmin.ClientAdmin, "get_ordering", by_channel)
    out, err = call("list_objects", {"model": "testapp.client"})
    assert not err and [row[1] for row in out["rows"]] == ["Ahmed", "Amal"]
    out, err = call("list_objects", {"model": "testapp.client", "ordering": ["-id"]})
    assert not err and [row[1] for row in out["rows"]] == ["Amal", "Ahmed"]


def test_ordering_on_a_named_primary_key(rf, superuser, db):
    """A primary key that is not called 'id' sorts under its own name and under 'id'."""
    vouchers = admin.AdminSite(name="voucher_admin")
    vouchers.register(Voucher, admin.ModelAdmin)
    voucher_mcp = AdminMcpSite(AdminApiSite(vouchers, name="voucher_api"), name="voucher_mcp")
    Voucher.objects.bulk_create([Voucher(code="B", title="x"), Voucher(code="A", title="y"), Voucher(code="C")])
    request = rf.post("/mcp/")
    request.user = superuser
    for name in ("-code", "-id", "-pk"):
        result = voucher_mcp.call_tool(request, "list_objects", {"model": "testapp.voucher", "ordering": [name]})
        assert not result.is_error, result.data
        assert [row[0] for row in result.data["rows"]] == ["C", "B", "A"], name


def test_ordering_errors_name_the_id_with_the_sortable_columns(call, data):
    """A column that cannot sort is refused with 'id' and the sortable columns."""
    out, err = call("list_objects", {"model": "testapp.sales", "ordering": ["badge"]})
    assert err and out["detail"] == (
        "Cannot order by 'badge'. Sortable columns: id, client, date, doubled, slug, status, value."
    )
    out, err = call("list_objects", {"model": "testapp.sales", "ordering": ["--id"]})
    assert err and out["detail"].startswith("Cannot order by '-id'.")


def test_rest_orders_by_the_primary_key(client, superuser, data):
    """REST takes 'pk' as an ?o= entry, and reads past it nothing."""
    client.force_login(superuser)
    ids = [sale.pk for sale in data["sales"]]

    def listed(order):
        """The pks REST returns for ?o=order."""
        results = client.get("/api/v1/testapp/sales/", {"o": order, "_per_page": 10}).json()["results"]
        return [row["pk"] for row in results]

    assert listed("-pk") == ids[::-1]
    assert listed("pk") == ids
    assert listed("3.-pk.0") == [ids[3], ids[1], ids[4], ids[2], ids[0]]  # column 3 is status
    assert listed("--pk") == ids  # not an entry: the default order, by slug
    assert client.get("/api/v1/testapp/sales/schema/").json()["ordering"]["format"] == (
        "dot-separated order_index values, prefix '-' for descending, e.g. '2.-0'; 'pk' sorts on the primary key"
    )


def test_get_object(call, data, django_assert_num_queries):
    sale = data["sales"][0]
    with django_assert_num_queries(4):  # object, client, tags, items
        out, err = call("get_object", {"model": "testapp.sales", "pk": sale.pk})
    assert not err and out["slug"] == "S-1" and len(out["inlines"]["items"]) == 1
    out, err = call("get_object", {"model": "testapp.sales", "pk": 999})
    assert err and out["error"] == "not_found" and out["status"] == 404


# --------------------------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------------------------
def test_create_and_update(call, data):
    payload = {"slug": "S-9", "client": data["client"].pk, "inlines": {"items": [{"product": "Milk", "price": "7"}]}}
    out, err = call("create_object", {"model": "testapp.sales", "data": payload})
    assert not err, out
    assert out["object"]["slug"] == "S-9" and out["messages"] == [{"level": "info", "text": "Saved S-9"}]
    pk = out["object"]["id"]
    assert LogEntry.objects.filter(object_id=str(pk)).count() == 1

    out, err = call("update_object", {"model": "testapp.sales", "pk": pk, "data": {"status": "posted"}})
    assert not err and out["object"]["status"] == "posted"


def test_update_and_detail_view_load_the_object_once(call, data, monkeypatch):
    """update_object and a detail run_view hand the object they loaded and checked to the service,
    which does not fetch it again."""
    loaded = []
    get_object = services.get_object

    def counting(model_admin, request, object_id):
        loaded.append(str(object_id))
        return get_object(model_admin, request, object_id)

    monkeypatch.setattr(services, "get_object", counting)
    sale, client = data["sales"][0], data["client"]
    out, err = call("update_object", {"model": "testapp.sales", "id": sale.pk, "data": {"status": "draft"}})
    assert not err and out["object"]["status"] == "draft"
    assert loaded == [str(sale.pk)]
    loaded.clear()
    out, err = call("run_view", {"model": "testapp.client", "view": "statement", "id": client.pk})
    assert not err and out["id"] == client.pk and out["result"]["total"] == "1500.00"
    assert loaded == [str(client.pk)]


def test_validation_error_envelope(call, data):
    out, err = call("create_object", {"model": "testapp.sales", "data": {"slug": "X-1", "client": data["client"].pk}})
    assert err
    assert out["error"] == "validation_failed" and out["status"] == 400
    assert out["non_field_errors"] == ["Slug must start with S-."]


def test_dry_run_create_validates_and_saves_nothing(call, data, django_capture_on_commit_callbacks):
    payload = {"slug": "S-9", "client": data["client"].pk, "inlines": {"items": [{"product": "Milk", "price": "7"}]}}
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        out, err = call("create_object", {"model": "testapp.sales", "data": payload, "dry_run": True})
    assert not err, out
    assert out == {"dry_run": True, "valid": True, "note": "Valid. Nothing was saved; totals come with the real write."}
    assert not Sales.objects.filter(slug="S-9").exists()
    assert not SalesItem.objects.filter(product="Milk").exists()
    assert not LogEntry.objects.exists()
    assert testadmin.SAVE_LOG == []  # save_model is not called
    assert callbacks == [] and testadmin.ON_COMMIT_LOG == []


def test_dry_run_invalid_is_not_an_error(call, data):
    out, err = call(
        "create_object",
        {"model": "testapp.sales", "data": {"slug": "X-1", "client": data["client"].pk}, "dry_run": True},
    )
    assert not err
    assert out == {"dry_run": True, "valid": False, "errors": {"non_field_errors": ["Slug must start with S-."]}}


def test_dry_run_update(call, data):
    sale = data["sales"][0]
    out, err = call(
        "update_object", {"model": "testapp.sales", "pk": sale.pk, "data": {"status": "draft"}, "dry_run": True}
    )
    assert not err and out["valid"] and "object" not in out
    sale.refresh_from_db()
    assert sale.status == "posted"


def test_delete_needs_confirm(call, data):
    sale = data["sales"][1]
    out, err = call("delete_object", {"model": "testapp.sales", "pk": sale.pk})
    assert not err and out["deleted"] is False and out["confirm_required"] is True
    assert out["preview"]["can_delete"] is True
    assert Sales.objects.filter(pk=sale.pk).exists()
    out, err = call("delete_object", {"model": "testapp.sales", "pk": sale.pk, "confirm": True})
    assert not err and out == {"deleted": True, "object": {"id": sale.pk, "label": "S-2"}}
    assert not Sales.objects.filter(pk=sale.pk).exists()


def test_delete_selected_needs_confirm(call, data, mcp):
    assert mcp.get_tool("run_action").input_schema["properties"]["confirm"]["default"] is False
    args = {"model": "testapp.sales", "action": "delete_selected", "ids": [s.pk for s in data["sales"][:2]]}
    out, err = call("run_action", args)
    assert not err and out["confirm_required"] is True and out["count"] == 2
    assert out["note"] == "Nothing was deleted. Call again with confirm=true to delete."
    assert out["preview"]["model_count"] == {"sales": 2, "sales items": 1} and out["preview"]["can_delete"] is True
    assert Sales.objects.count() == 5
    out, err = call("run_action", {**args, "confirm": True})
    assert not err and out["count"] == 2 and "confirm_required" not in out
    assert sorted(Sales.objects.values_list("slug", flat=True)) == ["S-3", "S-4", "S-5"]


def test_run_action_confirm_must_be_a_boolean(call, data):
    """A non-boolean confirm (the string "true") is refused, not read as a truthy yes to delete."""
    args = {"model": "testapp.sales", "action": "delete_selected", "ids": [data["sales"][0].pk], "confirm": "true"}
    out, err = call("run_action", args)
    assert err and out["error"] == "invalid_arguments" and out["detail"] == "'confirm' has the wrong type."
    assert Sales.objects.count() == 5


def test_delete_selected_twin_previews_without_delete_data(call, data, monkeypatch):
    def api_delete_selected(request, queryset):
        return {"kept": queryset.count()}

    monkeypatch.setattr(testadmin.SalesAdmin, "api_delete_selected", staticmethod(api_delete_selected), raising=False)
    args = {"model": "testapp.sales", "action": "delete_selected", "ids": [data["sales"][0].pk]}
    out, err = call("run_action", args)
    assert not err and "preview" not in out and out["note"] == "Nothing ran. Call again with confirm=true to run it."
    out, err = call("run_action", {**args, "confirm": True})
    assert not err and out["result"] == {"kept": 1} and "confirm_required" not in out


def test_delete_selected_preview_follows_filters(call, data):
    args = {"model": "testapp.sales", "action": "delete_selected", "all": True, "filters": {"status__exact": "draft"}}
    out, err = call("run_action", args)
    assert not err and out["count"] == 2 and out["preview"]["model_count"] == {"sales": 2}
    assert Sales.objects.count() == 5


def test_run_action(call, data):
    drafts = [s.pk for s in data["sales"] if s.status == "draft"]
    args = {"model": "testapp.sales", "action": "mark_posted", "pks": drafts}
    out, err = call("run_action", args)
    assert not err and out["confirm_required"] is True and "confirm_token" not in out
    assert out["objects"] == [{"id": pk, "label": f"S-{i}"} for pk, i in zip(drafts, (2, 4))]
    assert Sales.objects.filter(status="draft").count() == 2
    out, err = call("run_action", {**args, "confirm": True})
    assert not err and out["count"] == 2 and out["messages"][0]["text"] == "2 posted."
    assert not Sales.objects.filter(status="draft").exists()


def test_run_action_all_with_filters(call, data):
    out, err = call(
        "run_action",
        {
            "model": "testapp.sales",
            "action": "export_csv",
            "all": True,
            "filters": {"status__exact": "draft"},
            "confirm": True,
        },
    )
    assert not err and [r["slug"] for r in out["result"]["rows"]] == ["S-2", "S-4"]


def test_read_only_site_rejects_writes(call, data):
    ro = AdminMcpSite(api_site, read_only=True)
    out, err = call("delete_object", {"model": "testapp.sales", "pk": data["sales"][0].pk, "confirm": True}, site=ro)
    assert err and out["error"] == "unknown_tool"
    out, _ = call("describe_model", {"model": "testapp.sales"}, site=ro)
    assert out["actions"] == [] and out["input_schema"] == {"create": None, "update": None}


def test_excluded_tools_profile(call, data):
    qa = AdminMcpSite(api_site, read_only=True, excluded_tools=["get_history", "client_statement"])
    assert [t.name for t in qa.get_tools()] == [
        "list_models",
        "describe_model",
        "list_objects",
        "resolve_entities",
        "get_object",
        "run_view",
    ]
    out, err = call("get_history", {"model": "testapp.sales", "id": data["sales"][0].pk}, site=qa)
    assert err and out["error"] == "unknown_tool"


# --------------------------------------------------------------------------------------------
# permissions
# --------------------------------------------------------------------------------------------
def test_permissions_and_scopes(call, data, superuser):
    clerk = get_user_model().objects.create_user("clerk", "c@x.io", "pw", is_staff=True)
    clerk.user_permissions.add(Permission.objects.get(codename="view_sales"))
    out, err = call("create_object", {"model": "testapp.sales", "data": {"slug": "S-9"}}, user=clerk)
    assert err and out["error"] == "permission_denied"
    out, _ = call("list_models", user=clerk)
    assert [m["model"] for m in out["models"]] == ["testapp.sales"]

    out, err = call(
        "update_object",
        {"model": "testapp.sales", "pk": data["sales"][0].pk, "data": {}},
        scopes=["testapp.sales:view"],
    )
    assert err and out["error"] == "permission_denied"
    out, err = call("list_objects", {"model": "testapp.client"}, scopes=["testapp.sales:view"])
    assert err and out["error"] == "permission_denied"
    assert out["help"] == "Call list_models to see what you may do on each model."
    out, err = call("run_action", {"model": "testapp.sales", "action": "mark_posted", "all": True}, user=clerk)
    assert err and out["error"] == "not_found" and out["help"].startswith("Call list_models")
    out, err = call("get_object", {"model": "testapp.sales", "pk": 404}, user=clerk)
    assert err and out["error"] == "not_found" and "help" not in out


def test_non_staff_rejected(call, data, plain_user):
    out, err = call("list_models", user=plain_user)
    assert err and out["error"] == "permission_denied" and "help" not in out  # list_models refuses too


def test_request_flags_and_unexpected_errors(rf, superuser, data):
    from admin_api_mcp.mcp import ToolSpec

    seen = {}

    def spy(site, request, args):
        seen.update(is_api=request.is_api, is_mcp=request.is_mcp, is_dry_run=request.is_dry_run)
        raise RuntimeError("boom")

    class SpySite(AdminMcpSite):
        def get_tools(self, request=None):
            return [ToolSpec(name="spy", title="Spy", description="", input_schema={}, handler=spy)]

    request = rf.post("/mcp/")
    request.user = superuser
    result = SpySite(api_site).call_tool(request, "spy", {})
    assert seen == {"is_api": True, "is_mcp": True, "is_dry_run": False}
    assert result.is_error and result.data == {
        "error": "server_error",
        "status": 500,
        "detail": "The request failed; see the server log.",
    }


def test_every_call_is_audited_without_payloads(call, data, caplog, superuser):
    caplog.set_level("INFO", logger="admin_api_mcp.audit")
    out, err = call(
        "update_object",
        {"model": "testapp.client", "pk": data["client"].pk, "data": {"name": "s3cret"}, "dry_run": True},
        scopes=["testapp.client:change"],
    )
    call("get_object", {"model": "testapp.sales", "pk": 404})
    first, second = (r.audit for r in caplog.records if r.name == "admin_api_mcp.audit")
    assert (
        first["channel"] == "MCP"
        and first["operation"] == "update_object"
        and first["user"] == superuser.pk
        and first["dry_run"] is True
    )
    assert first["token"] and first["ip"] == "127.0.0.1" and first["model"] == "testapp.client"
    assert not err and first["outcome"] == "ok", out
    assert second["outcome"] == "not_found" and second["pk"] == 404
    assert "s3cret" not in caplog.text


def test_audit_lines_cannot_be_forged_and_name_deletes(call, data, caplog):
    caplog.set_level("INFO", logger="admin_api_mcp.audit")
    call("get_object", {"model": "x\nMCP 'delete_object' user=1", "pk": 1})
    call("delete_object", {"model": "testapp.sales", "pk": data["sales"][0].pk, "confirm": True})
    lines = [r.getMessage() for r in caplog.records if r.name == "admin_api_mcp.audit"]
    assert len(lines) == 2 and "\n" not in lines[0]
    assert caplog.records[-1].audit["confirm"] is True and "confirm=True" in lines[1]


# --------------------------------------------------------------------------------------------
# query counts
# --------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name, args, queries",
    [
        ("list_models", lambda data: {}, 0),
        ("describe_model", lambda data: {"model": "testapp.sales"}, 1),  # the client choices
        ("describe_model", lambda data: {"model": "testapp.sales", "id": data["sales"][0].pk}, 2),  # + the record
        (
            "create_object",
            lambda data: {
                "model": "testapp.sales",
                "data": {
                    "slug": "S-9",
                    "client": data["client"].pk,
                    "inlines": {"items": [{"product": "M", "price": "7"}]},
                },
            },
            16,
        ),
        (
            "update_object",
            lambda data: {"model": "testapp.sales", "id": data["sales"][0].pk, "data": {"status": "posted"}},
            20,
        ),
    ],
)
def test_query_counts(call, data, django_assert_num_queries, name, args, queries):
    """Pinned per tool call (superuser, cold content type cache): a new count is an N+1 or a new lookup."""
    arguments = args(data)
    ContentType.objects.clear_cache()
    with django_assert_num_queries(queries):
        out, err = call(name, arguments)
    assert not err, out


def test_list_models_loads_the_permissions_once(call, data, staff_view_clients, django_assert_num_queries):
    """A staff user's permissions are read once (user, group) for every model listed."""
    staff_view_clients.user_permissions.add(*Permission.objects.filter(codename__in=["view_sales", "change_sales"]))
    user = get_user_model().objects.get(pk=staff_view_clients.pk)  # no permission cache
    with django_assert_num_queries(2):
        out, err = call("list_models", user=user)
    assert not err and [m["model"] for m in out["models"]] == ["testapp.client", "testapp.sales"]
