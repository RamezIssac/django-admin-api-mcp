"""The interface of a read-only source: a search index the project already runs.

A source finds candidate pks for the models in its ``MODELS``. The core scopes them through the
admin's ``get_queryset(request)``, re-matches them on the live allowed fields and ranks them.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SourceQuery:
    """``text`` is the user's term, stripped and not folded. ``models`` are this source's models in
    the request's allowed set; ``limit`` and ``offset`` count results."""

    text: str
    models: tuple
    limit: int
    offset: int = 0


class SearchSource:
    """Base class of sources, configured under ``ADMIN_API_SEARCH["SOURCES"]``. It answers for the
    model labels in ``labels`` (the source's ``MODELS``)."""

    def __init__(self, name: str = "", options: dict | None = None, labels=()):
        self.name = name
        self.options = dict(options or {})
        self.labels = tuple(labels)

    def search(self, query: SourceQuery) -> list[tuple]:
        """``(model, pk)`` of matching objects of ``query.models``, best first."""
        raise NotImplementedError

    def check(self) -> list:
        """System check messages about this source's setup."""
        return []

    def check_server(self) -> list:
        """System check messages that need the source's server: run with ``check --database default`` and by
        ``search_index ensure``."""
        return []
