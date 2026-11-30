import json

import pytest
from django.test import Client as HttpClient
from openapi_spec_validator import OpenAPIV31SpecValidator

from admin_api_mcp import AdminApiSite
from admin_api_mcp.models import ApiToken
from tests.testapp.admin import site
from tests.urls import api_site, mcp_site

SALES = "/api/v1/testapp/sales/"


def get_document(client):
    """The OpenAPI document as ``client`` sees it."""
    resp = client.get("/api/v1/openapi.json")
    assert resp.status_code == 200
    return resp.json()


def resolve(document, schema):
    """``schema``, or the component its ``$ref`` names."""
    ref = schema.get("$ref")
    return document["components"]["schemas"][ref.rsplit("/", 1)[1]] if ref else schema


def models_in(document):
    """The ``app.model`` labels with paths in ``document``."""
    return {"/".join(p.split("/")[3:5]).replace("/", ".") for p in document["paths"] if p.count("/") > 4}


@pytest.fixture
def root_client(superuser):
    client = HttpClient()
    client.force_login(superuser)
    return client


def test_document_is_valid_openapi_31(root_client):
    document = get_document(root_client)
    OpenAPIV31SpecValidator(document).validate()
    assert document["openapi"] == "3.1.0"
    assert set(document["components"]["securitySchemes"]) == {"bearer", "session"}
    assert {"testapp.sales", "testapp.client"} <= models_in(document)


def test_operations_of_one_model(root_client):
    paths = get_document(root_client)["paths"]
    assert set(paths[SALES]) == {"get", "post"}
    assert {"get", "patch", "put", "delete"} <= set(paths[f"{SALES}{{pk}}/"])
    assert f"{SALES}actions/mark_posted/" in paths
    assert f"{SALES}{{pk}}/views/post/" in paths
    list_params = {p["name"] for p in paths[SALES]["get"]["parameters"]}
    assert {"status__exact", "q", "o", "p", "_per_page", "_shape"} <= list_params


def test_user_sees_only_permitted_models(staff_view_clients):
    client = HttpClient()
    client.force_login(staff_view_clients)
    document = get_document(client)
    OpenAPIV31SpecValidator(document).validate()
    assert models_in(document) == {"testapp.client"}
    model_paths = [item for path, item in document["paths"].items() if "/views/" not in path]
    methods = {method for item in model_paths for method in item if method != "parameters"}
    assert methods == {"get"}  # view permission: no writes or actions (read views also take POST)


def test_token_scopes_narrow_the_document(superuser):
    _token, raw = ApiToken.objects.create_token(superuser, "t", scopes=["testapp.sales:view"])
    document = get_document(HttpClient(HTTP_AUTHORIZATION=f"Bearer {raw}"))
    assert models_in(document) == {"testapp.sales"}
    assert set(document["paths"][SALES]) == {"get"}


def test_write_bodies_match_describe_model_and_schema(rf, superuser, root_client):
    document = get_document(root_client)
    paths = document["paths"]
    create = resolve(document, paths[SALES]["post"]["requestBody"]["content"]["application/json"]["schema"])
    update = resolve(
        document, paths[f"{SALES}{{pk}}/"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
    )

    request = rf.post("/mcp/")
    request.user = superuser
    described = mcp_site.call_tool(request, "describe_model", {"model": "testapp.sales"}).data
    assert create == described["input_schema"]["create"]
    assert update == root_client.get(f"{SALES}schema/").json()["input_schema"]["update"]


def test_anonymous_gets_401(db):
    assert HttpClient().get("/api/v1/openapi.json").status_code == 401


def test_docs_page_needs_admin_login(root_client):
    resp = HttpClient().get("/api/v1/docs/")
    assert resp.status_code == 302 and "/admin/login/" in resp["Location"]
    page = root_client.get("/api/v1/docs/").content.decode()
    assert f"{api_site.swagger_ui_url}/swagger-ui-bundle.js" in page
    assert json.dumps("/api/v1/openapi.json")[1:-1] in page
    assert root_client.post("/api/v1/docs/").status_code == 405


def test_docs_page_off_without_assets():
    no_docs = AdminApiSite(site, name="no_docs", register_token_admin=False)
    no_docs.swagger_ui_url = None
    names = {route.name for route in no_docs.get_urls()}
    assert "openapi" in names and "docs" not in names


def test_document_follows_admin_api_models(root_client, settings):
    """``ADMIN_API_MODELS`` narrows the document as it narrows the index: include wins over exclude."""
    settings.ADMIN_API_MODELS = {"exclude": ["testapp"], "include": ["testapp.client"]}
    assert models_in(get_document(root_client)) == {"testapp.client"}
