import json

import pytest
from django.core import checks
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.db import connection, transaction
from django.http import Http404
from django.http.multipartparser import MultiPartParserError
from django.test import override_settings

from admin_api_mcp import services
from tests.testapp.models import Client
from tests.urls import api_site


def get_json(client, url="/api/v1/"):
    resp = client.get(url)
    return resp.status_code, json.loads(resp.content)


@pytest.mark.django_db
class TestRegistry:
    def test_anonymous_is_401(self, client):
        status, body = get_json(client)
        assert status == 401 and body["error"] == "not_authenticated"

    def test_non_staff_is_403(self, client, plain_user):
        client.force_login(plain_user)
        status, body = get_json(client)
        assert status == 403 and body["error"] == "permission_denied" and "help" not in body

    def test_superuser_sees_exposed_models_only(self, client, superuser):
        client.force_login(superuser)
        status, body = get_json(client)
        assert status == 200 and body["version"] == "v1"
        models = {m["model"] for app in body["apps"] for m in app["models"]}
        assert models == {"client", "sales", "tag"}  # Secret has api_enabled = False
        entry = next(m for app in body["apps"] for m in app["models"] if m["model"] == "client")
        assert entry["url"] == "/api/v1/testapp/client/"
        assert entry["perms"] == {"add": True, "change": True, "delete": True, "view": True}

    def test_permissions_mirror_the_admin(self, client, staff_view_clients):
        client.force_login(staff_view_clients)
        status, body = get_json(client)
        assert status == 200
        models = [m for app in body["apps"] for m in app["models"]]
        assert [m["model"] for m in models] == ["client"]
        assert models[0]["perms"] == {"add": False, "change": False, "delete": False, "view": True}

    def test_method_not_allowed(self, client, superuser):
        client.force_login(superuser)
        resp = client.post("/api/v1/")
        assert resp.status_code == 405

    def test_anonymous_wrong_method_is_401(self, client):
        """Authentication comes before the method check."""
        resp = client.delete("/api/v1/")
        assert resp.status_code == 401 and resp.json()["error"] == "not_authenticated"


@pytest.mark.django_db
class TestServerError:
    """An unhandled exception in a REST view is logged and answered as a JSON 500."""

    def _request(self, rf, superuser):
        request = rf.get("/x")
        request.user = superuser
        return request

    def test_unhandled_error_is_a_json_500(self, client, superuser, monkeypatch, caplog):
        def broken(*args, **kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr(services, "history", broken)
        c = Client.objects.create(name="Ahmed")
        client.force_login(superuser)
        resp = client.get(f"/api/v1/testapp/client/{c.pk}/history/")
        assert resp.status_code == 500 and resp["Content-Type"] == "application/json"
        assert resp.json() == {"error": "server_error", "detail": "The request failed; see the server log."}
        record = next(r for r in caplog.records if r.name == "admin_api_mcp.api")
        assert record.levelname == "ERROR" and record.exc_info[0] is RuntimeError

    def test_atomic_request_is_rolled_back(self, rf, superuser, monkeypatch):
        def writes_then_fails(request):
            Client.objects.create(name="A rolled back")
            raise RuntimeError("boom")

        monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", True)
        with transaction.atomic():  # what ATOMIC_REQUESTS wraps the view in
            assert api_site.api_view(writes_then_fails)(self._request(rf, superuser)).status_code == 500
        assert not Client.objects.filter(name="A rolled back").exists()

    @pytest.mark.parametrize("exc", [Http404, PermissionDenied, MultiPartParserError, BadRequest, SuspiciousOperation])
    def test_django_client_errors_pass_through(self, rf, superuser, exc):
        """Django answers these with its 404, 403 and 400 handlers, as before."""

        def raises(request):
            raise exc("no")

        with pytest.raises(exc):
            api_site.api_view(raises)(self._request(rf, superuser))


@pytest.mark.django_db
class TestSessionCsrf:
    """Session auth enforces CSRF on unsafe methods (token auth, later, will not)."""

    def _post_view(self):
        from django.http import JsonResponse

        from tests.urls import api_site

        return api_site.api_view(lambda request: JsonResponse({"ok": True}), methods=("POST",))

    def _request(self, rf, user, token=None):
        from django.middleware.csrf import _get_new_csrf_string, _mask_cipher_secret

        secret = _get_new_csrf_string()
        headers = {"HTTP_X_CSRFTOKEN": _mask_cipher_secret(secret)} if token else {}
        req = rf.post("/x", **headers)
        req.COOKIES["csrftoken"] = secret
        req.user = user
        return req

    def test_missing_token_is_rejected(self, rf, superuser):
        resp = self._post_view()(self._request(rf, superuser))
        assert resp.status_code == 403
        assert json.loads(resp.content)["error"] == "csrf_failed" and "help" not in json.loads(resp.content)

    def test_denial_without_mounted_urls_has_no_help(self, rf, superuser):
        from admin_api_mcp import AdminApiSite
        from admin_api_mcp.errors import PermissionDeniedError
        from tests.testapp.admin import site

        def denied(request):
            raise PermissionDeniedError()

        request = rf.get("/x")
        request.user = superuser
        resp = AdminApiSite(site, name="not_mounted", register_token_admin=False).api_view(denied)(request)
        assert resp.status_code == 403 and "help" not in json.loads(resp.content)

    def test_valid_token_passes(self, rf, superuser):
        resp = self._post_view()(self._request(rf, superuser, token=True))
        assert resp.status_code == 200


@pytest.mark.django_db
class TestIsApiFlag:
    def test_middleware_marks_html_requests(self, client, superuser):
        client.force_login(superuser)
        seen = {}
        from tests.testapp.admin import ClientAdmin

        original = ClientAdmin.get_list_display

        def spy(self, request):
            seen["is_api"] = request.is_api
            return original(self, request)

        ClientAdmin.get_list_display = spy
        try:
            Client.objects.create(name="Ahmed")
            assert client.get("/admin/testapp/client/").status_code == 200
        finally:
            ClientAdmin.get_list_display = original
        assert seen["is_api"] is False


@pytest.mark.django_db
class TestChecks:
    @override_settings(MIDDLEWARE=[])
    def test_e001_missing_middleware(self):
        ids = [e.id for e in checks.run_checks()]
        assert "admin_api_mcp.E001" in ids


def test_history_route_is_named():
    """The REST history route reverses by its name, ``<site name>:history``."""
    from django.urls import reverse

    kwargs = {"app_label": "testapp", "model_name": "sales", "object_id": "7"}
    assert reverse("admin_api:history", kwargs=kwargs) == "/api/v1/testapp/sales/7/history/"
