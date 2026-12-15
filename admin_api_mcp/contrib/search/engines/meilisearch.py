"""The ``MeilisearchEngine``: the object and model rows of the search contrib in one Meilisearch index. The
engine stores folded rows and finds candidates; the core post-filters them through each admin's
``get_queryset(request)`` and scores them."""

from __future__ import annotations

import hashlib
import json
import time

from django.contrib.contenttypes.models import ContentType
from django.core import checks

from .. import meili
from .base import MODEL, OBJECT, Hit, SearchEngine

SEARCHABLE = ["norm"]
FILTERABLE = ["kind", "content_type", "field", "object_key", "indexed_at"]
DOCUMENT_TASKS = ["documentAdditionOrUpdate", "documentDeletion"]
ROWS_LIMIT = 1000  # pragma: no mutate, rows of one page's candidates; Meilisearch caps maxTotalHits at 1000


class MeilisearchTaskError(Exception):
    """A Meilisearch task of this engine failed."""

    def __init__(self, task):
        """Name the task, its type, its status and its error."""
        super().__init__(f"Meilisearch task {task.uid} ({task.type}) {task.status}: {task.error}")


def quote(value) -> str:
    """``value`` as a filter string literal."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def any_of(values) -> str:
    """A filter list of string literals, for ``IN``."""
    return "[" + ", ".join(quote(value) for value in values) + "]"


def object_key(content_type_id: int, object_pk: str | None) -> str:
    """The ``distinct`` key of a row: one per object, one per model for the model rows."""
    return f"{content_type_id}:{object_pk}"


def scope_filter(query) -> str:
    """The rows of ``query.kind`` that ``query.scopes`` allow: content types, and fields for object rows."""
    parts = []
    for scope in query.scopes:
        part = f"content_type IN {any_of(ct.pk for ct in scope.content_types)}"
        if query.kind == OBJECT:
            part += f" AND field IN {any_of(scope.fields)}"
        parts.append(f"({part})")
    return f"kind = {quote(query.kind)} AND ({' OR '.join(parts)})"


class MeilisearchEngine(SearchEngine):
    """Rows in the Meilisearch index ``OPTIONS["INDEX"]``. Writes are queued tasks; :meth:`flush` waits for
    them. Each process prepares the index once before its first read or write."""

    def __init__(self, name: str = "meili", options: dict | None = None):
        """Read ``URL``, ``API_KEY``, ``INDEX`` and ``TIMEOUT_MS`` from ``options``."""
        super().__init__(name, options)
        self.url, self.client = meili.client(self.options)
        self.index_uid = self.options.get("INDEX", "admin_api_mcp")
        self.timeout_ms = int(self.options.get("TIMEOUT_MS", 60000))
        self.prepared = False  # pragma: no mutate, None reads the same
        self.first_task = self.last_task = None  # uids of the document tasks queued since the last flush

    @property
    def index(self):
        """The index, prepared on first use in this process."""
        if not self.prepared:
            self.prepare()
        return self.client.index(self.index_uid)

    def _wait(self, task_uid: int) -> None:
        """Wait for a task; raise :class:`MeilisearchTaskError` unless it succeeded."""
        task = self.client.wait_for_task(task_uid, timeout_in_ms=self.timeout_ms)
        if task.status != "succeeded":
            raise MeilisearchTaskError(task)

    def _queued(self, task) -> None:
        """Record a document task for the next :meth:`flush`."""
        if self.first_task is None:
            self.first_task = task.task_uid
        self.last_task = task.task_uid

    # --- hooks ------------------------------------------------------------------------------------
    def prepare(self) -> None:
        """Create the index when missing and apply the searchable and filterable attributes when they differ."""
        index = self.client.index(self.index_uid)
        try:
            settings = index.get_settings()
        except meili.sdk().errors.MeilisearchApiError as error:
            if error.code != "index_not_found":
                raise
            self._wait(self.client.create_index(self.index_uid, {"primaryKey": "id"}).task_uid)
            settings = {}
        wanted = {"searchableAttributes": SEARCHABLE, "filterableAttributes": FILTERABLE}
        if any(settings.get(key) != value for key, value in wanted.items()):
            self._wait(index.update_settings(wanted).task_uid)
        self.prepared = True

    def flush(self) -> None:
        """Wait for the document tasks queued since the last flush; raise if one of them failed."""
        if self.last_task is None:
            return
        first, last = self.first_task, self.last_task
        self.client.wait_for_task(last, timeout_in_ms=self.timeout_ms)
        self.first_task = self.last_task = None
        found = self.client.get_tasks(
            {
                "indexUids": [self.index_uid],
                "types": DOCUMENT_TASKS,
                "statuses": ["failed"],  # pragma: no mutate, Meilisearch reads "FAILED" the same
                "from": last,
                "limit": 1,  # pragma: no mutate, found[0] is the same with more
            }
        ).results
        if found and found[0].uid >= first:
            raise MeilisearchTaskError(found[0])

    def identity(self) -> str:
        """The server URL and the index name, without the key."""
        return f"{self.url}/{self.index_uid}"

    def check(self) -> list:
        """``admin_api_mcp_search.E005`` when the server does not answer its health check."""
        if self.client.is_healthy():
            return []
        return [
            checks.Error(
                f"Meilisearch at {self.url} is not reachable.",
                hint=f"Start the server or fix ADMIN_API_SEARCH['ENGINES'][{self.name!r}]['OPTIONS']['URL'].",
                id="admin_api_mcp_search.E005",
            )
        ]

    # --- writes -----------------------------------------------------------------------------------
    def upsert(self, entries) -> None:
        """Add or replace the documents of ``entries``, stamped with the current time."""
        if not entries:
            return
        now = time.time()
        documents = [
            {  # ids allow only a-z A-Z 0-9 - _
                "id": hashlib.sha256(
                    json.dumps([e.content_type.pk, e.object_pk, e.field, e.language]).encode()
                ).hexdigest(),
                "kind": e.kind,
                "content_type": e.content_type.pk,
                "object_pk": e.object_pk,
                "field": e.field,
                "norm": e.norm,
                "object_key": object_key(e.content_type.pk, e.object_pk),
                "indexed_at": now,
            }
            for e in entries
        ]
        self._queued(self.index.add_documents(documents))  # prepare() created the index with primaryKey "id"

    def delete_rows(self, content_type, object_pk, fields) -> None:
        """Delete the documents of an object's ``fields``."""
        if fields:
            key = quote(object_key(content_type.pk, object_pk))
            self._queued(self.index.delete_documents(filter=f"object_key = {key} AND field IN {any_of(fields)}"))

    def replace_model_rows(self, rows) -> None:
        """Write ``rows``, then delete the model rows written before them."""
        started = time.time()
        self.upsert(rows)
        self._queued(self.index.delete_documents(filter=f"kind = {quote(MODEL)} AND indexed_at < {started!r}"))

    def prune(self, content_types, older_than) -> int:
        """Delete the object rows of ``content_types`` stamped before ``older_than``. Returns 0: the count
        exists only once the task has run."""
        types = any_of(ct.pk for ct in content_types)
        stamp = older_than.timestamp()
        self._queued(
            self.index.delete_documents(
                filter=f"kind = {quote(OBJECT)} AND content_type IN {types} AND indexed_at < {stamp!r}"
            )
        )
        return 0

    # --- search -----------------------------------------------------------------------------------
    def search(self, query) -> list[Hit]:
        """The matching rows of the best ``query.limit`` objects or models after ``query.offset``, in
        candidate order, each candidate's best row first."""
        if not query.text or not query.scopes:
            return []
        scopes = scope_filter(query)
        found = self.index.search(
            query.text,
            {
                "filter": scopes,
                "matchingStrategy": "all",
                "distinct": "object_key",
                "limit": query.limit,
                "offset": query.offset,
            },
        )
        keys = [hit["object_key"] for hit in found["hits"]]
        if not keys:
            return []
        rows = self.index.search(
            query.text,
            {
                "filter": f"{scopes} AND object_key IN {any_of(keys)}",
                "matchingStrategy": "all",
                "limit": ROWS_LIMIT,
                "showRankingScore": True,
            },
        )["hits"]
        order = {key: i for i, key in enumerate(keys)}
        rows.sort(key=lambda row: (order[row["object_key"]], -row["_rankingScore"]))
        return [
            Hit(
                ContentType.objects.get_for_id(row["content_type"]),
                row["object_pk"],
                row["field"],
                row["norm"],
                engine_score=row["_rankingScore"],
            )
            for row in rows
        ]
