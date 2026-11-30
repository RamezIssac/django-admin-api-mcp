"""The REST routes and the MCP tool catalogue, built by calling the code that builds them at import."""

import pytest
from django.test import RequestFactory

from admin_api_mcp.mcp import handlers
from admin_api_mcp.mcp.tools import ANY_OBJECT, MODEL_ARG, PARENTS_ARG, ToolSpec
from admin_api_mcp.models import ApiToken
from tests.urls import api_site

MODEL = "v1/<str:app_label>/<str:model_name>/"
ROUTES = [  # pattern, name, view class, methods; in resolution order
    ("v1/", "index", "RegistryView", {"GET"}),
    ("v1/openapi.json", "openapi", "OpenApiView", {"GET"}),
    ("v1/docs/", "docs", None, {"GET"}),  # an admin page: login redirect, tested in test_openapi
    (MODEL, "changelist", "ChangeListView", {"GET", "POST"}),
    (f"{MODEL}schema/", "schema", "SchemaView", {"GET"}),
    (f"{MODEL}actions/<str:action_name>/", "action", "ActionView", {"POST"}),
    (f"{MODEL}views/<str:view_name>/", "view", "CustomViewView", {"GET", "POST"}),
    (f"{MODEL}<str:object_id>/views/<str:view_name>/", "object_view", "CustomViewView", {"GET", "POST"}),
    (f"{MODEL}<str:object_id>/", "object", "ObjectView", {"GET", "PATCH", "PUT", "DELETE"}),
    (f"{MODEL}<str:object_id>/delete-preview/", "delete_preview", "DeletePreviewView", {"GET"}),
    (f"{MODEL}<str:object_id>/history/", "history", "HistoryView", {"GET"}),
    (f"{MODEL}<path:nested>/", "nested", None, {"GET", "POST", "PATCH", "PUT", "DELETE"}),
]


def test_get_urls_patterns_names_and_views():
    urls = api_site.get_urls()
    assert [(str(p.pattern), p.name) for p in urls] == [(pattern, name) for pattern, name, _view, _m in ROUTES]
    for p, (_pattern, _name, view, _methods) in zip(urls, ROUTES):
        assert getattr(getattr(p.callback, "view_class", None), "__name__", None) == view
        if view:
            assert p.callback.view_initkwargs == {"api_site": api_site}


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "PUT", "DELETE"])
def test_get_urls_allowed_methods(method, superuser):
    """Authentication comes first: anonymous is a 401 on every route and method; an authenticated
    call with a method outside the route's list is a 405."""
    _token, raw = ApiToken.objects.create_token(superuser, "routes")
    for p, (_pattern, name, _view, methods) in zip(api_site.get_urls(), ROUTES):
        if name == "docs":
            continue
        assert p.callback(RequestFactory().generic(method, "/")).status_code == 401, (name, method)
        if method not in methods:
            response = p.callback(RequestFactory().generic(method, "/", HTTP_AUTHORIZATION=f"Bearer {raw}"))
            assert response.status_code == 405, (name, method)


@pytest.mark.django_db
def test_nested_route_runs_on_the_site(superuser):
    request = RequestFactory().get("/")
    request.user = superuser
    nested = api_site.get_urls()[-1]
    response = nested.callback(request, app_label="testapp", model_name="client", nested="1/nochild")
    assert response.status_code == 404


def test_tool_builder():
    spec = handlers._tool(handlers.get_object, "Title", "Text.", {"type": "object"})
    expected = ToolSpec("get_object", "Title", "Text.", {"type": "object"}, handlers.get_object, ANY_OBJECT)
    assert spec == ToolSpec(**{**vars(expected), "annotations": handlers.READ})
    write = handlers._tool(handlers.run_view, "T", "D", {}, handlers._WRITE, writes=True)
    assert write.annotations is handlers._WRITE and write.writes is True


def test_model_args_put_model_and_parents_first():
    schema = handlers._model_args({"x": {"type": "string"}}, ["x"])
    assert schema == {
        "type": "object",
        "properties": {"model": MODEL_ARG, "parents": PARENTS_ARG, "x": {"type": "string"}},
        "additionalProperties": False,
        "required": ["model", "x"],
    }
    assert list(schema["properties"]) == ["model", "parents", "x"]
    assert handlers._model_args({})["required"] == ["model"]
