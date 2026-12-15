"""Meilisearch indexes a project already fills (django-meili, for one) as a read-only source.

One index per model, keyed by the model's pk: each hit's index primary key is read as the pk. ``OPTIONS``
holds ``URL``, ``API_KEY``, ``TIMEOUT_MS`` and ``INDEXES`` (``{label: index uid}``, default the model's class name).
"""

from __future__ import annotations

from django.apps import apps
from django.core import checks

from .. import meili
from .base import SearchSource, SourceQuery


class MeilisearchSource(SearchSource):
    """Candidates from one ``multi_search`` over the indexes of the asked models, with Meilisearch's
    prefix and typo matching."""

    def __init__(self, name: str = "", options: dict | None = None, labels=()):
        """Build the client from ``options``."""
        super().__init__(name, options, labels)
        self.url, _, self.client = meili.client(self.options)
        self.keys = {}  # index uid -> its primary key attribute

    def index_uid(self, model) -> str:
        """The index of ``model``: ``OPTIONS["INDEXES"][label]``, else the class name (django-meili's default)."""
        return self.options.get("INDEXES", {}).get(model._meta.label_lower, model.__name__)

    def key(self, uid: str) -> str:
        """The primary key attribute of the index ``uid``, read once per process."""
        if uid not in self.keys:
            self.keys[uid] = self.client.get_index(uid).primary_key
        return self.keys[uid]

    def search(self, query: SourceQuery) -> list[tuple]:
        """``(model, pk)`` of the hits of ``query.text``, each model's best first, one request for all."""
        uids = [self.index_uid(model) for model in query.models]
        found = self.client.multi_search(
            [
                {
                    "indexUid": uid,
                    "q": query.text,
                    "limit": query.limit,
                    "offset": query.offset,
                    "attributesToRetrieve": [self.key(uid)],
                }
                for uid in uids
            ]
        )["results"]
        return [
            (model, hit[self.key(uid)])
            for model, uid, result in zip(query.models, uids, found)
            for hit in result["hits"]
        ]

    def check_server(self) -> list:
        """``W003`` for a server that does not answer, ``E002`` for a model without an index, ``E006`` for an
        index whose hits leave out its primary key."""
        where = f"ADMIN_API_SEARCH['SOURCES'][{self.name!r}]"
        if not self.client.is_healthy():
            return [
                checks.Warning(
                    f"{where}: Meilisearch at {self.url} is not reachable.",
                    hint=f"Start the server or fix {where}['OPTIONS']['URL'].",
                    id="admin_api_mcp_search.W003",
                )
            ]
        messages = []
        for label in self.labels:
            try:
                uid = self.index_uid(apps.get_model(label))
            except (LookupError, ValueError):
                continue  # admin_api_mcp_search.E001
            try:
                index = self.client.get_index(uid)
            except meili.sdk().errors.MeilisearchApiError as error:
                messages.append(
                    checks.Error(
                        f"{where}['MODELS']: no Meilisearch index for {label!r}: {error.message}",
                        hint=f"Name its index in {where}['OPTIONS']['INDEXES'], or remove it from MODELS.",
                        id="admin_api_mcp_search.E002",
                    )
                )
                continue
            displayed = index.get_displayed_attributes()
            if "*" not in displayed and index.primary_key not in displayed:
                messages.append(
                    checks.Error(
                        f"{where}: Meilisearch index {uid!r} does not display its primary key {index.primary_key!r}.",
                        hint="Add it to the index's displayedAttributes (django-meili: MeiliMeta.displayed_fields).",
                        id="admin_api_mcp_search.E006",
                    )
                )
        return messages
