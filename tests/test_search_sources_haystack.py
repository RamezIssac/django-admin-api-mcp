"""The Haystack source on Whoosh (RAM storage): its query on the document field, its checks, and the
core's re-match of what the index template holds. Skipped without django-haystack and Whoosh."""

import pytest

pytest.importorskip("haystack")
pytest.importorskip("whoosh")

from haystack import connections, indexes

from admin_api_mcp.contrib.search.conf import get_sources
from admin_api_mcp.contrib.search.sources.base import SourceQuery
from admin_api_mcp.contrib.search.sources.haystack import HaystackSource
from tests.search_site import picks
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party

HAYSTACK = "admin_api_mcp.contrib.search.sources.haystack.HaystackSource"


class ClientIndex(indexes.SearchIndex, indexes.Indexable):
    """Name and notes, through the template ``search/indexes/testapp/client_text.txt``."""

    text = indexes.CharField(document=True, use_template=True)

    def get_model(self):
        """The indexed model."""
        return Client


class PartyIndex(indexes.SearchIndex, indexes.Indexable):
    """Name only."""

    text = indexes.CharField(document=True, model_attr="name")

    def get_model(self):
        """The indexed model."""
        return Party


@pytest.fixture
def index(settings, indexer):
    """The Haystack source owning Client; ``index(*objects)`` writes their documents."""
    settings.ADMIN_API_SEARCH = {"SOURCES": {"site": {"BACKEND": HAYSTACK, "MODELS": ["testapp.client"]}}}
    unified, backend = connections["default"].get_unified_index(), connections["default"].get_backend()
    unified.build(indexes=[ClientIndex(), PartyIndex()])
    backend.clear()
    yield lambda *objects: [backend.update(unified.get_index(type(obj)), [obj]) for obj in objects]
    backend.clear()
    get_sources.cache_clear()


def found(text, *models, limit=10, offset=0):
    """What the configured source returns for ``text``, pks as ints."""
    pairs = get_sources()[0].search(SourceQuery(text, models or (Client,), limit=limit, offset=offset))
    return [(model, int(pk)) for model, pk in pairs]


def test_exact_prefix_and_fuzzy_terms_find_documents(index):
    acme, nile = Client.objects.create(name="Acme Trading"), Client.objects.create(name="Nile Foods")
    index(acme, nile)
    assert found("acme") == [(Client, acme.pk)]
    assert found("nil") == [(Client, nile.pk)]
    long_word = Client.objects.create(name="Mediterranean")
    index(long_word)
    assert found("medit") == [(Client, long_word.pk)]  # a prefix past the fuzzy distance
    assert found("nilee") == [(Client, nile.pk)]  # Whoosh fuzzy reaches unstemmed words only ("acmee" misses)
    assert found("zebra") == []


def test_the_query_reads_the_document_template_and_the_asked_models(index):
    client = Client.objects.create(name="Acme", notes="hunter2")
    party = Party.objects.create(name="Acme Works")
    index(client, party)
    assert found("hunter2") == [(Client, client.pk)]
    assert found("acme") == [(Client, client.pk)]
    assert set(found("acme", Client, Party)) == {(Client, client.pk), (Party, party.pk)}


def test_limit_and_offset_page_the_results(index):
    clients = [Client.objects.create(name=f"Acme {i}") for i in range(3)]
    index(*clients)
    pages = [found("acme", limit=2), found("acme", limit=2, offset=2)]
    assert [len(page) for page in pages] == [2, 1]
    assert sorted(pk for page in pages for _model, pk in page) == [c.pk for c in clients]


def test_using_names_the_connection(index, tmp_path, monkeypatch):
    assert HaystackSource().using == "default"
    whoosh = {"ENGINE": "haystack.backends.whoosh_backend.WhooshEngine", "PATH": str(tmp_path)}
    monkeypatch.setitem(connections.connections_info, "other", whoosh)
    try:
        connections["other"].get_unified_index().build(indexes=[ClientIndex()])
        client = Client.objects.create(name="Zed")
        connections["other"].get_backend().update(ClientIndex(), [client])
        source = HaystackSource("site", {"USING": "other"})
        assert source.search(SourceQuery("zed", (Client,), limit=10)) == [(Client, str(client.pk))]
        assert found("zed") == []  # the default connection holds nothing
    finally:
        connections.thread_local.connections.pop("other", None)


# --- through resolve_entities -------------------------------------------------------------------
def test_resolve_entities_ranks_haystack_candidates(index, search_resolve):
    client = Client.objects.create(name="Acme Trading")
    arabic = Client.objects.create(name="Al-Nour مكتبة النور")
    index(client, arabic)
    out = search_resolve({"text": "acme", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(client.pk, "prefix", "name")]
    out = search_resolve({"text": "النور", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match") == [(arabic.pk, "word")]


def test_a_pk_found_only_through_a_redacted_template_field_answers_none(index, search_resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    client = Client.objects.create(name="Acme Trading", notes="TX-4471")
    index(client)
    assert found("TX-4471") == [(Client, client.pk)]  # the template holds the redacted notes
    assert search_resolve({"text": "TX-4471", "models": ["testapp.client"]})["objects"]["status"] == "none"
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", [], raising=False)
    out = search_resolve({"text": "TX-4471", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(client.pk, "exact", "notes")]


# --- checks -------------------------------------------------------------------------------------
def test_check_names_models_the_index_does_not_hold(index):
    assert get_sources()[0].check() == []
    source = HaystackSource("site", labels=("testapp.client", "testapp.sales", "testapp.nope"))
    (message,) = source.check()
    assert (message.id, message.msg, message.hint) == (
        "admin_api_mcp_search.E002",
        "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: Haystack connection 'default' has no index for 'testapp.sales'.",
        "Add a SearchIndex for the model, or remove it from MODELS.",
    )


def test_check_names_an_unknown_connection(index):
    (message,) = HaystackSource("site", {"USING": "nope"}, ("testapp.client",)).check()
    assert (message.id, message.msg) == (
        "admin_api_mcp_search.E003",
        "ADMIN_API_SEARCH['SOURCES']['site']['OPTIONS']['USING']: The key 'nope' isn't an available connection.",
    )
