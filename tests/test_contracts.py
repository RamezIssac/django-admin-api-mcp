"""Behaviour the earlier tests left unpinned: message texts, schema keys, exposure hooks and argument types.
Each test names the rule it guards."""

import ast
import dataclasses
import sys
import warnings
from decimal import Decimal
from pathlib import Path

import pytest
from django import forms
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.forms.models import BaseInlineFormSet

import admin_api_mcp
from admin_api_mcp import custom_views, services
from admin_api_mcp.admin import ApiTokenAdmin
from admin_api_mcp.changelist import get_columns
from admin_api_mcp.jsonschema import field_schema, input_schemas
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.mcp.handlers import view_tool
from admin_api_mcp.models import ApiToken
from admin_api_mcp.writes import capture_messages
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Sales, SalesItem, Tag
from tests.urls import api_site


@pytest.fixture
def ahmed(db):
    return Client.objects.create(name="Ahmed")


@pytest.fixture
def call(rf, superuser):
    def do(site, name, args):
        request = rf.post("/mcp/")
        request.user = superuser
        result = site.call_tool(request, name, args)
        return result.data, result.is_error

    return do


@pytest.fixture
def api_user_request(rf, superuser):
    request = rf.get("/")
    request.user, request.is_api = superuser, True
    return request


def test_a_new_token_adds_no_message(rf, superuser):
    """The raw token goes on the add response only, never into a message (a cookie under FallbackStorage)."""
    request = rf.post("/")
    request.user = superuser
    storage = capture_messages(request)
    token = ApiToken(name="ci")
    ApiTokenAdmin(ApiToken, testadmin.site).save_model(request, token, None, change=False)
    assert storage._queued_messages == []
    assert ApiToken.objects.get_for_raw(token.raw_token) == token


def test_a_column_without_a_name_is_keyed_by_its_repr(client_admin, api_request, monkeypatch):
    class Length:
        def __call__(self, obj):
            return len(obj.name)

    column = Length()
    monkeypatch.setattr(testadmin.ClientAdmin, "api_list_display", ["name", column])
    assert [c.key for c in get_columns(client_admin, api_request)] == ["name", repr(column)]


def test_declaration_errors_name_the_method():
    def report(self, request):
        return None

    with pytest.raises(ImproperlyConfigured) as empty:
        admin_api_mcp.view(permissions=[])(report)
    assert str(empty.value) == "@admin_api_mcp.view report: permissions cannot be empty."
    with pytest.raises(ImproperlyConfigured) as clash:
        admin_api_mcp.view(params={"pk": {}, "note": {}}, mcp_tool="t")(report)
    assert str(clash.value).startswith("@admin_api_mcp.view report: params ['pk'] clash with the arguments")


@pytest.mark.django_db
def test_inline_fields_come_from_the_fieldsets_of_the_object(api_user_request, ahmed, monkeypatch):
    sale = Sales.objects.create(slug="S-1", client=ahmed)
    SalesItem.objects.create(sales=sale, product="Tea", quantity=2, price=Decimal(1))

    def get_fieldsets(self, request, obj=None):
        return [(None, {"fields": ["product", "quantity"] if obj is not None else ["product"]})]

    monkeypatch.setattr(testadmin.SalesItemInline, "get_fieldsets", get_fieldsets)
    model_admin = services.get_model_admin_by_label(api_site, api_user_request, "testapp.sales")
    [row] = services.detail(model_admin, api_user_request, sale.pk)["inlines"]["items"]
    assert set(row) == {"pk", "product", "quantity"}


@pytest.mark.django_db
def test_relation_schemas_carry_the_related_model_and_the_to_field():
    many = field_schema(forms.ModelMultipleChoiceField(Tag.objects.all()))
    assert many["x-related-model"] == "testapp.tag" and many["items"] == {"type": "integer"}
    by_name = field_schema(forms.ModelChoiceField(Client.objects.all(), to_field_name="name"))
    assert by_name["type"] == "string" and by_name["x-related-model"] == "testapp.client"
    assert field_schema(forms.ModelChoiceField(Client.objects.all()))["type"] == "integer"


def test_inline_rows_schema_carries_the_related_model(api_user_request):
    model_admin = services.get_model_admin_by_label(api_site, api_user_request, "testapp.sales")
    for schema in input_schemas(model_admin, api_user_request).values():
        assert schema["properties"]["inlines"]["properties"]["items"]["x-related-model"] == "testapp.salesitem"


class _NoStatementSite(AdminMcpSite):
    def is_view_exposed(self, model_admin, spec):
        return not (model_admin.model is Client and spec.name == "statement")


@pytest.mark.django_db
def test_is_view_exposed_gets_the_admin(call, ahmed):
    site = _NoStatementSite(api_site, name="no_statement")
    out, err = call(site, "get_object", {"model": "testapp.client", "id": ahmed.pk})
    assert not err and "views" not in out
    assert "client_statement" not in [tool.name for tool in site.get_tools()]
    out, err = call(AdminMcpSite(api_site), "get_object", {"model": "testapp.client", "id": ahmed.pk})
    assert out["views"] == ["statement"]


@pytest.mark.django_db
def test_a_view_hidden_from_mcp_leaves_get_object_and_the_tool_list(call, ahmed, monkeypatch):
    spec = custom_views.declared_views(testadmin.site._registry[Client])["statement"]
    monkeypatch.setattr(testadmin.ClientAdmin.statement, "admin_api_view", dataclasses.replace(spec, mcp_enabled=False))
    monkeypatch.setattr(custom_views, "_class_cache", {})
    site = AdminMcpSite(api_site)
    out, err = call(site, "get_object", {"model": "testapp.client", "id": ahmed.pk})
    assert not err and "views" not in out
    assert "client_statement" not in [tool.name for tool in site.get_tools()]


@pytest.mark.django_db
def test_update_token_is_bound_to_the_data(call, ahmed, monkeypatch):
    monkeypatch.setattr(api_site, "require_dry_run", True)
    gated = AdminMcpSite(api_site)
    sale = Sales.objects.create(slug="S-1", client=ahmed)
    args = {"model": "testapp.sales", "id": sale.pk, "data": {"status": "posted"}}
    dry, _ = call(gated, "update_object", {**args, "dry_run": True})
    out, err = call(
        gated, "update_object", {**args, "data": {"status": "draft"}, "confirm_token": dry["confirm_token"]}
    )
    assert err and out["error"] == "invalid_confirm_token"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "extra, name", [({"view": 7}, "view"), ({"params": "x"}, "params"), ({"dry_run": "yes"}, "dry_run")]
)
def test_run_view_checks_argument_types(call, ahmed, extra, name):
    args = {"model": "testapp.client", "view": "names", "params": {"prefix": "A"}, **extra}
    out, err = call(AdminMcpSite(api_site), "run_view", args)
    assert err and out["error"] == "invalid_arguments" and out["detail"] == f"'{name}' has the wrong type."


def test_a_view_tool_lists_the_required_params(api_user_request):
    model_admin = services.get_model_admin_by_label(api_site, api_user_request, "testapp.client")
    spec = dataclasses.replace(custom_views.declared_views(model_admin)["names"], mcp_tool="client_names")
    assert view_tool(AdminMcpSite(api_site), model_admin, spec).input_schema["required"] == ["prefix"]


class _RejectingItems(BaseInlineFormSet):
    def clean(self):
        raise ValidationError("Items rejected.")


@pytest.mark.django_db
def test_inline_non_form_errors_keep_their_text(call, ahmed, monkeypatch):
    monkeypatch.setattr(testadmin.SalesItemInline, "formset", _RejectingItems)
    data = {"slug": "S-1", "client": ahmed.pk, "inlines": {"items": [{"product": "Tea", "quantity": 1, "price": "1"}]}}
    out, err = call(AdminMcpSite(api_site), "create_object", {"model": "testapp.sales", "data": data})
    assert err and out["inlines"] == {"items": {"non_form_errors": ["Items rejected."]}}


def test_a_write_view_tool_is_annotated_as_a_write():
    site = AdminMcpSite(api_site)
    assert site.get_tool("post_sale").annotations == {
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": False,
    }
    assert site.get_tool("client_statement").annotations["readOnlyHint"] is True


def test_the_package_imports_only_its_dependencies():
    """Third-party imports are Django and the mcp SDK (pyproject dependencies) and what each brings:
    asgiref with Django, anyio with mcp. ``mcp_types`` is read through ``mcp.types``. A search source or
    engine imports its library in its own module only (Meilisearch: the extra's ``contrib/search/meili.py``)."""
    allowed = {"admin_api_mcp", "django", "asgiref", "mcp", "anyio"}
    adapters = {
        "haystack": "contrib/search/sources/haystack.py",
        "modelsearch": "contrib/search/sources/modelsearch.py",
        "meilisearch": "contrib/search/meili.py",
    }
    package, found = Path(admin_api_mcp.__file__).parent, set()
    for path in package.rglob("*.py"):
        names = set()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names.add(node.module.split(".")[0])
        found |= {name for name in names if adapters.get(name) != path.relative_to(package).as_posix()}
    mutation_run = {"mutmut"}  # mutmut's trampolines in its mutants/ copy (qa-gates mutation testing)
    assert found - set(sys.stdlib_module_names) - mutation_run == allowed


def test_a_runtime_warning_fails_the_suite():
    """pyproject's filterwarnings turns RuntimeWarning (naive datetimes, unawaited coroutines) into an error."""
    with pytest.raises(RuntimeWarning):
        warnings.warn("naive datetime", RuntimeWarning, stacklevel=1)
