"""The ``ADMIN_API_MODELS`` exclude/include rule and ``AdminApiSite(models=...)``, on REST and MCP alike."""

import gc

import pytest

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

    def do(over=api_site):
        mcp_site = AdminMcpSite(over)

        def call(name, args):
            request = rf.post("/mcp/")
            request.user = superuser
            result = mcp_site.call_tool(request, name, args)
            return result.data, result.is_error

        listed = {m["model"] for m in call("list_models", {})[0]["models"]}
        errors = {}
        for label in ("testapp.client", "testapp.sales"):
            out, err = call("list_objects", {"model": label})
            errors[label] = out["error"] if err else None
        return listed, errors

    return do


def test_default_exposes_every_registered_admin(rest, mcp, data):
    assert rest() == ({"testapp.client", "testapp.sales", "testapp.tag"}, {"client": 200, "sales": 200, "secret": 404})
    assert mcp() == ({"testapp.client", "testapp.sales"}, {"testapp.client": None, "testapp.sales": None})


def test_exclude_app_label(rest, mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"]}
    assert rest() == (set(), {"client": 404, "sales": 404, "secret": 404})
    assert mcp() == (set(), {"testapp.client": "not_found", "testapp.sales": "not_found"})


def test_include_wins_over_exclude(rest, mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"], "include": ["testapp.client"]}
    assert rest() == ({"testapp.client"}, {"client": 200, "sales": 404, "secret": 404})
    assert mcp() == ({"testapp.client"}, {"testapp.client": None, "testapp.sales": "not_found"})


def test_include_never_overrides_api_enabled_false(rest, mcp, data, settings):
    """Secret, ApiToken and McpUserInstructions have ``api_enabled = False``; Tag has ``mcp_enabled = False``."""
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"], "include": ["testapp.secret", "testapp.tag", "admin_api_mcp"]}
    assert rest() == ({"testapp.tag"}, {"client": 404, "sales": 404, "secret": 404})
    assert mcp() == (set(), {"testapp.client": "not_found", "testapp.sales": "not_found"})


def test_site_argument_wins_over_the_setting(mcp, data, settings):
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"]}
    narrow = AdminApiSite(
        site, name="exposed_narrow", register_token_admin=False, models={"exclude": ["testapp.sales"]}
    )
    assert {m._meta.label_lower for m, _a in narrow.exposed_admins()} == {"testapp.client", "testapp.tag"}
    assert mcp(narrow) == ({"testapp.client"}, {"testapp.client": None, "testapp.sales": "not_found"})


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
