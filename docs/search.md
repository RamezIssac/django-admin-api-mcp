# Search index and search sources

`resolve_entities` turns the names a user typed into records and models. Without this app it runs
each admin's own search (`LiveEntityBackend`, see [resolving names](mcp.md#resolving-names)). The
opt-in app `admin_api_mcp.contrib.search` adds an index: one query finds names across all models and
catches typos.

Two kinds of backends feed it:

- an **engine** stores rows the app writes from your admins (`db`, the default, or Meilisearch);
- a **source** reads a search index your project already runs (Haystack, modelsearch, Elasticsearch,
  OpenSearch, Meilisearch) for the models you assign to it, read only.

Every candidate, from an engine or a source, goes through the admin's `get_queryset(request)` and is
re-matched on the live values of the fields the request may search. A pk found only through a redacted
([sensitive fields](rest-api.md#sensitive-fields)) or stale value is dropped.

## Install

```python
INSTALLED_APPS = [..., "admin_api_mcp", "admin_api_mcp.contrib.search"]
```

```bash
python manage.py migrate                  # the table, and on Postgres pg_trgm with a GIN index
python manage.py search_index ensure      # every deploy, after migrate
```

Installing the app switches `resolve_entities` to the index.

## What is indexed

- Rows come from each MCP-exposed admin (minus `resolve_excluded_models`): its `search_fields` and
  `api_search_fields` that are local text or number fields (relation paths, dates and booleans are
  skipped), plus `verbose_name`, `verbose_name_plural` and `model_name` under every `LANGUAGES` code.
  Text is folded on both sides: accents, case, Arabic letter variants and digits, the Arabic article.
- Admin hooks: `get_search_index_fields()` replaces the derived field list, `search_index_code_fields`
  adds fields whose exact match is `exact_code`, `search_aliases = {"en": ["bills"]}` adds model names.
- A multi-table child with its own admin (django-polymorphic children too) keeps its rows under its own
  model, with its admin's fields plus those of each parent admin. A search on the parent alone (a `for_field`
  that points to the parent, `models` naming the parent, or a user who may see only the parent) finds the
  child's object once, with the parent's id, the parent admin's search fields and `get_queryset(request)`.
  When the child's admin is searched in the same call, the object answers there, with the child admin's
  search fields. Example: `Order.party` points to `Party` and `Vendor(Party)` has its own admin; "nile"
  through `{"model": "app.order", "field": "party"}` returns the vendor "Nile Supplies" as `app.party`.
- Saves and deletes update rows on commit, including `QuerySet.delete()` and bulk deletes through the
  admin, REST and MCP. The `post_delete` receiver turns off Django's fast delete: every
  `QuerySet.delete()` in the project loads its rows first. `QuerySet.update()`, bulk writes and
  `loaddata` are not seen; every hit is still checked against the admin's `get_queryset(request)`.
- `search_index ensure` refreshes the label rows and rebuilds the models whose index fields, languages,
  engine, source or indexed multi-table children changed; it exits non-zero on a check message of the engine (a Postgres database
  with a `C` or `POSIX` ctype) or an error of a source ([system checks](#system-checks)). `rebuild_search_index [--model app.Model] [--models-only] [--batch-size 1000]`
  rebuilds in batches.
- For a bulk load or delete, run it inside `with indexing_suspended():`
  (`admin_api_mcp.contrib.search.indexer`) and run `rebuild_search_index` afterwards; only writes in
  that thread or task skip the index.

## Settings

```python
ADMIN_API_SEARCH = {
    "DEFAULT_ENGINE": "db",                      # the ENGINES entry that holds the rows
    "ENGINES": {                                 # merged over {"db": {"BACKEND": "...DatabaseEngine"}}
        "db": {
            "BACKEND": "admin_api_mcp.contrib.search.engines.db.DatabaseEngine",
            "OPTIONS": {"TRIGRAM_THRESHOLD": 0.4},
        },
    },
    "SOURCES": {                                 # default {}: the engine holds every model
        "site": {
            "BACKEND": "admin_api_mcp.contrib.search.sources.haystack.HaystackSource",
            "OPTIONS": {"USING": "default"},
            "MODELS": ["shop.customer", "shop.order"],
        },
    },
}
```

- `MODELS` takes model labels of admins an MCP site exposes. A label in two sources is
  `ImproperlyConfigured`.
- For a model in a source, the engine keeps only its label rows. The source's library keeps the
  object index, its signals and its rebuild (`rebuild_index`, `rebuild_modelsearch_index`,
  `search_index --rebuild`).
- Moving a model into a source or out of it changes its rebuild fingerprint: the next
  `search_index ensure` prunes or rebuilds its object rows.

Note: list the fields agents may match in the admin's `search_fields` (or `api_search_fields`) and not
only in the source's index, because the core re-matches each candidate on the admin's fields.

## Engines

| Engine | `BACKEND` | Install | `OPTIONS` |
|---|---|---|---|
| `db` | `admin_api_mcp.contrib.search.engines.db.DatabaseEngine` | included | `TRIGRAM_THRESHOLD` (default 0.4) |
| Meilisearch | `admin_api_mcp.contrib.search.engines.meilisearch.MeilisearchEngine` | `pip install 'django-admin-api-mcp[meilisearch]'` | `URL` (default `http://127.0.0.1:7700`), `API_KEY`, `INDEX` (default `admin_api_mcp`), `TIMEOUT_MS` (default 60000) |

- **`db`.** The table `admin_api_mcp_search_entry`, on every database. Exact, prefix and contains
  matches in SQL; on Postgres with `pg_trgm` a trigram pass adds `fuzzy` matches (confidence
  `0.6 x word_similarity`, at `TRIGRAM_THRESHOLD` and above).
- **Meilisearch.** All rows in the one index `INDEX`, with Meilisearch's typo tolerance for `fuzzy`
  matches. The engine creates the index and its settings before its first read or write, and
  `search_index ensure` waits for its writes and fails on a failed task. `TIMEOUT_MS` is the client's
  HTTP timeout and the wait for a task. With an external engine the `db` table stays empty.

```python
ADMIN_API_SEARCH = {
    "DEFAULT_ENGINE": "meili",
    "ENGINES": {
        "meili": {
            "BACKEND": "admin_api_mcp.contrib.search.engines.meilisearch.MeilisearchEngine",
            "OPTIONS": {"URL": "http://127.0.0.1:7700", "API_KEY": os.environ["MEILI_API_KEY"]},
        },
    },
}
```

Your own engine subclasses `admin_api_mcp.contrib.search.engines.base.SearchEngine`: `upsert`,
`delete_rows`, `replace_model_rows`, `prune`, `search` (hits carry an `engine_score` from 0 to 1), and
the flag `scope_pushdown`. Three hooks default to no-ops: `prepare()` creates the index before
`search_index ensure` and `rebuild_search_index` write, `flush()` waits for queued writes after the
model rows and after each model's rebuild, and `identity()` names the stored index in the rebuild
fingerprint. Engines without `scope_pushdown` get their hits filtered through the admin's
`get_queryset(request)`.

## Sources

| Source | `BACKEND` | Install | `OPTIONS` |
|---|---|---|---|
| Haystack | `admin_api_mcp.contrib.search.sources.haystack.HaystackSource` | your django-haystack | `USING`: the Haystack connection (default `"default"`) |
| modelsearch (Wagtail search) | `admin_api_mcp.contrib.search.sources.modelsearch.ModelSearchSource` | your modelsearch | `BACKEND`: the modelsearch backend (default `"default"`) |
| Elasticsearch | `admin_api_mcp.contrib.search.sources.dsl.ElasticsearchDslSource` | your django-elasticsearch-dsl | `DOCUMENTS`: `{label: dotted path}` for a model with several Documents |
| OpenSearch | `admin_api_mcp.contrib.search.sources.dsl.OpenSearchDslSource` | your django-opensearch-dsl | `DOCUMENTS`, as for Elasticsearch |
| Meilisearch | `admin_api_mcp.contrib.search.sources.meilisearch.MeilisearchSource` | `pip install 'django-admin-api-mcp[meilisearch]'` | `URL`, `API_KEY`, `TIMEOUT_MS` (as the engine), `INDEXES`: `{label: index uid}` |

Each source asks its library for the pks of a page of matches per request; the core then reads the
live rows. What each needs from your index:

- **Haystack.** A `SearchIndex` for each model in `MODELS` on the connection `USING`. The query runs
  exact, `__startswith` and `__fuzzy` lookups on the document field, so the index template decides
  what is searched. Whoosh fuzzy-matches unstemmed words only (`nilee` reaches `Nile`, `acmee` does
  not reach `Acme`).
- **modelsearch.** Each model in `MODELS` is `Indexed`. Per model: `autocomplete()` (its
  `AutocompleteField`s), then `search()` (its `SearchField`s), then a `Fuzzy` search where the backend
  supports it (Elasticsearch, OpenSearch, Postgres with trigrams). The `Fuzzy` search runs in a
  savepoint and is skipped where the backend raises.
- **Elasticsearch and OpenSearch.** One `Document` per model in the library's registry, or one named
  in `DOCUMENTS`, with the default `generate_id` (the hit id is the pk). Per model one request: a
  lenient `multi_match` with `fuzziness: "AUTO"` over the index's default fields, and a lenient exact
  one for numbers, dates and booleans. Each Document's own connection is used.
- **Meilisearch.** One index per model, keyed by the model's pk: each hit's index primary key is read
  as the pk, and the index displays that key. The index name defaults to the model's class name;
  `INDEXES` names others. One `multi_search` request per page covers all the source's models.

| Library writing the Meilisearch index | Index name | Primary key | `INDEXES` entry |
|---|---|---|---|
| django-meili 0.0.15 | `MeiliMeta.index_name`, default the class name | `pk` (`MeiliMeta.primary_key`) | only for a non-default `index_name` |
| django-meilisearch 0.2.0 | the index class's `name` | the model's pk field | yes |
| wagtail-meilisearch 1.1.3 | `app_label-ModelName` | `id` | yes |

- wagtail-meilisearch writes `id=item.id`: a model whose pk field is not `id` is not keyed by its pk.
- django-meili with `MeiliMeta.primary_key` set to another field keys the index by that field, and
  `displayed_fields` without the key hides it (check `E006`).

Your own source subclasses `admin_api_mcp.contrib.search.sources.base.SearchSource` and implements
`search(query)`, which returns `(model, pk)` pairs best first for `query.text` (the raw term),
`query.models`, `query.limit` and `query.offset`. It may add `check()` (setup checks, run by every
`check`) and `check_server()` (checks that call its server, run with `check --database default` and by
`search_index ensure`).

## System checks

| Id | Level | Raised by | When |
|---|---|---|---|
| `admin_api_mcp_search.E001` | error | `check` | a `SOURCES` `MODELS` entry is not a model label |
| `admin_api_mcp_search.W002` | warning | `check` | no MCP site indexes a `MODELS` label |
| `admin_api_mcp_search.E002` | error | Haystack, modelsearch, DSL `check`; Meilisearch `check --database default` | the source has no index for a `MODELS` label (DSL: no single Document, or the library is not installed) |
| `admin_api_mcp_search.E003` | error | Haystack, DSL `check` | an `OPTIONS` entry names nothing: Haystack `USING`, DSL `DOCUMENTS` |
| `admin_api_mcp_search.E004` | error | DSL `check` | a Document overrides `generate_id`, its hit ids are not pks |
| `admin_api_mcp_search.E005` | error | Meilisearch engine, `check --database default` | the engine's server does not answer |
| `admin_api_mcp_search.E006` | error | Meilisearch source, `check --database default` | the index does not display its primary key |
| `admin_api_mcp_search.W003` | warning | Meilisearch source, `check --database default` | the source's server does not answer |
| `admin_api_mcp_search.W001` | warning | `db` engine, `check --database default` | a Postgres database ctype of `C` or `POSIX` (pg_trgm finds no Arabic trigrams) |

`search_index ensure` runs the engine's and the sources' checks first. It stops on any engine message and on a
source error; a source warning (`W003`) does not stop it.

Design and internals: [DESIGN.md §14.10](DESIGN.md#1410-search-index-admin_api_mcpcontribsearch).
