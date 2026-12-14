"""A django-haystack index as a read-only source (https://django-haystack.readthedocs.io).

``OPTIONS["USING"]`` names the Haystack connection, default ``"default"``. The query runs on the
document field (what the index template holds); the core re-matches every pk.
"""

from __future__ import annotations

from django.apps import apps
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from haystack import connections
from haystack.query import SQ, SearchQuerySet

from .base import SearchSource, SourceQuery


class HaystackSource(SearchSource):
    """Candidates from the Haystack connection ``OPTIONS["USING"]``: exact, prefix and fuzzy lookups
    on its document field."""

    @property
    def using(self) -> str:
        """The Haystack connection alias."""
        return self.options.get("USING", "default")

    def search(self, query: SourceQuery) -> list[tuple]:
        """``(model, pk)`` of the documents of ``query.models`` matching ``query.text``, best first."""
        text, field = query.text, connections[self.using].get_unified_index().document_field
        lookups = SQ(**{field: text}) | SQ(**{f"{field}__startswith": text}) | SQ(**{f"{field}__fuzzy": text})
        results = SearchQuerySet().using(self.using).models(*query.models).filter(lookups)
        return [(result.model, result.pk) for result in results[query.offset : query.offset + query.limit]]

    def check(self) -> list:
        """``E003`` for an unknown connection, ``E002`` for a ``MODELS`` label the index does not hold."""
        where = f"ADMIN_API_SEARCH['SOURCES'][{self.name!r}]"
        try:
            held = {
                model._meta.label_lower for model in connections[self.using].get_unified_index().get_indexed_models()
            }
        except ImproperlyConfigured as error:
            return [checks.Error(f"{where}['OPTIONS']['USING']: {error}", id="admin_api_mcp_search.E003")]
        known = {model._meta.label_lower for model in apps.get_models()}
        return [
            checks.Error(
                f"{where}['MODELS']: Haystack connection {self.using!r} has no index for {label!r}.",
                hint="Add a SearchIndex for the model, or remove it from MODELS.",
                id="admin_api_mcp_search.E002",
            )
            for label in self.labels
            if label in known and label not in held
        ]
