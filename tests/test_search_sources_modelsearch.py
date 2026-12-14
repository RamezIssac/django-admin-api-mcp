"""ModelSearchSource on modelsearch's SQLite FTS5 backend, its index written on save by the django-tasks
immediate backend. Runs in the nox session ``tests_sources`` (tests.settings_sources)."""

import pytest

pytest.importorskip("modelsearch")

from django.apps import apps

if not apps.is_installed("tests.sourcesapp"):
    pytest.skip("needs tests.settings_sources", allow_module_level=True)

from io import StringIO

from django.core.management import call_command
from django.db import connection
from modelsearch.backends.database.sqlite.sqlite import SQLiteSearchBackend
from modelsearch.query import Fuzzy

from admin_api_mcp.contrib.search.checks import check_sources
from admin_api_mcp.contrib.search.conf import get_sources
from admin_api_mcp.contrib.search.indexer import Indexer, set_indexer
from admin_api_mcp.contrib.search.sources.base import SourceQuery
from admin_api_mcp.contrib.search.sources.modelsearch import ModelSearchSource
from tests.search_site import picks
from tests.sourcesapp.admin import mcp_site
from tests.sourcesapp.models import Customer, Product

BACKEND = "admin_api_mcp.contrib.search.sources.modelsearch.ModelSearchSource"


class TypoBackend(SQLiteSearchBackend):
    """A stand-in for a backend with ``Fuzzy`` (Postgres, Elasticsearch): a ``Fuzzy`` term is
    autocompleted without its last letter."""

    def search(self, query, model_or_queryset, **kwargs):
        """``Fuzzy("acmee")`` finds what ``autocomplete("acme")`` finds."""
        if isinstance(query, Fuzzy):
            return self.autocomplete(query.query_string[:-1], model_or_queryset)
        return super().search(query, model_or_queryset, **kwargs)


class NoTrigramBackend(SQLiteSearchBackend):
    """Postgres without pg_trgm: a ``Fuzzy`` search runs SQL the database refuses. ``depths`` records
    the savepoints open at that moment."""

    depths: list = []

    def search(self, query, model_or_queryset, **kwargs):
        """A ``Fuzzy`` query fails in the database."""
        if isinstance(query, Fuzzy):
            self.depths.append(len(connection.savepoint_ids))
            with connection.cursor() as cursor:
                cursor.execute("SELECT word_similarity('acme', 'acme')")
        return super().search(query, model_or_queryset, **kwargs)


def sources_setting(*models, **options):
    """``ADMIN_API_SEARCH`` with one modelsearch source owning ``models``."""
    return {"SOURCES": {"site": {"BACKEND": BACKEND, "OPTIONS": options, "MODELS": list(models)}}}


@pytest.fixture
def indexer(db):
    """The core's indexer over the sources MCP site (overrides tests/conftest.py)."""
    indexer = Indexer(sites=[mcp_site])
    set_indexer(indexer)
    yield indexer
    set_indexer(None)


@pytest.fixture
def source(settings, indexer):
    """The modelsearch source owning ``sourcesapp.customer``."""
    settings.ADMIN_API_SEARCH = sources_setting("sourcesapp.customer")
    yield get_sources()[0]
    get_sources.cache_clear()


@pytest.fixture
def resolve(search_resolve):
    """``resolve_entities`` on the sources MCP site."""
    return lambda *terms, **args: search_resolve(*terms, site=mcp_site, **args)


def ids(found):
    """The pks of ``(model, pk)`` pairs."""
    return [pk for _model, pk in found]


# --- the query --------------------------------------------------------------------------------
def test_autocomplete_comes_before_search(source):
    nile = Customer.objects.create(name="Nile Foods", tax_id="trad")  # tax_id: whole words only
    acme = Customer.objects.create(name="Acme Trading")  # name: prefixes too
    assert ids(source.search(SourceQuery("trad", (Customer,), limit=10))) == [acme.pk, nile.pk]
    assert ids(source.search(SourceQuery("trading", (Customer,), limit=10))) == [acme.pk]


def test_limit_and_offset_count_merged_results(source):
    nile = Customer.objects.create(name="Nile Foods", tax_id="trad")
    acme = Customer.objects.create(name="Acme Trading")
    assert ids(source.search(SourceQuery("trad", (Customer,), limit=1))) == [acme.pk]
    assert ids(source.search(SourceQuery("trad", (Customer,), limit=1, offset=1))) == [nile.pk]
    assert source.search(SourceQuery("trad", (Customer,), limit=5, offset=2)) == []


def test_models_come_one_after_another_and_an_unindexed_model_finds_nothing(source):
    acme = Customer.objects.create(name="Acme Trading")
    Product.objects.create(name="Acme Widget")
    assert source.search(SourceQuery("acme", (Product, Customer), limit=10)) == [(Customer, acme.pk)]


def test_fuzzy_runs_where_the_backend_supports_it(settings, indexer):
    settings.MODELSEARCH_BACKENDS = {"typo": {"BACKEND": "tests.test_search_sources_modelsearch.TypoBackend"}}
    acme = Customer.objects.create(name="Acme Trading")
    sqlite = ModelSearchSource("site", {}, ["sourcesapp.customer"])
    assert sqlite.search(SourceQuery("acmee", (Customer,), limit=10)) == []  # SQLite raises on Fuzzy
    typo = ModelSearchSource("site", {"BACKEND": "typo"}, ["sourcesapp.customer"])
    assert typo.search(SourceQuery("acmee", (Customer,), limit=10)) == [(Customer, acme.pk)]


def test_a_fuzzy_query_the_database_refuses_runs_in_a_savepoint(settings, indexer):
    settings.MODELSEARCH_BACKENDS = {"pg": {"BACKEND": "tests.test_search_sources_modelsearch.NoTrigramBackend"}}
    NoTrigramBackend.depths.clear()
    acme = Customer.objects.create(name="Acme Trading")
    source = ModelSearchSource("site", {"BACKEND": "pg"}, ["sourcesapp.customer"])
    depth = len(connection.savepoint_ids)
    assert source.search(SourceQuery("acme", (Customer,), limit=10)) == [(Customer, acme.pk)]
    assert NoTrigramBackend.depths == [depth + 1]
    assert Customer.objects.count() == 1  # the transaction still answers


def test_a_double_quote_does_not_break_the_sqlite_backend(source, resolve):
    acme = Customer.objects.create(name="Acme Trading")
    assert ids(source.search(SourceQuery('acme"', (Customer,), limit=10))) == [acme.pk]
    assert source.search(SourceQuery('"', (Customer,), limit=10)) == []
    assert picks(resolve('acme"')["objects"], "id") == [(acme.pk,)]


def test_their_index_follows_saves_through_django_tasks(source):
    acme = Customer.objects.create(name="Acme Trading")
    acme.name = "Zenith Trading"
    acme.save()
    assert ids(source.search(SourceQuery("zenith", (Customer,), limit=10))) == [acme.pk]
    assert source.search(SourceQuery("acme", (Customer,), limit=10)) == []


# --- through resolve_entities -----------------------------------------------------------------
def test_engine_and_modelsearch_candidates_rank_in_one_list(source, resolve):
    widget = Product.objects.create(name="Acme Widget")
    call_command("rebuild_search_index", stdout=StringIO())
    trading = Customer.objects.create(name="Acme Trading")
    out = resolve("acme")
    assert picks(out["objects"], "model", "id", "match", "confidence") == [
        ("sourcesapp.product", widget.pk, "prefix", 0.85),
        ("sourcesapp.customer", trading.pk, "prefix", 0.85),
    ]


def test_prefix_word_and_arabic_terms(source, resolve):
    acme = Customer.objects.create(name="Acme Trading")
    nour = Customer.objects.create(name="مكتبة النور")
    assert picks(resolve("acm")["objects"], "id", "match") == [(acme.pk, "prefix")]
    assert picks(resolve("مكت")["objects"], "id", "match") == [(nour.pk, "prefix")]
    assert picks(resolve("النور")["objects"], "id", "match") == [(nour.pk, "word")]


def test_a_redacted_field_their_index_holds_finds_nothing(source, resolve):
    acme = Customer.objects.create(name="Acme Trading", tax_id="TX-4471")
    assert source.search(SourceQuery("TX-4471", (Customer,), limit=10)) == [(Customer, acme.pk)]
    out = resolve({"text": "TX-4471", "models": ["sourcesapp.customer"]})
    assert out["objects"]["status"] == "none"


def test_the_admin_queryset_scopes_modelsearch_rows(source, resolve):
    south = Customer.objects.create(name="Acme Logistics", region="south")
    assert ids(source.search(SourceQuery("logistics", (Customer,), limit=10))) == [south.pk]
    assert resolve({"text": "logistics", "models": ["sourcesapp.customer"]})["objects"]["status"] == "none"


def test_a_typo_is_found_only_with_fuzzy(settings, source, resolve):
    acme = Customer.objects.create(name="Acme Trading")
    assert resolve({"text": "acmee", "models": ["sourcesapp.customer"]})["objects"]["status"] == "none"
    settings.MODELSEARCH_BACKENDS = {"typo": {"BACKEND": "tests.test_search_sources_modelsearch.TypoBackend"}}
    settings.ADMIN_API_SEARCH = sources_setting("sourcesapp.customer", BACKEND="typo")
    out = resolve({"text": "acmee", "models": ["sourcesapp.customer"]})
    assert picks(out["objects"], "id", "match", "confidence") == [(acme.pk, "fuzzy", 0.53)]  # 0.6 x 0.89


# --- checks -----------------------------------------------------------------------------------
def test_check_names_models_modelsearch_does_not_index(settings, indexer):
    settings.ADMIN_API_SEARCH = sources_setting("sourcesapp.customer", "sourcesapp.product", "sourcesapp.nope", "x")
    assert [(m.id, m.msg) for m in check_sources()] == [
        (
            "admin_api_mcp_search.E002",
            "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: modelsearch does not index 'sourcesapp.product'.",
        ),
        (
            "admin_api_mcp_search.E001",
            "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: unknown model 'sourcesapp.nope'.",
        ),
        ("admin_api_mcp_search.E001", "ADMIN_API_SEARCH['SOURCES']['site']['MODELS']: unknown model 'x'."),
    ]
    assert check_sources()[0].hint == "Subclass modelsearch.index.Indexed and declare search_fields on the model."
    get_sources.cache_clear()
