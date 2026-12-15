"""Read-only sources: ADMIN_API_SEARCH["SOURCES"], the core re-match on live allowed values, ownership
of index rows, fingerprints and checks, with an in-memory source."""

from io import StringIO

import pytest
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command

from admin_api_mcp.contrib.search.backend import similarity
from admin_api_mcp.contrib.search.checks import check_engine, check_sources
from admin_api_mcp.contrib.search.conf import get_sources, search_settings, source_for
from admin_api_mcp.contrib.search.models import SearchEntry, SearchIndexState
from admin_api_mcp.contrib.search.sources.base import SearchSource, SourceQuery
from tests import search_site
from tests.search_site import picks
from tests.test_search_index import rows
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party, Payment, PaymentLine, Sales

MEMORY = "tests.test_search_sources.MemorySource"


class MemorySource(SearchSource):
    """An index the test fills: ``docs`` maps ``(model, pk)`` to the text it holds, hidden fields
    included. Returns every doc whose text holds the term, in insertion order, whatever the model."""

    def __init__(self, name="", options=None, labels=()):
        super().__init__(name, options, labels)
        self.docs, self.queries, self.problems = {}, [], []

    def add(self, obj, text=None):
        """Index ``obj`` under ``text`` (default: its name)."""
        self.docs[(type(obj), obj.pk)] = text if text is not None else obj.name

    def search(self, query):
        """Docs whose text holds the term, case-insensitively, from ``offset``."""
        self.queries.append(query)
        found = [key for key, text in self.docs.items() if query.text.casefold() in text.casefold()]
        return found[query.offset : query.offset + query.limit]

    def check(self):
        """The messages a test put in ``problems``."""
        return self.problems


def sources_setting(*models, name="site"):
    """``ADMIN_API_SEARCH`` with one memory source owning ``models``."""
    return {"SOURCES": {name: {"BACKEND": MEMORY, "MODELS": list(models)}}}


@pytest.fixture
def source(settings, indexer):
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client")
    yield get_sources()[0]
    get_sources.cache_clear()


# --- settings ---------------------------------------------------------------------------------
def test_sources_default_to_none_and_build_once(settings):
    assert search_settings()["SOURCES"] == {}
    assert get_sources() == [] and source_for(Client) is None
    settings.ADMIN_API_SEARCH = {
        "SOURCES": {"site": {"BACKEND": MEMORY, "MODELS": ["testapp.client"], "OPTIONS": {"A": 1}}}
    }
    (source,) = get_sources()
    assert (type(source), source.name, source.options, source.labels) == (
        MemorySource,
        "site",
        {"A": 1},
        ("testapp.client",),
    )
    assert get_sources()[0] is source
    assert source_for(Client) is source
    assert source_for(Party) is None
    get_sources.cache_clear()


def test_a_source_needs_a_backend_and_a_label_has_one_source(settings):
    settings.ADMIN_API_SEARCH = {"SOURCES": {"site": {"MODELS": ["testapp.client"]}}}
    with pytest.raises(ImproperlyConfigured, match="source 'site' has no BACKEND"):
        get_sources()
    both = {"BACKEND": MEMORY, "MODELS": ["testapp.client"]}
    settings.ADMIN_API_SEARCH = {
        "SOURCES": {"one": both, "two": {**both, "MODELS": ["testapp.party", "testapp.client"]}}
    }
    with pytest.raises(ImproperlyConfigured, match="'testapp.client' is in sources 'one' and 'two'"):
        get_sources()
    settings.ADMIN_API_SEARCH = {"SOURCES": {"one": {**both, "MODELS": ["testapp.client", "testapp.client"]}}}
    assert get_sources()[0].labels == ("testapp.client", "testapp.client")
    get_sources.cache_clear()


def test_the_base_source_finds_nothing_by_itself():
    source = SearchSource()
    assert (source.name, source.options, source.labels, source.check()) == ("", {}, (), [])
    with pytest.raises(NotImplementedError):
        source.search(SourceQuery("acme", (Client,), limit=10))


# --- the query ------------------------------------------------------------------------------
def test_engine_and_source_candidates_rank_in_one_list(source, search_resolve):
    party = Party.objects.create(name="Acme Works")  # the db engine's rows
    call_command("rebuild_search_index", stdout=StringIO())
    client = Client.objects.create(name="Acme Trading")
    source.add(client)
    out = search_resolve("acme")
    assert picks(out["objects"], "model", "id", "match", "confidence") == [
        ("testapp.party", party.pk, "prefix", 0.85),
        ("testapp.client", client.pk, "prefix", 0.85),
    ]
    assert source.queries == [SourceQuery("acme", (Client,), limit=30, offset=0)]  # 5 x (limit 5 + 1)


def test_the_source_gets_the_raw_stripped_term(source, search_resolve):
    client = Client.objects.create(name="Al-Nour مكتبة النور")
    source.add(client)
    out = search_resolve({"text": "  النور ", "models": ["testapp.client"]})
    assert [q.text for q in source.queries] == ["النور"]
    assert picks(out["objects"], "id", "match") == [(client.pk, "word")]


def test_a_pk_found_only_through_a_hidden_field_is_dropped(source, search_resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    client = Client.objects.create(name="Acme", notes="hunter2")
    source.add(client, "Acme hunter2")  # their index holds the redacted field
    out = search_resolve({"text": "hunter2", "models": ["testapp.client"]})
    assert source.queries and out["objects"]["status"] == "none"
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", [], raising=False)
    out = search_resolve({"text": "hunter2", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(client.pk, "exact", "notes")]


def test_a_target_without_allowed_fields_skips_the_source(source, search_resolve, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    source.add(Client.objects.create(name="Acme", notes="hunter2"), "hunter2")
    assert search_resolve({"text": "hunter2", "models": ["testapp.client"]})["objects"]["status"] == "none"
    assert source.queries == []


def test_a_target_without_value_paths_leaves_the_next_one(settings, indexer, search_resolve, monkeypatch):
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client", "testapp.party")
    source = get_sources()[0]
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["nope"], raising=False)  # no value path
    party = Party.objects.create(name="Zed works")
    source.add(party)
    out = search_resolve({"text": "zed", "models": ["testapp.client", "testapp.party"]})
    assert picks(out["objects"], "model", "id") == [("testapp.party", party.pk)]
    get_sources.cache_clear()


def test_a_contains_match_is_kept_below_the_similarity_floor(source, search_resolve):
    client = Client.objects.create(name="Abcdefzed")
    source.add(client)
    assert similarity("zed", "abcdefzed") < 0.7
    out = search_resolve({"text": "zed", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match") == [(client.pk, "contains")]


def test_the_admin_queryset_scopes_source_rows(source, search_resolve):
    source.add(Client.objects.create(name="Bzed hidden"))  # ClientAdmin's API queryset: names starting with "A"
    visible = Client.objects.create(name="Azed")
    source.add(visible)
    out = search_resolve({"text": "zed", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match") == [(visible.pk, "contains")]


def test_a_stale_source_row_is_rechecked_on_the_live_value(source, search_resolve):
    client = Client.objects.create(name="Afresh foods")
    source.add(client)
    Client.objects.filter(pk=client.pk).update(name="Afresh produce")  # no signal: their index is stale
    assert search_resolve({"text": "foods", "models": ["testapp.client"]})["objects"]["status"] == "none"


def test_models_outside_the_query_are_dropped(source, search_resolve):
    source.add(Party.objects.create(name="Zed party"))  # the source answers for Client only
    client = Client.objects.create(name="Azed")
    source.add(client)
    out = search_resolve({"text": "zed"})
    assert picks(out["objects"], "model", "id") == [("testapp.client", client.pk)]


def test_source_rows_come_in_pk_order_on_a_tie(source, search_resolve):
    first, second = Client.objects.create(name="Azed one"), Client.objects.create(name="Azed two")
    source.add(second)
    source.add(first)
    out = search_resolve({"text": "azed", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match") == [(first.pk, "prefix"), (second.pk, "prefix")]


def test_code_fields_and_relation_paths_are_rematched(settings, indexer, search_resolve, monkeypatch):
    settings.ADMIN_API_SEARCH = sources_setting("testapp.sales")
    source = get_sources()[0]
    monkeypatch.setattr(testadmin.SalesAdmin, "api_search_fields", ["slug", "client__name"])
    sale = Sales.objects.create(slug="S-77", client=Client.objects.create(name="Acme"))
    source.add(sale, "S-77 Acme")
    out = search_resolve({"text": "s-77", "models": ["testapp.sales"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(sale.pk, "exact_code", "slug")]
    out = search_resolve({"text": "acme", "models": ["testapp.sales"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(sale.pk, "exact", "client__name")]
    get_sources.cache_clear()


def test_a_code_field_at_the_end_of_a_long_relation_path(settings, indexer, search_resolve, monkeypatch):
    settings.ADMIN_API_SEARCH = sources_setting("testapp.payment")
    source = get_sources()[0]
    api_admin = search_site.api_site.get_api_admin(search_site.site._registry[Payment])
    monkeypatch.setattr(api_admin, "search_fields", ["lines__sales__slug"])
    sale = Sales.objects.create(slug="S-9", client=Client.objects.create(name="Acme"))
    payment = Payment.objects.create(client=sale.client)
    PaymentLine.objects.create(payment=payment, sales=sale)
    source.add(payment, "S-9")
    out = search_resolve({"text": "s-9", "models": ["testapp.payment"]})
    assert picks(out["objects"], "id", "match", "matched_field") == [(payment.pk, "exact_code", "lines__sales__slug")]
    get_sources.cache_clear()


# --- the similarity floor -------------------------------------------------------------------
@pytest.mark.parametrize(
    "term, value, expected",
    [
        ("acmee", "acme trading", 0.89),
        ("acne", "acme trading", 0.75),
        ("invoices", "invoice 2024", 0.93),
        ("smyth", "john smith", 0.8),
        ("ahmad ali", "said ahmed ali", 0.89),
        ("mohamed", "muhammad saleh", 0.67),
        ("tx-4471", "acme trading", 0.14),
        ("zebre", " ".join(["x"] * 63 + ["zebra"]), 0.8),
        ("zebre", " ".join(["x"] * 64 + ["zebra"]), 0.0),  # past the first 64 words
        ("zebre", "", 0.0),
        ("ali x", "foo ali", 0.5),  # runs of two words only: not "ali" alone (0.75)
    ],
)
def test_similarity(term, value, expected):
    assert round(similarity(term, value), 2) == expected


def test_fuzzy_source_rows_keep_the_floor(source, search_resolve):
    client = Client.objects.create(name="Acme Trading")
    source.add(client, "acne acme mohamed")
    out = search_resolve({"text": "acne", "models": ["testapp.client"]})
    assert picks(out["objects"], "id", "match", "confidence") == [(client.pk, "fuzzy", 0.45)]  # 0.6 x 0.75
    Client.objects.filter(pk=client.pk).update(name="Amuhammad")
    source.docs[(Client, client.pk)] = "mohamed"
    assert similarity("mohamed", "amuhammad") < 0.7
    assert search_resolve({"text": "mohamed", "models": ["testapp.client"]})["objects"]["status"] == "none"


def test_a_row_at_the_floor_is_kept(source, search_resolve, monkeypatch):
    client = Client.objects.create(name="Acme Trading")
    source.add(client, "acne")
    monkeypatch.setattr("admin_api_mcp.contrib.search.backend.SearchEntityBackend.source_similarity", 0.75)
    assert picks(search_resolve({"text": "acne", "models": ["testapp.client"]})["objects"], "id") == [(client.pk,)]
    monkeypatch.setattr("admin_api_mcp.contrib.search.backend.SearchEntityBackend.source_similarity", 0.76)
    assert search_resolve({"text": "acne", "models": ["testapp.client"]})["objects"]["status"] == "none"


# --- paging ---------------------------------------------------------------------------------
def test_source_pages_up_to_three_times_then_reports_more(source, search_resolve):
    for i in range(25):
        source.add(Client.objects.create(name=f"Bzed {i}"))
    visible = Client.objects.create(name="Azed")
    source.add(visible)
    out = search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)
    # limit 1 asks for 2 candidates, 5 x 2 results per page: the visible row is on page 3
    assert [(q.offset, q.limit) for q in source.queries] == [(0, 10), (10, 10), (20, 10)]
    assert picks(out["objects"], "id") == [(visible.pk,)] and out["objects"]["more"] is False
    del source.docs[(Client, visible.pk)]
    for i in range(25, 35):
        source.add(Client.objects.create(name=f"Bzed {i}"))
    source.add(visible)  # behind 35 hidden rows: three full pages find nothing
    out = search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)
    assert (out["objects"]["status"], out["objects"]["more"]) == ("none", True)


def test_source_paging_stops_once_it_has_enough(source, search_resolve):
    for i in range(8):
        source.add(Client.objects.create(name=f"Bzed {i}"))
    visible = [Client.objects.create(name=f"Azed {i}") for i in range(2)]
    for client in visible:
        source.add(client)
    out = search_resolve({"text": "zed", "models": ["testapp.client"]}, limit=1)
    assert [(q.offset, q.limit) for q in source.queries] == [(0, 10)]
    assert picks(out["objects"], "id") == [(visible[0].pk,)] and out["objects"]["more"] is True


# --- index rows ---------------------------------------------------------------------------------
def test_a_source_owned_model_has_no_index_fields_and_no_save_callback(
    source, indexer, django_capture_on_commit_callbacks
):
    assert indexer.index_fields(Client) == ()
    assert indexer.index_fields(Party) == ("name", "code")
    with django_capture_on_commit_callbacks() as callbacks:
        Client.objects.create(name="Acme")
    assert callbacks == []
    with django_capture_on_commit_callbacks() as callbacks:
        Party.objects.create(name="Acme")
    assert len(callbacks) == 1


def test_fingerprint_names_the_owning_source_only(settings, indexer):
    before = {model: indexer.fingerprint(model) for model in (Client, Party)}
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client")
    assert indexer.fingerprint(Party) == before[Party]
    owned = indexer.fingerprint(Client)
    assert owned != before[Client]
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client", name="other")
    assert indexer.fingerprint(Client) not in (owned, before[Client])
    other_backend = {"BACKEND": "tests.test_search_sources.OtherSource", "MODELS": ["testapp.client"]}
    settings.ADMIN_API_SEARCH = {"SOURCES": {"site": other_backend}}
    assert indexer.fingerprint(Client) not in (owned, before[Client])
    get_sources.cache_clear()


class OtherSource(MemorySource):
    """A second backend path for the fingerprint test."""


def test_moving_a_model_into_a_source_and_back(settings, indexer):
    client = Client.objects.create(name="Acme")
    call_command("search_index", "ensure", stdout=StringIO())
    assert rows(Client) == [(str(client.pk), "name", "acme")]
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client")
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: testapp.client\n" in out.getvalue()
    assert rows(Client) == []
    assert SearchEntry.objects.filter(kind="model", content_type__model="client").exists()  # label rows stay
    settings.ADMIN_API_SEARCH = {}
    call_command("search_index", "ensure", stdout=StringIO())
    assert rows(Client) == [(str(client.pk), "name", "acme")]
    assert SearchIndexState.objects.filter(label="testapp.client").count() == 1
    get_sources.cache_clear()


# --- checks -----------------------------------------------------------------------------------
def test_server_checks_run_with_the_database_tag_and_in_ensure(settings, indexer, monkeypatch):
    assert SearchSource().check_server() == []
    settings.ADMIN_API_SEARCH = sources_setting("testapp.client")
    down = [checks.Error("server down", id="memory.E002")]
    monkeypatch.setattr(get_sources()[0], "check_server", lambda: down)
    assert check_sources() == check_engine(databases=None) == []
    assert check_engine(databases=["default"]) == down
    with pytest.raises(CommandError, match="server down"):
        call_command("search_index", "ensure", stdout=StringIO())
    get_sources.cache_clear()


def test_check_sources(settings, indexer):
    assert check_sources() == []
    labels = ["testapp.client", "testapp.nope", "testapp", "testapp.Client", "testapp.tag"]
    settings.ADMIN_API_SEARCH = sources_setting(*labels)
    get_sources()[0].problems.append(checks.Error("index missing", id="memory.E001"))
    messages = check_sources()
    assert [(m.id, m.msg) for m in messages] == [
        ("memory.E001", "index missing"),
        ("admin_api_mcp_search.E001", "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: unknown model 'testapp.nope'."),
        ("admin_api_mcp_search.E001", "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: unknown model 'testapp'."),
        ("admin_api_mcp_search.E001", "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: unknown model 'testapp.Client'."),
        (
            "admin_api_mcp_search.W002",
            "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: no MCP site indexes 'testapp.tag'.",
        ),
    ]
    assert [m.hint for m in messages[2:4]] == ["Use a model label ('auth.user').", "Write 'testapp.client'."]
    assert isinstance(messages[-1], checks.Warning)
    get_sources.cache_clear()


def test_ensure_stops_on_a_source_error_only(source, indexer):
    source.problems.append(checks.Warning("slow index", id="memory.W001"))
    call_command("search_index", "ensure", stdout=StringIO())
    source.problems.append(checks.Error("index missing", hint="Run their rebuild.", id="memory.E001"))
    with pytest.raises(CommandError, match="^index missing Run their rebuild.$"):
        call_command("search_index", "ensure", stdout=StringIO())
