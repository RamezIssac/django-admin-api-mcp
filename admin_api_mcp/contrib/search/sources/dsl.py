"""Sources over the Documents of django-elasticsearch-dsl and django-opensearch-dsl: one code path over
the two registries. The library is imported on first use, the core does not depend on it."""

from __future__ import annotations

from django.apps import apps
from django.core import checks
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from .base import SearchSource, SourceQuery


class DslSource(SearchSource):
    """A ``multi_match`` over each model's Document. ``OPTIONS["DOCUMENTS"]`` (``{label: dotted path}``)
    names the Document of a model that has several."""

    library = ""  # the import package: its ``registries.registry`` and ``Document``

    def document(self, model: type) -> type:
        """The Document this source queries for ``model``."""
        label = model._meta.label_lower
        path = self.options.get("DOCUMENTS", {}).get(label)
        if path:
            return import_string(path)
        documents = import_string(f"{self.library}.registries.registry").get_documents(models=[model])
        if len(documents) != 1:
            names = ", ".join(sorted(doc.__name__ for doc in documents)) or "none"
            raise ImproperlyConfigured(
                f"{label!r} needs one {self.library} Document, found: {names}. "
                f"Name one in ADMIN_API_SEARCH['SOURCES'][{self.name!r}]['OPTIONS']['DOCUMENTS'][{label!r}]."
            )
        return documents.pop()

    def search(self, query: SourceQuery) -> list[tuple]:
        """``(model, hit.meta.id)``, best first per model: one request per model, each sliced by
        ``offset`` and ``limit``. The fuzzy clause matches text and keyword fields, the exact one also
        numbers, dates and booleans."""
        fuzzy = {"multi_match": {"query": query.text, "fuzziness": "AUTO", "lenient": True}}
        exact = {"multi_match": {"query": query.text, "lenient": True}}
        found = []
        for model in query.models:
            search = self.document(model).search().query("bool", should=[fuzzy, exact]).source(False)
            found += [(model, hit.meta.id) for hit in search[query.offset : query.offset + query.limit]]
        return found

    def check(self) -> list:
        """``E002`` for a model without exactly one Document to query, ``E003`` for a ``DOCUMENTS`` path
        that does not import, ``E004`` for a Document whose ``generate_id`` is not the pk."""
        messages, where = [], f"ADMIN_API_SEARCH['SOURCES'][{self.name!r}]"
        for label in self.labels:
            try:
                model = apps.get_model(label)
            except (LookupError, ValueError):
                continue  # admin_api_mcp_search.E001
            try:
                document = self.document(model)
            except (ImportError, ImproperlyConfigured) as error:
                code = "E003" if label in self.options.get("DOCUMENTS", {}) else "E002"
                messages.append(checks.Error(f"{where}: {error}", id=f"admin_api_mcp_search.{code}"))
                continue
            default = import_string(f"{self.library}.Document").generate_id
            if document.generate_id.__func__ is not default.__func__:
                messages.append(
                    checks.Error(
                        f"{where}: {document.__name__}.generate_id is overridden, its hit ids are not pks.",
                        hint="Read a Document that keeps the default generate_id (the pk).",
                        id="admin_api_mcp_search.E004",
                    )
                )
        return messages


class ElasticsearchDslSource(DslSource):
    """The Documents of django-elasticsearch-dsl, on the connection each Document uses."""

    library = "django_elasticsearch_dsl"


class OpenSearchDslSource(DslSource):
    """The Documents of django-opensearch-dsl, on the connection each Document uses."""

    library = "django_opensearch_dsl"
