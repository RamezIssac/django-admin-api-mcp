"""The ``ADMIN_API_MODELS`` exclude/include rule and ``AdminApiSite(models=...)``, on REST and MCP alike, and the
``AdminMcpSite(models=...)`` rule that narrows MCP alone."""

import gc
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin

from admin_api_mcp import AdminApiSite, checks
from admin_api_mcp.mcp import AdminMcpSite
from tests.testapp.admin import site
from tests.testapp.models import Client, Sales
from tests.urls import api_site

pytestmark = pytest.mark.django_db


@pytest.fixture
def data(db):
    ahmed = Client.objects.create(name="Ahmed")
    Sales.objects.create(slug="S-1", client=ahmed, value=10)
    return ahmed


@pytest.fixture
def rest(client, superuser):
    """``(index models, {model: changelist status})`` of the REST API for the superuser."""
    client.force_login(superuser)

    def do():
        body = client.get("/api/v1/").json()
        index = {f"{app['app_label']}.{m['model']}" for app in body["apps"] for m in app["models"]}
        statuses = {m: client.get(f"/api/v1/testapp/{m}/").status_code for m in ("client", "sales", "secret")}
        return index, statuses

    return do


@pytest.fixture
def mcp(rf, superuser):
    """``(list_models labels, {model: list_objects error or None})`` of an MCP site over ``site``."""

    def do(over=api_site, **mcp_kwargs):
        mcp_site = AdminMcpSite(over, **mcp_kwargs)

        def call(name, args):
            request = rf.post("/mcp/")
            request.user = superuser
            result = mcp_site.call_tool(request, name, args)
            return result.data, result.is_error

        listed = {m["model"] for m in call("list_models", {})[0]["models"]}
        errors = {}
        for label in ("testapp.client", "testapp.sales", "auth.user"):
            out, err = call("list_objects", {"model": label})
            errors[label] = out["error"] if err else None
        return listed, errors

    return do


def test_default_exposes_every_registered_admin(rest, mcp, data):
    assert rest() == ({"testapp.client", "testapp.sales", "testapp.tag"}, {"client": 200, "sales": 200, "secret": 404})
    assert mcp() == (
        {"testapp.client", "testapp.sales"},
        {"testapp.client": None, "testapp.sales": None, "auth.user": "not_found"},
    )


def test_exclude_app_label(rest, mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"]}
    assert rest() == (set(), {"client": 404, "sales": 404, "secret": 404})
    assert mcp() == (set(), {"testapp.client": "not_found", "testapp.sales": "not_found", "auth.user": "not_found"})


def test_include_wins_over_exclude(rest, mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"], "include": ["testapp.client"]}
    assert rest() == ({"testapp.client"}, {"client": 200, "sales": 404, "secret": 404})
    assert mcp() == (
        {"testapp.client"},
        {"testapp.client": None, "testapp.sales": "not_found", "auth.user": "not_found"},
    )


def test_include_never_overrides_api_enabled_false(rest, mcp, data, settings):
    """Secret, ApiToken and McpUserInstructions have ``api_enabled = False``; Tag has ``mcp_enabled = False``."""
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"], "include": ["testapp.secret", "testapp.tag", "admin_api_mcp"]}
    assert rest() == ({"testapp.tag"}, {"client": 404, "sales": 404, "secret": 404})
    assert mcp() == (set(), {"testapp.client": "not_found", "testapp.sales": "not_found", "auth.user": "not_found"})


def test_site_argument_wins_over_the_setting(mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"]}
    narrow = AdminApiSite(
        site, name="exposed_narrow", register_token_admin=False, models={"exclude": ["testapp.sales"]}
    )
    assert {m._meta.label_lower for m, _a in narrow.exposed_admins()} == {"testapp.client", "testapp.tag"}
    assert mcp(narrow) == (
        {"testapp.client"},
        {"testapp.client": None, "testapp.sales": "not_found", "auth.user": "not_found"},
    )


@pytest.mark.parametrize(
    "rule, ids",
    [
        ({}, []),
        ({"exclude": ["auth", "testapp.sales"], "include": ("auth.user",)}, []),
        (["auth"], ["admin_api_mcp.E003"]),
        ({"exclude": ["auth"], "only": ["x"]}, ["admin_api_mcp.E003"]),
        ({"exclude": "auth"}, ["admin_api_mcp.E003"]),
        ({"exclude": ["auth", 3]}, ["admin_api_mcp.E003"]),
        ({"exclude": ["nope", "auth.nope", "auth.User"], "include": ["testapp.client"]}, ["admin_api_mcp.E004"] * 3),
    ],
)
def test_models_rule_errors(rule, ids):
    assert [e.id for e in checks.models_rule_errors(rule, "ADMIN_API_MODELS")] == ids


def test_unknown_label_hints():
    errors = checks.models_rule_errors({"include": ["auth.User", "nope"]}, "ADMIN_API_MODELS")
    assert [(e.msg, e.hint) for e in errors] == [
        ("ADMIN_API_MODELS['include']: unknown label 'auth.User'.", "Write 'auth.user'."),
        (
            "ADMIN_API_MODELS['include']: unknown label 'nope'.",
            "Use an installed app label ('auth') or a model label ('auth.user').",
        ),
    ]


def test_checks_read_the_setting_and_the_sites(settings):
    assert checks.check_models_setting() == [] and checks.check_site_models() == []
    settings.ADMIN_API_MODELS = {"exclude": ["nope"]}
    assert [e.id for e in checks.check_models_setting()] == ["admin_api_mcp.E004"]
    bad = AdminApiSite(site, name="exposed_bad", register_token_admin=False, models={"exclude": "testapp"})
    assert [e.msg for e in checks.check_site_models()] == [
        "AdminApiSite 'exposed_bad' models['exclude'] must be a list of strings."
    ]
    del bad
    gc.collect()


def assert_at_caller(warning):
    """The warning names this file; under mutmut (qa-gates mutation testing) its trampoline frame sits in between."""
    assert warning.filename == __file__ or "mutmut" in Path(warning.filename).parts


@pytest.fixture
def user_admin(db):
    """The stock UserAdmin on the test site, for one test."""
    site.register(get_user_model(), UserAdmin)
    yield
    site.unregister(get_user_model())


def test_mcp_defaults():
    """MCP leaves out Django's own apps and this package's; resolve_entities searches every model MCP serves."""
    assert AdminMcpSite.models == {"exclude": ("auth", "sessions", "contenttypes", "admin", "admin_api_mcp")}
    assert AdminMcpSite.resolve_excluded_models == ()


def test_mcp_leaves_system_apps_out_by_default(rest, mcp, data, user_admin):
    """REST serves auth.user; MCP serves it only when the MCP site's rule lists it."""
    assert "auth.user" in rest()[0]
    hidden = {"testapp.client": None, "testapp.sales": None, "auth.user": "not_found"}
    assert mcp() == ({"testapp.client", "testapp.sales"}, hidden)
    rule = {**AdminMcpSite.models, "include": ["auth.user"]}
    shown = {"testapp.client": None, "testapp.sales": None, "auth.user": None}
    assert mcp(models=rule) == ({"testapp.client", "testapp.sales", "auth.user"}, shown)


def test_mcp_rule_narrows_mcp_alone(rest, mcp, data, rf, superuser):
    """``AdminMcpSite(models=...)`` hides a model from every MCP tool, its view tools included; REST keeps it."""
    no_sales = {"testapp.client": None, "testapp.sales": "not_found", "auth.user": "not_found"}
    assert mcp(models={"exclude": ["testapp.sales"]}) == ({"testapp.client"}, no_sales)
    assert rest()[1]["sales"] == 200
    request = rf.post("/mcp/")
    request.user = superuser
    tools = {t.name for t in AdminMcpSite(api_site, models={"exclude": ["testapp.sales"]}).get_tools(request)}
    assert "client_statement" in tools and "post_sale" not in tools


def test_mcp_rule_never_adds_back_what_the_api_site_hides(mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp.sales"]}
    no_sales = {"testapp.client": None, "testapp.sales": "not_found", "auth.user": "not_found"}
    assert mcp(models={"include": ["testapp.sales"]}) == ({"testapp.client"}, no_sales)


def test_checks_read_the_mcp_sites():
    """An MCP site's rule is checked; the labels of the default may name apps a project does not install."""
    default = AdminMcpSite(api_site, name="exposed_default_mcp")
    bad = AdminMcpSite(api_site, name="exposed_bad_mcp", models={"include": ["nope"]})
    assert [e.msg for e in checks.check_site_models()] == [
        "AdminMcpSite 'exposed_bad_mcp' models['include']: unknown label 'nope'."
    ]
    del default, bad
    gc.collect()


def test_excluded_models_argument_is_deprecated():
    with pytest.warns(
        DeprecationWarning,
        match=r"^excluded_models= is renamed resolve_excluded_models= and stops working in 0\.5\.0\.$",
    ) as caught:
        mcp_site = AdminMcpSite(api_site, excluded_models=["testapp.sales"])
    assert_at_caller(caught[0])
    assert mcp_site.resolve_excluded_models == ("testapp.sales",)
    with pytest.warns(DeprecationWarning, match="^excluded_models is renamed resolve_excluded_models and") as caught:
        assert mcp_site.excluded_models == ("testapp.sales",)
    assert_at_caller(caught[0])


def test_excluded_models_attribute_is_deprecated():
    message = r"^excluded_models is renamed resolve_excluded_models and stops working in 0\.5\.0\.$"
    with pytest.warns(DeprecationWarning, match=message) as caught:

        class OldSite(AdminMcpSite):
            """A subclass written against the old name."""

            excluded_models = ["testapp.client"]

    assert_at_caller(caught[0])
    assert OldSite.resolve_excluded_models == ("testapp.client",)


def test_default_labels_pass_the_check_without_their_apps(settings):
    settings.INSTALLED_APPS = [app for app in settings.INSTALLED_APPS if app != "django.contrib.sessions"]
    rule = {**AdminMcpSite.models, "include": ["auth.user"]}
    assert [e.msg for e in checks.models_rule_errors(rule, "r")] == ["r['exclude']: unknown label 'sessions'."]
    assert checks.models_rule_errors(rule, "r", optional=AdminMcpSite.models["exclude"]) == []


def test_excluded_models_attribute_set_is_deprecated():
    mcp_site = AdminMcpSite(api_site, name="exposed_set_old")
    with pytest.warns(DeprecationWarning, match="^excluded_models is renamed resolve_excluded_models and") as caught:
        mcp_site.excluded_models = ["testapp.sales"]
    assert_at_caller(caught[0])
    assert mcp_site.resolve_excluded_models == ("testapp.sales",)
