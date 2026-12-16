"""The Meilisearch source on indexes django-meili writes (tests/meiliapp): its query, the INDEXES option, its
checks, and the core's re-match of what the index holds. Runs with tests.settings_sources and MEILI_URL."""

import pytest
from django.conf import settings
from django.core import checks

if not hasattr(settings, "MEILI_OPTIONS"):
    pytest.skip("needs MEILI_URL and tests.settings_sources", allow_module_level=True)

from admin_api_mcp.contrib.search.conf import get_sources
from admin_api_mcp.contrib.search.sources.base import SourceQuery
from admin_api_mcp.contrib.search.sources.meilisearch import MeilisearchSource
from tests.meiliapp.models import IndexedClient, IndexedParty
from tests.search_site import picks
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party

SOURCE = "admin_api_mcp.contrib.search.sources.meilisearch.MeilisearchSource"


@pytest.fixture
def source(meili_client, settings, indexer):
    """The source owning Client and Party, on emptied django-meili indexes. ``DEBUG`` makes django-meili
    wait for each write."""
    settings.DEBUG = True
    for uid in ("Client", "Party"):
        meili_client.wait_for_task(meili_client.index(uid).delete_all_documents().task_uid)
    models = ["testapp.client", "testapp.party"]
    settings.ADMIN_API_SEARCH = {
        "SOURCES": {"site": {"BACKEND": SOURCE, "OPTIONS": settings.MEILI_OPTIONS, "MODELS": models}}
    }
    yield get_sources()[0]
    get_sources.cache_clear()


@pytest.fixture
def scratch_index(meili_client):
    """``scratch_index(uid, primary_key, documents, **settings)`` writes an index the test owns, deleted after."""
    made = []

    def make(uid, primary_key, documents, **index_settings):
        made.append(uid)
        meili_client.wait_for_task(meili_client.create_index(uid, {"primaryKey": primary_key}).task_uid)
        index = meili_client.index(uid)
        if index_settings:
            meili_client.wait_for_task(index.update_settings(index_settings).task_uid)
        meili_client.wait_for_task(index.add_documents(documents).task_uid)

    yield make
    for uid in made:
        meili_client.wait_for_task(meili_client.delete_index(uid).task_uid)


def found(text, *models, limit=10, offset=0):
    """What the configured source returns for ``text`` over ``models`` (default Client)."""
    return get_sources()[0].search(SourceQuery(text, models or (Client,), limit=limit, offset=offset))


def test_prefix_typo_and_arabic_terms_find_documents(source):
    acme = IndexedClient.objects.create(name="Acme Trading")
    arabic = IndexedClient.objects.create(name="مكتبة النور")
    assert found("acm") == [(Client, str(acme.pk))]
    assert found("tradng") == [(Client, str(acme.pk))]
    assert found("النور") == [(Client, str(arabic.pk))]
    assert found("zebra") == []


def test_one_request_reads_the_index_of_each_asked_model(source):
    client = IndexedClient.objects.create(name="Acme", notes="hunter2")
    party = IndexedParty.objects.create(name="Acme Works")
    assert found("hunter2") == [(Client, str(client.pk))]
    assert found("acme", Client, Party) == [(Client, str(client.pk)), (Party, str(party.pk))]
    assert found("acme", Party) == [(Party, str(party.pk))]


def test_limit_and_offset_page_each_model(source):
    clients = [IndexedClient.objects.create(name=f"Acme {i}") for i in range(3)]
    pages = [found("acme", limit=2), found("acme", limit=2, offset=2)]
    assert [len(page) for page in pages] == [2, 1]
    assert sorted(int(pk) for page in pages for _model, pk in page) == [c.pk for c in clients]


def test_django_meili_deletes_reach_the_source(source):
    client = IndexedClient.objects.create(name="Acme")
    client.delete()
    assert found("acme") == []


def test_indexes_names_an_index_keyed_by_id(source, scratch_index, settings):
    client = Client.objects.create(name="Zed Holdings")
    scratch_index("testapp-Client", "id", [{"id": client.pk, "title": "Zed Holdings"}])
    other = MeilisearchSource(options={**settings.MEILI_OPTIONS, "INDEXES": {"testapp.client": "testapp-Client"}})
    assert (other.name, other.labels) == ("", ())
    assert other.index_uid(Client) == "testapp-Client" and other.index_uid(Party) == "Party"
    assert other.search(SourceQuery("zed", (Client,), limit=10)) == [(Client, client.pk)]
    assert found("zed") == []  # the default index "Client" holds nothing


# --- through resolve_entities -------------------------------------------------------------------
def test_resolve_entities_ranks_meilisearch_candidates(source, search_resolve):
    client = IndexedClient.objects.create(name="Acme Trading")
    arabic = IndexedParty.objects.create(name="مكتبة النور")
    out = search_resolve({"text": "acme", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(client.pk, "prefix", "name")]
    out = search_resolve({"text": "النور", "models": ["testapp.party"]})
    assert picks(out["objects"], "id", "match") == [(arabic.pk, "word")]


def test_a_pk_found_only_through_a_redacted_field_answers_none(source, search_resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    client = IndexedClient.objects.create(name="Acme Trading", notes="TX-4471")
    assert found("TX-4471") == [(Client, str(client.pk))]  # django-meili indexed the redacted notes
    assert search_resolve({"text": "TX-4471", "models": ["testapp.client"]})["objects"]["status"] == "none"
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", [], raising=False)
    out = search_resolve({"text": "TX-4471", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(client.pk, "exact", "notes")]


def test_a_stale_document_answers_by_the_live_value(source, search_resolve):
    client = IndexedClient.objects.create(name="Acme Trading")
    Client.objects.filter(pk=client.pk).update(name="Acme Fresh")  # no signal: the index keeps "Trading"
    assert found("trading") == [(Client, str(client.pk))]
    assert search_resolve({"text": "trading", "models": ["testapp.client"]})["objects"]["status"] == "none"


# --- checks -------------------------------------------------------------------------------------
def test_plain_check_does_not_call_the_server(source, monkeypatch):
    calls = []
    monkeypatch.setattr(source.client, "is_healthy", lambda: calls.append("health") or True)
    monkeypatch.setattr(source.client, "get_index", lambda uid: calls.append(uid) or 1 / 0)
    checks.run_checks()
    assert calls == []
    with pytest.raises(ZeroDivisionError):  # the database-tagged check reads the index
        checks.run_checks(databases=["default"])
    assert calls == ["health", "Client"]


def test_timeout_ms_is_the_clients_http_timeout(settings):
    options = {**settings.MEILI_OPTIONS, "TIMEOUT_MS": 2500}
    assert MeilisearchSource("site", options).client.config.timeout == 2.5
    assert MeilisearchSource("site", {}).client.config.timeout == 60


def test_check_passes_on_django_meili_indexes(source):
    assert source.check() == source.check_server() == []


def test_check_warns_about_an_unreachable_server():
    (message,) = MeilisearchSource("site", {"URL": "http://127.0.0.1:9"}, ("testapp.client",)).check_server()
    assert (message.id, message.level, message.msg, message.hint) == (
        "admin_api_mcp_search.W003",
        30,
        "ADMIN_API_SEARCH['SOURCES']['site']: Meilisearch at http://127.0.0.1:9 is not reachable.",
        "Start the server or fix ADMIN_API_SEARCH['SOURCES']['site']['OPTIONS']['URL'].",
    )


def test_check_names_each_model_without_an_index(source, settings):
    labels = ("testapp.nope", "testapp.client", "testapp.sales", "testapp.tag")
    message, tag = MeilisearchSource("site", settings.MEILI_OPTIONS, labels).check_server()
    assert tag.msg.endswith("'testapp.tag': Index `Tag` not found.")
    assert (message.id, message.msg, message.hint) == (
        "admin_api_mcp_search.E002",
        "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: no Meilisearch index for 'testapp.sales': Index `Sales` not found.",
        "Name its index in ADMIN_API_SEARCH['SOURCES']['site']['OPTIONS']['INDEXES'], or remove it from MODELS.",
    )


def test_check_names_an_index_that_hides_its_primary_key(source, scratch_index, settings):
    scratch_index("hidden_key", "pk", [{"pk": "1", "id": "1", "name": "Acme"}], displayedAttributes=["id", "name"])
    options = {**settings.MEILI_OPTIONS, "INDEXES": {"testapp.client": "hidden_key"}}
    (message,) = MeilisearchSource("site", options, ("testapp.client", "testapp.party")).check_server()
    assert (message.id, message.msg) == (
        "admin_api_mcp_search.E006",
        "ADMIN_API_SEARCH['SOURCES']['site']: Meilisearch index 'hidden_key' does not display its primary key 'pk'.",
    )
    assert message.hint == "Add it to the index's displayedAttributes (django-meili: MeiliMeta.displayed_fields)."
