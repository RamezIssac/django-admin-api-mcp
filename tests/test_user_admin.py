"""The stock ``django.contrib.auth`` UserAdmin: the password is redacted, or with ``password`` excluded from the
sensitive fields, shown the way the admin shows it."""

import json

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.hashers import identify_hasher
from django.contrib.auth.models import Permission
from django.test import Client as HttpClient

from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.models import ApiToken
from admin_api_mcp.sensitive import REDACTED
from tests.testapp.admin import site
from tests.urls import mcp_site

User = get_user_model()


@pytest.fixture(autouse=True)
def default_hasher(settings):
    """Django's default PBKDF2 hasher (tests.settings uses MD5): the summary shape the docs describe."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.PBKDF2PasswordHasher"]


@pytest.fixture
def user_admin(db, monkeypatch):
    """The stock UserAdmin on the test site and the MCP site, for one test."""
    monkeypatch.setattr(mcp_site, "models", {**AdminMcpSite.models, "include": ["auth.user"]})
    site.register(User, UserAdmin)
    yield
    site.unregister(User)


@pytest.fixture
def summary(monkeypatch):
    """The UserAdmin shows the password: ``password`` is excluded from its sensitive fields."""
    monkeypatch.setattr(UserAdmin, "api_sensitive_exclude", ("password",), raising=False)


@pytest.fixture
def viewer(db):
    """A staff user who may only view users."""
    user = User.objects.create_user("viewer", "v@x.io", "pw", is_staff=True)
    user.user_permissions.add(Permission.objects.get(codename="view_user"))
    return user


@pytest.fixture(params=["superuser", "viewer"])
def reader(request, superuser, viewer):
    """``(user, token, secret)``: a superuser with a full token, a view-only user with an ``auth.user:view`` token."""
    user, scopes = (superuser, []) if request.param == "superuser" else (viewer, ["auth.user:view"])
    return (user, *ApiToken.objects.create_token(user, "t", scopes=scopes))


def masked(raw):
    """What the admin shows for the stored ``raw`` hash."""
    return {str(k): v for k, v in identify_hasher(raw).safe_summary(raw).items()}


def assert_no_hash(body, raw):
    """``body`` contains neither the stored hash nor its last segment."""
    text = json.dumps(body)
    assert raw not in text
    assert raw.rsplit("$", 1)[-1] not in text


def rest_get(reader, url):
    """GET ``url`` with a Bearer token of the reader."""
    _user, _token, secret = reader
    resp = HttpClient(HTTP_AUTHORIZATION=f"Bearer {secret}").get(url)
    assert resp.status_code == 200, resp.content
    return json.loads(resp.content)


def mcp_call(rf, reader, name, args):
    """Call the MCP tool ``name`` as the reader, through its scoped token."""
    request = rf.post("/mcp/")
    request.user, request.api_token, _secret = reader
    result = mcp_site.call_tool(request, name, args)
    assert not result.is_error, result.data
    return result.data


def test_rest_detail_redacts_the_password(user_admin, reader, superuser):
    """REST detail returns the redacted placeholder, never the stored hash."""
    body = rest_get(reader, f"/api/v1/auth/user/{superuser.pk}/")
    assert body["password"] == REDACTED
    assert body["username"] == "root"
    assert_no_hash(body, superuser.password)


def test_rest_detail_masks_the_hash_when_shown(user_admin, summary, reader, superuser):
    """With ``password`` excluded, REST detail returns the admin's masked summary, never the stored hash."""
    body = rest_get(reader, f"/api/v1/auth/user/{superuser.pk}/")
    assert body["password"] == masked(superuser.password)
    assert list(body["password"]) == ["algorithm", "iterations", "salt", "hash"]
    assert_no_hash(body, superuser.password)


def test_mcp_get_object_redacts_the_password(user_admin, reader, superuser, rf):
    """MCP ``get_object`` returns the redacted placeholder; shown, the admin's masked summary."""
    data = mcp_call(rf, reader, "get_object", {"model": "auth.user", "pk": superuser.pk})
    assert data["password"] == REDACTED
    assert_no_hash(data, superuser.password)


def test_mcp_get_object_masks_the_hash_when_shown(user_admin, summary, reader, superuser, rf):
    data = mcp_call(rf, reader, "get_object", {"model": "auth.user", "pk": superuser.pk})
    assert data["password"] == masked(superuser.password)
    assert_no_hash(data, superuser.password)


def test_changelist_column_redacts_the_password(user_admin, reader, superuser, monkeypatch):
    """A changelist column on the hash field is redacted; shown, it carries the masked summary."""
    monkeypatch.setattr(UserAdmin, "list_display", ("username", "password"))
    url = f"/api/v1/auth/user/?username={superuser.username}"
    assert [row["password"] for row in rest_get(reader, url)["results"]] == [REDACTED]
    monkeypatch.setattr(UserAdmin, "api_sensitive_exclude", ("password",), raising=False)
    body = rest_get(reader, url)
    assert [row["password"] for row in body["results"]] == [masked(superuser.password)]
    assert_no_hash(body, superuser.password)


def test_unusable_password_shows_none(user_admin, summary, reader):
    """Shown, an unusable hash (``!`` prefix) is returned as ``null``."""
    nobody = User.objects.create_user("nobody")
    assert not nobody.has_usable_password()
    body = rest_get(reader, f"/api/v1/auth/user/{nobody.pk}/")
    assert body["password"] is None


def test_write_response_and_history_carry_no_hash(user_admin, reader, superuser, rf):
    """An MCP update's response redacts the password, and the user's history (REST and MCP) never carries the hash."""
    writer = (superuser, *ApiToken.objects.create_token(superuser, "w"))
    args = {"model": "auth.user", "id": superuser.pk, "data": {"first_name": "Ro"}}
    saved = mcp_call(rf, writer, "update_object", args)
    assert saved["object"]["first_name"] == "Ro"
    assert saved["object"]["password"] == REDACTED
    assert_no_hash(saved, superuser.password)

    rest = rest_get(reader, f"/api/v1/auth/user/{superuser.pk}/history/")
    mcp = mcp_call(rf, reader, "get_history", {"model": "auth.user", "id": superuser.pk})
    for body in (rest, mcp):
        assert [entry["action"] for entry in body["history"]] == ["changed"]
        assert_no_hash(body, superuser.password)
