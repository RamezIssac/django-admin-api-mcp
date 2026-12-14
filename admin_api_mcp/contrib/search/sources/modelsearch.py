"""A read-only source over modelsearch, Wagtail's search (https://github.com/wagtail/django-modelsearch).

``OPTIONS["BACKEND"]`` names the modelsearch backend (default ``"default"``). The source imports
modelsearch, which the project already runs: admin_api_mcp does not depend on it.
"""

from __future__ import annotations

from django.apps import apps
from django.core import checks
from django.db import DatabaseError, transaction
from modelsearch.backends import get_search_backend
from modelsearch.index import class_is_indexed
from modelsearch.query import Fuzzy

from .base import SearchSource, SourceQuery


class ModelSearchSource(SearchSource):
    """Per model: ``autocomplete()`` (prefixes), then ``search()`` (whole words), then a ``Fuzzy``
    search where the backend supports it (Elasticsearch, OpenSearch, Postgres with modelsearch's
    ``enable_trigram``)."""

    def search(self, query: SourceQuery) -> list[tuple]:
        """``(model, pk)`` of each model's matches in that order, the models one after another."""
        backend = get_search_backend(self.options.get("BACKEND", "default"))
        text = query.text.replace('"', " ").strip()  # the SQLite backend fails on a lone double quote
        end = query.offset + query.limit
        found: dict = {}
        for model in query.models:
            objects = model._default_manager.only("pk")
            for run, term in ((backend.autocomplete, text), (backend.search, text)):
                found.update(dict.fromkeys((model, obj.pk) for obj in run(term, objects)[:end]))
            try:  # in a savepoint: a failed query leaves the request's transaction usable
                with transaction.atomic(using=objects.db):  # pragma: no mutate, None is that alias with one database
                    fuzzy = [(model, obj.pk) for obj in backend.search(Fuzzy(text), objects)[:end]]
            except (NotImplementedError, DatabaseError):  # SQLite, MySQL, fallback; Postgres without pg_trgm
                fuzzy = []
            found.update(dict.fromkeys(fuzzy))
        return list(found)[query.offset : end]

    def check(self) -> list:
        """``admin_api_mcp_search.E002`` for a ``MODELS`` label modelsearch does not index."""
        messages = []
        for label in self.labels:
            try:
                model = apps.get_model(label)
            except (LookupError, ValueError):
                continue  # check_sources reports a label that is not a model
            if not class_is_indexed(model):
                messages.append(
                    checks.Error(
                        f"ADMIN_API_SEARCH['SOURCES'][{self.name!r}]['MODELS']: modelsearch does not index {label!r}.",
                        hint="Subclass modelsearch.index.Indexed and declare search_fields on the model.",
                        id="admin_api_mcp_search.E002",
                    )
                )
        return messages
