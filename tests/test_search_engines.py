"""The engine seam: ADMIN_API_SEARCH settings, the engine hooks and the post-filter path of engines without
scope_pushdown."""

import datetime
from dataclasses import replace
from io import StringIO

import pytest
from django.contrib import admin
from django.core import checks
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from admin_api_mcp import AdminApiSite
from admin_api_mcp.contrib.search.checks import check_engine
from admin_api_mcp.contrib.search.conf import get_engine, search_settings
from admin_api_mcp.contrib.search.engines import db as db_engine
from admin_api_mcp.contrib.search.engines.base import OBJECT, Entry, Hit, Scope, SearchEngine, SearchQuery
from admin_api_mcp.contrib.search.engines.db import DatabaseEngine
from admin_api_mcp.mcp import AdminMcpSite
from tests.search_site import PartyAdmin, picks
from tests.testapp.models import Client, Holiday, Party, Payment, Voucher


class MemoryEngine(SearchEngine):
    """Rows in a dict, substring matching, insertion order, no scoping of its own. ``calls`` records
    the writes and the ``prepare`` and ``flush`` hooks in order."""

    scope_pushdown = False

    def __init__(self, name="", options=None):
        super().__init__(name, options)
        self.rows, self.queries, self.calls = {}, [], []

    def prepare(self):
        self.calls.append("prepare")

    def flush(self):
        self.calls.append("flush")

    def upsert(self, entries):
        self.calls.append("upsert")
        self._store(entries)

    def _store(self, entries):
        for e in entries:
            self.rows[(e.kind, e.content_type.pk, e.object_pk, e.field, e.language)] = e

    def delete_rows(self, content_type, object_pk, fields):
        for key in [k for k in self.rows if k[1] == content_type.pk and k[2] == object_pk and k[3] in fields]:
            del self.rows[key]

    def replace_model_rows(self, rows):
        self.calls.append("replace_model_rows")
        self.rows = {k: v for k, v in self.rows.items() if k[0] != "model"}
        self._store(rows)

    def prune(self, content_types, older_than):
        self.calls.append("prune")
        return 0

    def search(self, query):
        self.queries.append(query)
        allowed = {(ct.pk, f) for s in query.scopes for ct in s.content_types for f in s.fields or [None]}
        found, keys = [], []
        for e in self.rows.values():
            field = e.field if query.kind == "object" else None
            if e.kind != query.kind or (e.content_type.pk, field) not in allowed:
                continue
            if query.text in e.norm or e.norm.startswith(query.text[:2]):
                found.append(e)
                if (e.content_type.pk, e.object_pk) not in keys:
                    keys.append((e.content_type.pk, e.object_pk))
        page = set(keys[query.offset : query.offset + query.limit])
        return [
            Hit(e.content_type, e.object_pk, e.field, e.norm, engine_score=0.5)
            for e in found
            if (e.content_type.pk, e.object_pk) in page
        ]


class ScopelessEngine(MemoryEngine):
    """Ignores the scopes: every row whose ``norm`` holds the text, in insertion order."""

    def search(self, query):
        self.queries.append(query)
        found = [e for e in self.rows.values() if e.kind == query.kind and query.text in e.norm]
        keys = list(dict.fromkeys((e.content_type.pk, e.object_pk) for e in found))
        page = set(keys[query.offset : query.offset + query.limit])
        return [
            Hit(e.content_type, e.object_pk, e.field, e.norm, engine_score=0.5)
            for e in found
            if (e.content_type.pk, e.object_pk) in page
        ]


class PaymentAdmin(admin.ModelAdmin):
    search_fields = ["client__name"]  # a relation path only: no index fields


payment_party = admin.AdminSite(name="search_payment_party")
payment_party.register(Payment, PaymentAdmin)  # registered first
payment_party.register(Party, PartyAdmin)
payment_party_mcp = AdminMcpSite(
    AdminApiSite(payment_party, name="search_payment_party_api"), name="search_payment_party_mcp"
)


@pytest.fixture
def memory(settings):
    settings.ADMIN_API_SEARCH = {
        "DEFAULT_ENGINE": "memory",
        "ENGINES": {"memory": {"BACKEND": "tests.test_search_engines.MemoryEngine"}},
    }
    yield get_engine()
    get_engine.cache_clear()


def test_settings_merge_with_the_defaults(settings):
    assert search_settings()["DEFAULT_ENGINE"] == "db"
    assert isinstance(get_engine(), DatabaseEngine)
    settings.ADMIN_API_SEARCH = {"ENGINES": {"memory": {"BACKEND": "tests.test_search_engines.MemoryEngine"}}}
    assert set(search_settings()["ENGINES"]) == {"db", "memory"}
    settings.ADMIN_API_SEARCH = {"DEFAULT_ENGINE": "nope"}
    with pytest.raises(ImproperlyConfigured, match="no engine 'nope'"):
        get_engine()
    get_engine.cache_clear()


def test_commands_prepare_the_engine_and_flush_after_each_write_pass(memory, indexer):
    """Both commands prepare the engine before the first write and flush after the model rows and
    after each model's prune, the no-index-fields path (Payment) included."""
    Party.objects.create(name="Acme")
    call_command("search_index", "ensure", stdout=StringIO())
    calls = memory.calls
    assert calls[:3] == ["prepare", "replace_model_rows", "flush"] and calls.count("prepare") == 1
    prunes = [i for i, call in enumerate(calls) if call == "prune"]
    assert len(prunes) == len(indexer.admins) and all(calls[i + 1] == "flush" for i in prunes)
    memory.calls = []
    call_command("search_index", "ensure", stdout=StringIO())  # nothing changed: no model rebuilt
    assert memory.calls == ["prepare", "replace_model_rows", "flush"]
    memory.calls = []
    call_command("rebuild_search_index", "--model", "testapp.party", stdout=StringIO())
    assert memory.calls == ["prepare", "replace_model_rows", "flush", "upsert", "prune", "flush"]


def test_commands_that_stop_early_leave_the_engine_alone(memory, indexer, monkeypatch):
    """An unknown ``--model`` or a failing engine check ends the command before ``prepare``."""
    with pytest.raises(CommandError, match="Not indexed: nope.thing"):
        call_command("rebuild_search_index", "--model", "nope.thing", stdout=StringIO())
    monkeypatch.setattr(memory, "check", lambda: [checks.Warning("down", hint="start it")])
    with pytest.raises(CommandError, match="down start it"):
        call_command("search_index", "ensure", stdout=StringIO())
    assert memory.calls == []


def test_a_db_site_keeps_its_0_1_0_fingerprint(indexer, settings, monkeypatch):
    """The ``db`` engine has no identity: Party's fingerprint is the one 0.1.0 stored and an upgrade
    rebuilds nothing. A non-empty ``identity()`` joins the fingerprint."""
    settings.LANGUAGES = [("en", "English"), ("ar", "Arabic")]
    v010 = "dede76c980ebd047e4d1360f999ce7160467da25b10ee4707c4c478e6f1b9bd6"
    assert indexer.fingerprint(Party) == v010
    found = set()
    for identity in ("http://127.0.0.1:7700/admin_api_mcp", "http://127.0.0.1:7700/other"):
        monkeypatch.setattr(get_engine(), "identity", lambda identity=identity: identity)
        found.add(indexer.fingerprint(Party))
    assert len(found) == 2 and v010 not in found


def test_base_engine_hooks_are_no_ops():
    """``prepare`` and ``flush`` do nothing and ``identity`` is empty unless an engine overrides them."""
    engine = SearchEngine()
    assert (engine.prepare(), engine.flush(), engine.identity()) == (None, None, "")


def test_post_filter_drops_rows_the_admin_hides(memory, search_resolve, indexer):
    Client.objects.create(name="Bzed hidden")  # ClientAdmin's API queryset: names starting with "A"
    visible = Client.objects.create(name="Azed")
    call_command("rebuild_search_index", stdout=StringIO())
    out = search_resolve({"text": "zed", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match") == [(visible.pk, "contains")]
    assert out["objects"]["status"] == "ambiguous"  # one candidate under 0.7


def test_post_filter_pages_up_to_three_times(memory, search_resolve, indexer):
    for i in range(25):
        Client.objects.create(name=f"Bzed {i}")
    visible = Client.objects.create(name="Azed")
    call_command("rebuild_search_index", stdout=StringIO())
    memory.queries.clear()
    out = search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)
    # limit 1 asks for 2 candidates, 5 x 2 hits per page: the visible row is on page 3
    assert [(q.offset, q.limit) for q in memory.queries if q.kind == "object"] == [(0, 10), (10, 10), (20, 10)]
    assert picks(out["objects"], "id") == [(visible.pk,)]
    for i in range(25, 35):
        Client.objects.create(name=f"Bzed {i}")
    Client.objects.filter(pk=visible.pk).delete()
    Client.objects.create(name="Azed again")
    call_command("rebuild_search_index", stdout=StringIO())
    assert search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)["objects"]["status"] == "none"


def test_fuzzy_hits_score_from_the_engine(memory, search_resolve, indexer):
    Client.objects.create(name="Amadeus")
    call_command("rebuild_search_index", stdout=StringIO())
    out = search_resolve({"text": "amx", "models": ["testapp.client"]})
    assert picks(out["objects"], "label", "match", "confidence") == [("Amadeus", "fuzzy", 0.3)]


def test_fuzzy_confidence_rounds_to_two_places(memory, search_resolve, indexer, monkeypatch):
    Client.objects.create(name="Amadeus")
    call_command("rebuild_search_index", stdout=StringIO())
    search = memory.search
    monkeypatch.setattr(memory, "search", lambda query: [replace(h, engine_score=0.777) for h in search(query)])
    out = search_resolve({"text": "amx", "models": ["testapp.client"]})
    assert picks(out["objects"], "match", "confidence") == [("fuzzy", 0.47)]


def test_post_filter_checks_each_model_against_its_own_queryset(memory, search_resolve, indexer):
    client = Client.objects.create(name="Azed")
    party = Party.objects.create(name="Zed works")
    call_command("rebuild_search_index", stdout=StringIO())
    out = search_resolve({"text": "zed", "models": ["testapp.client", "testapp.party"]})
    assert sorted(picks(out["objects"], "model", "id")) == [("testapp.client", client.pk), ("testapp.party", party.pk)]


def test_post_filter_stops_once_it_has_enough(memory, search_resolve, indexer):
    for i in range(8):
        Client.objects.create(name=f"Bzed {i}")
    visible = [Client.objects.create(name=f"Azed {i}") for i in range(2)]
    call_command("rebuild_search_index", stdout=StringIO())
    memory.queries.clear()
    out = search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)
    # one full page of 10 holds the 2 candidates limit 1 asks for: no second page
    assert [(q.offset, q.limit) for q in memory.queries if q.kind == "object"] == [(0, 10)]
    assert picks(out["objects"], "id") == [(visible[0].pk,)]


def test_database_engine_options(db):
    engine = DatabaseEngine("db", {"TRIGRAM_THRESHOLD": "0.6"})
    assert (engine.name, engine.threshold) == ("db", 0.6)
    assert DatabaseEngine().threshold == 0.4
    assert get_engine().name == "db"
    assert engine.fuzzy is (connection.vendor == "postgresql")


@pytest.mark.parametrize("pushdown", [False, True])
def test_hits_outside_the_targets_are_dropped(settings, search_resolve, indexer, monkeypatch, pushdown):
    """An engine that ignores the scopes still yields only the request's targets, for objects and
    models, and a target without index fields (Payment, registered first) is skipped."""
    scopeless = {"BACKEND": "tests.test_search_engines.ScopelessEngine"}
    settings.ADMIN_API_SEARCH = {"DEFAULT_ENGINE": "scopeless", "ENGINES": {"scopeless": scopeless}}
    monkeypatch.setattr(get_engine(), "scope_pushdown", pushdown)
    Client.objects.create(name="Azed")  # rebuilt first: the first hit is outside the targets
    party = Party.objects.create(name="Zed works")
    call_command("rebuild_search_index", stdout=StringIO())
    out = search_resolve({"text": "zed"}, site=payment_party_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.party", party.pk)]
    out = search_resolve({"text": "s", "kind": "models"}, site=payment_party_mcp)  # "clients" comes first
    assert sorted(picks(out["models"], "model")) == [("testapp.party",), ("testapp.payment",)]


def test_the_engine_is_asked_for_limit_plus_one(memory, search_resolve, indexer, monkeypatch):
    """Objects and models ask the engine for limit + 1 candidates, at least 2 (docs/DESIGN.md)."""
    monkeypatch.setattr(memory, "scope_pushdown", True)
    for limit in (1, 3):
        search_resolve("zed", limit=limit)
    assert [(q.kind, q.limit) for q in memory.queries] == [("object", 2), ("model", 2), ("object", 4), ("model", 4)]


def test_a_term_that_folds_to_nothing_skips_the_engine(memory, search_resolve, indexer):
    """A term that folds to "" finds nothing without asking the engine (which would match every row)."""
    Party.objects.create(name="Acme")
    call_command("rebuild_search_index", stdout=StringIO())
    memory.queries.clear()
    out = search_resolve("\u0640")  # a lone tatweel
    assert (out["objects"]["status"], out["models"]["status"]) == ("none", "none")
    assert memory.queries == []


def test_database_engine_search(db):
    """The db engine returns the rows of the best candidates after the offset, best row first with its
    tier as engine_score. Rank ties go to the content type, code fields count per scope, and rows of
    other content types stay out even when their pk matches an object in scope."""
    engine = DatabaseEngine()
    client_ct, party_ct, voucher_ct, holiday_ct = (
        ContentType.objects.get_for_model(m) for m in (Client, Party, Voucher, Holiday)
    )
    # the tied candidate of the first content type gets the higher pk: pk order alone would flip them
    client_pk, party_pk = ("7", "5") if client_ct.pk < party_ct.pk else ("5", "7")
    Client.objects.create(pk=client_pk, name="Zed")
    Party.objects.create(pk=party_pk, name="Zed", code="zed 2")
    Party.objects.create(pk=client_pk, name="Zedx")
    Voucher.objects.create(code="2025-01-01", title="Other")
    Holiday.objects.create(day=datetime.date(2025, 1, 1), title="Zed holiday")
    engine.upsert(  # one call, one updated_at: only the tier and the content type order the ties
        [
            Entry(OBJECT, client_ct, client_pk, "name", "", "Zed", "zed"),
            Entry(OBJECT, party_ct, party_pk, "name", "", "Zed", "zed"),
            Entry(OBJECT, party_ct, party_pk, "code", "", "zed 2", "zed 2"),
            Entry(OBJECT, party_ct, client_pk, "name", "", "Zedx", "zedx"),
            Entry(OBJECT, holiday_ct, "2025-01-01", "title", "", "Zed holiday", "zed holiday"),
        ]
    )
    parties = Scope([party_ct], ("name", "code"), frozenset(), Party.objects.all())

    def found(scopes, text="zed", **page):
        hits = engine.search(SearchQuery(text, OBJECT, scopes, **page))
        return [(h.content_type.model, h.object_pk, h.field, h.engine_score) for h in hits]

    client_rows = [("client", client_pk, "name", 1.0)]
    party_rows = [("party", party_pk, "name", 1.0), ("party", party_pk, "code", 0.85)]
    first, second = (client_rows, party_rows) if client_ct.pk < party_ct.pk else (party_rows, client_rows)
    clients = Scope([client_ct], ("name",), frozenset(), Client.objects.all())
    assert found([clients, parties], limit=2) == first + second
    assert found([clients, parties], limit=1, offset=1) == second
    assert found([clients, parties], text="") == []
    client_codes = Scope([client_ct], ("name",), frozenset({"name"}), Client.objects.all())
    assert found([client_codes, parties], limit=2) == [*party_rows, ("client", client_pk, "name", 0.95)]
    assert found([Scope([voucher_ct], ("title",), frozenset(), Voucher.objects.all())]) == []


def test_database_engine_upserts_in_batches_and_prune_counts(db):
    """Upserts write UPSERT_BATCH rows per statement, and prune returns the number of rows it deleted."""
    engine = DatabaseEngine()
    party_ct = ContentType.objects.get_for_model(Party)
    count = db_engine.UPSERT_BATCH + 1
    entries = [Entry(OBJECT, party_ct, str(i), "name", "", f"P{i}", f"p{i}") for i in range(count)]
    with CaptureQueriesContext(connection) as queries:
        engine.upsert(entries)
    assert [q["sql"].split(" ", 1)[0] for q in queries] == ["INSERT", "INSERT"]
    assert engine.prune([party_ct], older_than=timezone.now()) == count


def test_unsafe_ctype_check_id(db, monkeypatch):
    """The ctype warning carries the documented id ``admin_api_mcp_search.W001``."""
    monkeypatch.setattr(db_engine, "database_ctype", lambda: "C")
    [warning] = check_engine(databases=["default"])
    assert warning.id == "admin_api_mcp_search.W001"
