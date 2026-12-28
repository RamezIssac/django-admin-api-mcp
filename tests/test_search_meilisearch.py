"""MeilisearchEngine on the test server (nox -s tests_meilisearch): the index setup, each write, the search
contract, flush on a failed task, the check, and resolve_entities on top. Runs with tests.settings_sources and MEILI_URL."""

import datetime
import sys
import uuid
from io import StringIO

import pytest
from django.conf import settings

if not hasattr(settings, "MEILI_OPTIONS"):
    pytest.skip("needs MEILI_URL and tests.settings_sources", allow_module_level=True)

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from meilisearch.errors import MeilisearchApiError

from admin_api_mcp.contrib.search import meili
from admin_api_mcp.contrib.search.conf import get_engine
from admin_api_mcp.contrib.search.engines.base import MODEL, OBJECT, Entry, Scope, SearchQuery
from admin_api_mcp.contrib.search.engines.meilisearch import (
    FILTERABLE,
    SEARCHABLE,
    MeilisearchEngine,
    MeilisearchTaskError,
)
from admin_api_mcp.contrib.search.indexer import Indexer
from tests.search_site import mcp_site, picks
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party, Sales

BACKEND = "admin_api_mcp.contrib.search.engines.meilisearch.MeilisearchEngine"


def meili_settings(settings, **options) -> dict:
    """``ADMIN_API_SEARCH`` with the Meilisearch engine on the test server, ``options`` on top."""
    options = {**settings.MEILI_OPTIONS, **options}
    return {"DEFAULT_ENGINE": "meili", "ENGINES": {"meili": {"BACKEND": BACKEND, "OPTIONS": options}}}


@pytest.fixture
def engine(meili_client, settings, db):
    """The engine on an index of its own, deleted after the test."""
    uid = f"test_{uuid.uuid4().hex}"
    settings.ADMIN_API_SEARCH = meili_settings(settings, INDEX=uid)
    yield get_engine()
    meili_client.wait_for_task(meili_client.delete_index(uid).task_uid)


@pytest.fixture
def ct(db):
    """The content types of two test models."""
    return {model: ContentType.objects.get_for_model(model) for model in (Client, Party)}


def obj(content_type, pk, field, norm):
    """An object row."""
    return Entry(OBJECT, content_type, str(pk), field, "", norm, norm)


def label(content_type, field, norm, language="en"):
    """A model row."""
    return Entry(MODEL, content_type, None, field, language, norm, norm)


def stored(engine) -> set:
    """``(kind, content type id, pk, field, norm)`` of every stored document, after a flush."""
    engine.flush()
    docs = engine.client.index(engine.index_uid).get_documents({"limit": 1000}).results
    return {(d.kind, d.content_type, d.object_pk, d.field, d.norm) for d in docs}


def found(engine, text, scopes, kind=OBJECT, limit=6, offset=0) -> list:
    """``(content type id, pk, field, norm)`` of the engine's hits, in order."""
    engine.flush()
    hits = engine.search(SearchQuery(text, kind, scopes, limit=limit, offset=offset))
    return [(h.content_type.pk, h.object_pk, h.field, h.norm) for h in hits]


def test_prepare_creates_the_index_once(engine):
    engine.prepare()
    assert engine.client.get_index(engine.index_uid).primary_key == "id"
    settings = engine.client.index(engine.index_uid).get_settings()
    assert (settings["searchableAttributes"], settings["filterableAttributes"]) == (SEARCHABLE, FILTERABLE)
    tasks = engine.client.get_tasks({"indexUids": [engine.index_uid]}).total
    engine.prepare()
    assert engine.client.get_tasks({"indexUids": [engine.index_uid]}).total == tasks


def test_first_write_prepares_the_index(engine, ct):
    engine.upsert([obj(ct[Client], 1, "name", "acme trading")])
    assert engine.prepared
    engine.flush()
    [doc] = engine.client.index(engine.index_uid).get_documents().results
    assert doc.object_key == f"{ct[Client].pk}:1"
    assert stored(engine) == {(OBJECT, ct[Client].pk, "1", "name", "acme trading")}


def test_upsert_replaces_a_row_and_delete_rows_removes_fields(engine, ct):
    c = ct[Client]
    engine.upsert([obj(c, 1, "name", "acme"), obj(c, 1, "notes", "a@x.io"), obj(c, 2, "name", "nile")])
    engine.upsert([obj(c, 1, "name", "acme trading")])
    engine.delete_rows(c, "1", ["notes"])
    engine.delete_rows(c, "1", [])
    engine.upsert([])
    assert engine.last_task is not None
    engine.flush()
    engine.upsert([])
    assert engine.last_task is None  # nothing queued
    assert stored(engine) == {(OBJECT, c.pk, "1", "name", "acme trading"), (OBJECT, c.pk, "2", "name", "nile")}


def test_replace_model_rows_keeps_object_rows(engine, ct):
    c = ct[Client]
    engine.upsert([obj(c, 1, "name", "acme")])
    engine.replace_model_rows([label(c, "verbose_name", "client"), label(c, "verbose_name_plural", "clients")])
    engine.replace_model_rows([label(c, "verbose_name", "customer")])
    assert stored(engine) == {(OBJECT, c.pk, "1", "name", "acme"), (MODEL, c.pk, None, "verbose_name", "customer")}


def test_prune_deletes_older_object_rows_of_the_content_types(engine, ct):
    c, p = ct[Client], ct[Party]
    engine.upsert([obj(c, 1, "name", "old"), obj(p, "P-1", "name", "old party"), label(c, "model_name", "client")])
    engine.flush()
    cutoff = datetime.datetime.now(datetime.timezone.utc)
    engine.upsert([obj(c, 2, "name", "new")])
    assert engine.prune([c], older_than=cutoff) == 0
    assert stored(engine) == {
        (OBJECT, c.pk, "2", "name", "new"),
        (OBJECT, p.pk, "P-1", "name", "old party"),
        (MODEL, c.pk, None, "model_name", "client"),
    }


def test_search_pages_candidates_and_returns_their_rows(engine, ct):
    c = ct[Client]
    engine.upsert(
        [
            obj(c, 1, "name", "acme trading"),
            obj(c, 1, "notes", "acme@x.io"),
            obj(c, 2, "name", "acme logistics"),
            obj(c, 2, "notes", "on hold"),
            obj(c, 3, "name", "nile foods"),
        ]
    )
    scope = Scope([c], ("name", "notes"))
    rows = found(engine, "acme", [scope])
    assert (c.pk, "2", "notes", "on hold") not in rows  # a candidate's rows that miss the term stay out
    pks = [pk for _ct, pk, _f, _n in rows]
    assert set(pks) == {"1", "2"}
    assert pks == sorted(pks, key=pks.index)  # each candidate's rows together
    first, second = found(engine, "acme", [scope], limit=1), found(engine, "acme", [scope], limit=1, offset=1)
    assert {r[1] for r in first} | {r[1] for r in second} == {"1", "2"}
    assert len({r[1] for r in first}) == len({r[1] for r in second}) == 1
    assert found(engine, "acme", [Scope([c], ("notes",))]) == [(c.pk, "1", "notes", "acme@x.io")]
    assert found(engine, "nile", [scope], limit=1) == [(c.pk, "3", "name", "nile foods")]
    assert found(engine, "zzz", [scope]) == []
    assert found(engine, "", [scope]) == found(engine, "acme", []) == []


def test_search_scopes_kind_and_content_type(engine, ct):
    c, p = ct[Client], ct[Party]
    engine.upsert([obj(c, 1, "name", "acme"), obj(p, 'A"\\1', "name", "acme widget")])
    engine.replace_model_rows([label(c, "verbose_name", "acme client")])
    assert found(engine, "acme", [Scope([p], ("name",))]) == [(p.pk, 'A"\\1', "name", "acme widget")]
    assert found(engine, "acme", [Scope([c])], kind=MODEL) == [(c.pk, None, "verbose_name", "acme client")]


def test_search_scores_and_orders_each_candidates_rows(engine, ct):
    c = ct[Client]
    engine.upsert([obj(c, 1, "name", "acme trading"), obj(c, 1, "notes", "acmee@x.io")])
    engine.flush()
    hits = engine.search(SearchQuery("acme", OBJECT, [Scope([c], ("name", "notes"))]))
    assert [h.field for h in hits] == ["name", "notes"]
    assert 0 < hits[1].engine_score < hits[0].engine_score <= 1


def test_flush_raises_on_a_failed_task_once(engine, ct):
    engine.upsert([obj(ct[Client], 1, "name", "acme")])
    engine.flush()
    engine.flush()  # nothing queued
    index = engine.client.index(engine.index_uid)
    engine.client.wait_for_task(index.update_filterable_attributes([]).task_uid)
    engine.prune([ct[Client]], older_than=datetime.datetime.now(datetime.timezone.utc))
    with pytest.raises(MeilisearchTaskError, match=r"^Meilisearch task \d+ \(documentDeletion\) failed: \{"):
        engine.flush()
    engine.upsert([obj(ct[Client], 2, "name", "nile")])
    engine.flush()


def test_a_failed_setup_task_raises(engine):
    engine.prepare()
    with pytest.raises(MeilisearchTaskError, match="indexCreation"):  # a second creation fails
        engine._wait(engine.client.create_index(engine.index_uid).task_uid)


def test_prepare_raises_other_api_errors(meili_client, settings):
    engine = MeilisearchEngine("meili", {**settings.MEILI_OPTIONS, "INDEX": "bad index uid!"})
    with pytest.raises(MeilisearchApiError, match="invalid_index_uid"):
        engine.prepare()


def test_waits_use_the_timeout_option(engine, ct, monkeypatch):
    waits, wait = [], engine.client.wait_for_task
    monkeypatch.setattr(engine, "timeout_ms", 30000)
    monkeypatch.setattr(engine.client, "wait_for_task", lambda uid, **kw: waits.append(kw) or wait(uid, **kw))
    engine.upsert([obj(ct[Client], 1, "name", "acme")])  # prepare() waits for the index creation
    engine.flush()
    assert waits and all(kw == {"timeout_in_ms": 30000} for kw in waits)


def test_options_and_identity():
    engine = MeilisearchEngine("meili", {"URL": "http://proxy/MEILI-X/", "API_KEY": "k", "INDEX": "i", "TIMEOUT_MS": 5})
    assert (engine.url, engine.index_uid, engine.timeout_ms) == ("http://proxy/MEILI-X", "i", 5)
    assert (engine.client.config.api_key, engine.client.config.timeout) == ("k", 0.005)
    assert engine.identity() == "http://proxy/MEILI-X/i"
    engine.flush()  # nothing queued: no request to the unreachable URL
    defaults = MeilisearchEngine()
    assert (defaults.name, defaults.url, defaults.index_uid, defaults.timeout_ms) == (
        "meili",
        "http://127.0.0.1:7700",
        "admin_api_mcp",
        60000,
    )
    assert (defaults.client.config.api_key, defaults.client.config.timeout) == (None, 60)


def test_a_missing_sdk_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "meilisearch", None)
    with pytest.raises(ImproperlyConfigured) as raised:
        meili.sdk()
    assert str(raised.value) == (
        "The Meilisearch engine and source need the meilisearch SDK: pip install 'django-admin-api-mcp[meilisearch]'."
    )


def test_check(engine):
    assert engine.check() == []
    down = MeilisearchEngine("meili", {"URL": "http://127.0.0.1:9"})
    [error] = down.check()
    assert (error.id, error.msg) == ("admin_api_mcp_search.E005", "Meilisearch at http://127.0.0.1:9 is not reachable.")
    assert error.hint == "Start the server or fix ADMIN_API_SEARCH['ENGINES']['meili']['OPTIONS']['URL']."


def test_fingerprint_names_the_index(engine, settings):
    before = Indexer(sites=[mcp_site]).fingerprint(Client)
    settings.ADMIN_API_SEARCH = meili_settings(settings, INDEX=f"{engine.index_uid}_other")
    assert Indexer(sites=[mcp_site]).fingerprint(Client) != before


def test_search_index_ensure_builds_a_fresh_index(indexer, engine):
    client = Client.objects.create(name="Acme Trading")
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: " in out.getvalue() and "testapp.client" in out.getvalue()
    assert (OBJECT, ContentType.objects.get_for_model(Client).pk, str(client.pk), "name", "acme trading") in stored(
        engine
    )
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: nothing" in out.getvalue()


# --- resolve_entities on the engine ----------------------------------------------------------------
@pytest.fixture
def resolve(engine, search_resolve):
    """``search_resolve`` after the engine's queued writes are done."""

    def do(*terms, **args):
        engine.flush()
        return search_resolve(*terms, **args)

    return do


@pytest.fixture
def data(engine, indexer):
    """Clients (the API lists names starting with "A"), parties and sales, indexed by ``rebuild_search_index``."""
    clients = {
        name: Client.objects.create(name=name, notes=notes)
        for name, notes in [("Acme Trading", "TX-4471"), ("Bob Logistics", ""), ("Amira", "")]
    }
    parties = {name: Party.objects.create(name=name, code=code) for name, code in [("Acme Widget", "AW-1")]}
    parties["Nile Foods"] = Party.objects.create(name="Nile Foods")
    parties["مكتبة النور"] = Party.objects.create(name="مكتبة النور")
    sales = Sales.objects.create(slug="S-77", client=clients["Acme Trading"])
    call_command("rebuild_search_index", stdout=StringIO())
    return {"clients": clients, "parties": parties, "sales": sales}


def test_prefix_across_models_is_ambiguous(resolve, data):
    out = resolve("acme")
    assert out["objects"]["status"] == "ambiguous"
    assert sorted(picks(out["objects"], "label", "match", "confidence", "matched_field")) == [
        ("Acme Trading", "prefix", 0.85, "name"),
        ("Acme Widget", "prefix", 0.85, "name"),
    ]


def test_two_words_resolve_one_object(resolve, data):
    out = resolve("Acme  TRADING")
    assert out["objects"]["status"] == "unique"
    assert picks(out["objects"], "label", "match", "confidence") == [("Acme Trading", "exact", 1.0)]


def test_typo_is_fuzzy(resolve, data):
    out = resolve("tradng")
    assert picks(out["objects"], "label", "match") == [("Acme Trading", "fuzzy")]
    assert 0 < out["objects"]["candidates"][0]["confidence"] < 0.6


@pytest.mark.parametrize(
    "term, label, match",
    [("النور", "مكتبة النور", "word"), ("مكت", "مكتبة النور", "prefix"), ("nil", "Nile Foods", "prefix")],
)
def test_arabic_and_prefix_terms(resolve, data, term, label, match):
    out = resolve(term)
    assert out["objects"]["status"] == "unique"
    assert picks(out["objects"], "label", "match") == [(label, match)]


def test_code_field_matches_exact_code(resolve, data):
    out = resolve("aw-1")
    assert picks(out["objects"], "label", "match", "matched_field") == [("Acme Widget", "exact_code", "code")]
    out = resolve("s-77")
    assert picks(out["objects"], "label", "match", "matched_field") == [("S-77", "exact_code", "slug")]


def test_get_queryset_scopes_the_candidates(resolve, data):
    assert resolve("logistics")["objects"]["status"] == "none"


def test_redacted_field_is_never_stored_or_found(engine, indexer, resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    Client.objects.create(name="Acme Trading", notes="TX-4471")
    call_command("rebuild_search_index", stdout=StringIO())
    assert resolve("TX-4471")["objects"]["status"] == "none"
    assert {field for kind, _ct, _pk, field, _norm in stored(engine) if kind == OBJECT} == {"name"}


def test_model_labels(resolve, data):
    out = resolve("parties")
    assert picks(out["models"], "model", "match") == [("testapp.party", "exact")]


def test_signals_keep_rows_current(resolve, data, indexed):
    with indexed():
        Client.objects.create(name="Apex Freight")
    assert picks(resolve("apex")["objects"], "label") == [("Apex Freight",)]
    with indexed():
        party = data["parties"]["Nile Foods"]
        party.name = "Nile Fresh"
        party.save()
    assert resolve("foods")["objects"]["status"] == "none"
    assert picks(resolve("fresh")["objects"], "label") == [("Nile Fresh",)]
    with indexed():
        data["parties"]["Acme Widget"].delete()
    assert picks(resolve("widget")["objects"], "label") == []


def test_a_child_is_found_through_the_parent(engine, indexer, resolve, indexed):
    """A multi-table child with its own admin answers a field that points to the parent, once, with the
    parent admin's scoping; a search on the child keeps its own result."""
    from admin_api_mcp.contrib.search.indexer import set_indexer
    from tests.test_search_children import FOR_PARTY, family_mcp
    from tests.testapp.models import Vendor

    set_indexer(Indexer(sites=[family_mcp]))
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", city="Cairo")
        party = Party.objects.create(name="Nile Bank")
        Party.objects.create(name="Private Nile")  # the family's party admin hides it
    out = resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp)
    assert sorted(picks(out["objects"], "id")) == sorted([(party.pk,), (vendor.pk,)])
    assert {c["model"] for c in out["objects"]["candidates"]} == {"testapp.party"}
    out = resolve({"text": "nile", "models": ["testapp.vendor"]}, site=family_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", vendor.pk)]
    out = resolve({"text": "nile supplies", "kind": "objects"}, site=family_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", vendor.pk)]
