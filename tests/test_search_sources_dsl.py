"""The django-elasticsearch-dsl and django-opensearch-dsl sources: the request and the hit ids over a
canned transport, the checks, and the query on a real server when ELASTICSEARCH_URL / OPENSEARCH_URL is set."""

import datetime
import json
import os
import sys
from types import SimpleNamespace

import pytest
from django.core.exceptions import ImproperlyConfigured

from admin_api_mcp.contrib.search.conf import get_sources
from admin_api_mcp.contrib.search.sources.base import SourceQuery
from admin_api_mcp.contrib.search.sources.dsl import DslSource
from tests.search_site import picks
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party, Sales

MODELS = ["testapp.client", "testapp.party", "testapp.sales"]
PICKED = None  # a Document the DOCUMENTS test names by dotted path


def elasticsearch_client(url, sent, answer):
    """An ``Elasticsearch`` client; with ``answer``, its node records each request in ``sent`` and
    returns ``answer``."""
    from elasticsearch import Elasticsearch

    if answer is None:
        return Elasticsearch(url)
    from elastic_transport import ApiResponseMeta, BaseNode, HttpHeaders
    from elastic_transport._node import NodeApiResponse

    class CannedNode(BaseNode):
        def perform_request(self, method, target, body=None, headers=None, **kwargs):
            """Record the request, return ``answer``."""
            sent.append((method, target, json.loads(body)))
            headers = HttpHeaders({"content-type": "application/json", "x-elastic-product": "Elasticsearch"})
            return NodeApiResponse(ApiResponseMeta(200, "1.1", headers, 0.0, self.config), json.dumps(answer).encode())

    return Elasticsearch(url, node_class=CannedNode)


def opensearch_client(url, sent, answer):
    """An ``OpenSearch`` client; with ``answer``, its connection records each request in ``sent`` and
    returns ``answer``."""
    from opensearchpy import OpenSearch
    from opensearchpy.connection import Connection

    if answer is None:
        return OpenSearch(url)

    class CannedConnection(Connection):
        def perform_request(self, method, url, params=None, body=None, *args, **kwargs):
            """Record the request, return ``answer``."""
            sent.append((method, url, json.loads(body)))
            return 200, {"content-type": "application/json"}, json.dumps(answer)

    return OpenSearch(url, connection_class=CannedConnection)


FLAVORS = {
    "elasticsearch": (
        "django_elasticsearch_dsl",
        "ElasticsearchDslSource",
        "elasticsearch.dsl.connections",
        "elasticsearch.helpers",
        elasticsearch_client,
    ),
    "opensearch": (
        "django_opensearch_dsl",
        "OpenSearchDslSource",
        "opensearchpy.connection.connections",
        "opensearchpy.helpers",
        opensearch_client,
    ),
}


@pytest.fixture(params=FLAVORS)
def dsl(request, settings, monkeypatch, db):
    """One library with an empty registry and a source on :data:`MODELS`. ``dsl.document(model, *fields)``
    registers a Document; ``dsl.connect(answer)`` sets the ``default`` connection."""
    package, backend, connections_module, helpers, client = FLAVORS[request.param]
    library = pytest.importorskip(package)
    registries = pytest.importorskip(f"{package}.registries")
    connections = pytest.importorskip(connections_module).connections
    monkeypatch.setattr(registries, "registry", registries.DocumentRegistry())

    def document(model, *names, index=None, **attrs):
        """Register a Document of ``model`` over the model fields ``names``."""
        attrs["Index"] = type("Index", (), {"name": index or f"aam-{model._meta.model_name}"})
        attrs["Django"] = type("Django", (), {"model": model, "fields": list(names)})
        return registries.registry.register_document(type(f"{model.__name__}Doc", (library.Document,), attrs))

    def connect(answer=None, url="http://canned:9200"):
        """Point the ``default`` connection at ``url``, canned when ``answer`` is given."""
        sent = []
        connections.add_connection("default", client(url, sent, answer))
        return sent

    def configure(**options):
        """The source over :data:`MODELS` with ``options``."""
        spec = {"BACKEND": f"admin_api_mcp.contrib.search.sources.dsl.{backend}", "MODELS": MODELS, "OPTIONS": options}
        settings.ADMIN_API_SEARCH = {"SOURCES": {"site": spec}}
        return get_sources()[0]

    configure()
    yield SimpleNamespace(
        name=request.param, library=library, helpers=helpers, document=document, connect=connect, configure=configure
    )
    get_sources.cache_clear()
    connections._conns.pop("default", None)


def answer(*ids):
    """A search response with a hit per id, best first."""
    hits = [{"_index": "aam-client", "_id": str(pk), "_score": 3.0 - i} for i, pk in enumerate(ids)]
    return {"took": 1, "timed_out": False, "hits": {"total": {"value": len(ids), "relation": "eq"}, "hits": hits}}


# --- canned transport ----------------------------------------------------------------------------
def test_the_request_and_the_hit_ids(dsl):
    dsl.document(Client, "name")
    sent = dsl.connect(answer(7, 3))
    found = get_sources()[0].search(SourceQuery("acme", (Client,), limit=10, offset=20))
    assert found == [(Client, "7"), (Client, "3")]
    fuzzy = {"multi_match": {"query": "acme", "fuzziness": "AUTO", "lenient": True}}
    exact = {"multi_match": {"query": "acme", "lenient": True}}
    body = {"query": {"bool": {"should": [fuzzy, exact]}}, "_source": False, "from": 20, "size": 10}
    assert sent == [("POST", "/aam-client/_search", body)]


def test_one_request_per_model_in_query_order(dsl):
    dsl.document(Client, "name")
    dsl.document(Sales, "slug")
    sent = dsl.connect(answer(5))
    assert get_sources()[0].search(SourceQuery("zed", (Sales, Client), limit=4)) == [(Sales, "5"), (Client, "5")]
    assert [target for _method, target, _body in sent] == ["/aam-sales/_search", "/aam-client/_search"]


def test_a_hit_becomes_a_candidate_on_the_live_value(dsl, search_resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    acme, hidden = Client.objects.create(name="Acme"), Client.objects.create(name="Avalon", notes="acme")
    dsl.document(Client, "name", "notes")
    dsl.connect(answer(hidden.pk, acme.pk))
    out = search_resolve({"text": "acme", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(acme.pk, "exact", "name")]


def test_documents_names_the_document_of_a_model_with_several(dsl, monkeypatch):
    dsl.document(Client, "name")
    picked = dsl.document(Client, "name", index="aam-client-picked")
    with pytest.raises(ImproperlyConfigured, match=r"needs one .* Document, found: ClientDoc, ClientDoc\."):
        get_sources()[0].document(Client)
    monkeypatch.setattr(sys.modules[__name__], "PICKED", picked)
    source = dsl.configure(DOCUMENTS={"testapp.client": f"{__name__}.PICKED"})
    assert source.document(Client) is picked
    sent = dsl.connect(answer())
    assert source.search(SourceQuery("acme", (Client,), limit=1)) == []
    assert sent[0][1] == "/aam-client-picked/_search"


# --- checks --------------------------------------------------------------------------------------
def test_check(dsl):
    source = get_sources()[0]
    where, package = "ADMIN_API_SEARCH['SOURCES']['site']", dsl.library.__name__
    hint = f"Name one in {where}['OPTIONS']['DOCUMENTS']"
    assert [(m.id, m.msg) for m in source.check()] == [
        (
            "admin_api_mcp_search.E002",
            f"{where}: {label!r} needs one {package} Document, found: none. {hint}[{label!r}].",
        )
        for label in MODELS
    ]
    dsl.document(Client, "name")
    dsl.document(Party, "name")

    @classmethod
    def generate_id(cls, instance):
        return instance.slug

    dsl.document(Sales, "slug", generate_id=generate_id)
    assert [(m.id, m.msg, m.hint) for m in source.check()] == [
        (
            "admin_api_mcp_search.E004",
            f"{where}: SalesDoc.generate_id is overridden, its hit ids are not pks.",
            "Read a Document that keeps the default generate_id (the pk).",
        )
    ]
    source.labels = ("testapp.nope", "testapp", "testapp.sales")  # admin_api_mcp_search.E001 names the first two
    assert [m.id for m in source.check()] == ["admin_api_mcp_search.E004"]


def test_check_names_a_missing_library_and_a_bad_path():
    class Missing(DslSource):
        library = "no_such_dsl_library"

    source = Missing("site", {"DOCUMENTS": {"testapp.party": "tests.nope.Doc"}}, ["testapp.client", "testapp.party"])
    assert [(m.id, m.msg) for m in source.check()] == [
        ("admin_api_mcp_search.E002", "ADMIN_API_SEARCH['SOURCES']['site']: No module named 'no_such_dsl_library'"),
        ("admin_api_mcp_search.E003", "ADMIN_API_SEARCH['SOURCES']['site']: No module named 'tests.nope'"),
    ]


# --- a real server -------------------------------------------------------------------------------
@pytest.fixture
def live(dsl):
    """``dsl`` on the server of ``ELASTICSEARCH_URL`` / ``OPENSEARCH_URL``. ``live.index(model, *fields)``
    registers a Document and indexes the model's rows with the client's bulk helper."""
    variable = f"{dsl.name.upper()}_URL"
    url = os.environ.get(variable) or pytest.skip(f"{variable} is not set")
    dsl.connect(url=url)
    bulk = pytest.importorskip(dsl.helpers).bulk
    created = []

    def index(model, *names, **attrs):
        """A fresh index of a new Document of ``model`` holding its rows, refreshed."""
        document = dsl.document(model, *names, **attrs)
        if document._index.exists():
            document._index.delete()
        document._index.create()
        created.append(document)
        fields = [*names, *attrs]
        rows = [
            {"_index": document._index._name, "_id": obj.pk, "_source": {f: getattr(obj, f) for f in fields}}
            for obj in model.objects.all()
        ]
        bulk(document._get_connection(), rows, refresh=True)

    dsl.index = index
    yield dsl
    for document in created:
        document._index.delete()


@pytest.fixture
def parties(live):
    """Parties in a Document over text, keyword, boolean and date fields."""
    objects = [
        Party.objects.create(name="Acme Trading", code="P-100", joined=datetime.date(2025, 3, 1)),
        Party.objects.create(name="Nile Foods", code="P-200", active=False),
        Party.objects.create(name="مكتبة النور", code="P-300"),
    ]
    live.index(Party, "name", "active", "joined", code=live.library.fields.KeywordField())
    return objects


TYPED_TERMS = [("2025-03-01", Party), ("true", Party), ("42", Sales), ("draft", Sales), ("s-77", Sales)]


def test_live_query_over_mixed_field_types(live, parties):
    acme, nile, arabic = parties
    sales = Sales.objects.create(slug="S-77", value=42, client=Client.objects.create(name="Acme"))
    live.index(Sales, "slug", "date", "value", "status")
    source = get_sources()[0]

    def pks(text, model=Party):
        return [pk for _model, pk in source.search(SourceQuery(text, (model,), limit=10))]

    assert pks("acme") == [str(acme.pk)]
    assert pks("acmee") == [str(acme.pk)]  # a typo
    assert pks("acm") == [str(acme.pk)]  # one edit from "acme"
    assert pks("النور") == [str(arabic.pk)]  # the raw term
    found = pks("P-200")  # a keyword field, its one-edit neighbours after it
    assert found[0] == str(nile.pk) and sorted(found[1:]) == sorted([str(acme.pk), str(arabic.pk)])
    found = {text: sorted(pks(text, model)) for text, model in TYPED_TERMS}
    assert found == {
        "2025-03-01": [str(acme.pk)],
        "true": [str(acme.pk), str(arabic.pk)],
        "42": [str(sales.pk)],
        "draft": [str(sales.pk)],
        "s-77": [str(sales.pk)],
    }


def test_live_resolve_entities(live, parties, search_resolve):
    acme = parties[0]
    out = search_resolve({"text": "acmee", "models": ["testapp.party"]})
    assert picks(out["objects"], "id", "match") == [(acme.pk, "fuzzy")]
    out = search_resolve({"text": "p-100", "models": ["testapp.party"]})
    assert picks(out["objects"], "id", "match") == [(acme.pk, "exact_code")]
    assert search_resolve({"text": "foods", "models": ["testapp.party"]})["objects"]["candidates"][0]["id"] == (
        parties[1].pk
    )
