"""Which rows exist: object rows from the admins' search fields, model rows from ``Meta`` labels.

Indexed models are the admins exposed by every ``AdminMcpSite`` minus its ``resolve_excluded_models``.
Rows stay current through ``post_save`` and ``post_delete`` (on commit), ``post_migrate`` (model
rows) and the batched rebuild behind ``rebuild_search_index`` and ``search_index ensure``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
from contextvars import ContextVar
from functools import cached_property

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import DEFAULT_DB_ALIAS, models, transaction
from django.utils import timezone, translation

from ...mcp.resolve import _languages, is_excluded
from ...sensitive import Redactor
from .conf import get_engine, search_settings, source_for
from .engines.base import MODEL, OBJECT, Entry
from .fold import fold

logger = logging.getLogger("admin_api_mcp.search")

# bump when fold() or the row derivation changes: `search_index ensure` then rebuilds every model
INDEX_FORMAT = 1
INDEXED_FIELD_TYPES = (models.CharField, models.TextField, models.IntegerField, models.DecimalField)
LABEL_FIELDS = ("verbose_name", "verbose_name_plural", "model_name")
_suspended = ContextVar("admin_api_mcp_search_suspended", default=False)


def local_field_name(model, search_field: str) -> str | None:
    """The local field a search field reads (``^name`` and ``name__iexact`` -> ``name``), or ``None``
    for relation paths and fields whose values are not indexed (dates, booleans, relations)."""
    name = search_field.lstrip("^=@").split("__", 1)[0]
    try:
        field = model._meta.pk if name == "pk" else model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    if field.is_relation or not field.concrete or not isinstance(field, INDEXED_FIELD_TYPES):
        return None
    if "__" in search_field and field.get_lookup(search_field.split("__", 1)[1].split("__")[0]) is None:
        return None  # a transform or a path, not a lookup on this field
    return field.name


def local_fields(model, search_fields) -> tuple[str, ...]:
    return tuple(dict.fromkeys(f for f in (local_field_name(model, s) for s in search_fields or ()) if f))


def nearest_model(model, registered) -> type[models.Model] | None:
    """``model`` or its nearest ancestor in ``registered`` (the admin a row of ``model`` belongs to)."""
    return next((m for m in model.__mro__ if m in registered), None)


def owned_models(model, registered) -> list:
    """``model`` and the subclasses without an admin in ``registered`` whose rows belong to it."""
    others = (m for m in apps.get_models() if m is not model and issubclass(m, model))
    return [model, *(m for m in others if nearest_model(m, registered) is model)]


def shares_pk(model, ancestor) -> bool:
    """Is ``model``'s primary key the chain of parent links to ``ancestor``'s (one pk for a row of both)?"""
    model, ancestor = model._meta.concrete_model, ancestor._meta.concrete_model
    while model is not ancestor:
        link = model._meta.pk
        if not (link.is_relation and link.remote_field.parent_link):
            return False
        model = link.related_model
    return True


def descendants(model) -> list:
    """The subclasses of ``model`` whose rows share its pk: multi-table children, grandchildren, proxies."""
    return [m for m in apps.get_models() if m is not model and issubclass(m, model) and shares_pk(m, model)]


def model_names(model, model_admins, language) -> list[tuple[str, str]]:
    """``(field, text)`` of the model's verbose name, plural, model name and admins' ``search_aliases``."""
    with translation.override(language):
        names = [(f, str(getattr(model._meta, f))) for f in LABEL_FIELDS]
    aliases = [a for ma in model_admins for a in (getattr(ma, "search_aliases", None) or {}).get(language, ())]
    return names + [(f"alias.{i}", str(alias)) for i, alias in enumerate(aliases)]


def content_type_of(model) -> ContentType:
    return ContentType.objects.get_for_model(model, for_concrete_model=False)


def default_sites():
    """Every ``AdminMcpSite``, after the URLconf that creates them is imported."""
    from django.urls import get_resolver

    from ...mcp.sites import all_mcp_sites

    get_resolver().url_patterns  # noqa: B018
    return all_mcp_sites()


class Indexer:
    """Builds and writes the rows of the indexed models of ``sites`` (default: every MCP site)."""

    def __init__(self, sites=None):
        self._sites = sites

    @property
    def engine(self):
        return get_engine()

    @cached_property
    def admins(self) -> dict:
        """``{model: [api admin, ...]}``, one admin per site that indexes the model."""
        out: dict = {}
        for site in default_sites() if self._sites is None else self._sites:
            for model, model_admin in site.api_site.exposed_admins():
                if site.is_exposed(model_admin) and not is_excluded(site, model):
                    out.setdefault(model, []).append(model_admin)
        return out

    def index_fields(self, model) -> tuple[str, ...]:
        """The fields the rows of ``model`` hold: its admins' fields, then those of each multi-table
        ancestor with an admin, for the searches through that ancestor. Empty for a model without an
        admin of its own or owned by a source."""
        if model not in self.admins or source_for(model):
            return ()
        chain = [model] if model._meta.proxy else [model, *model._meta.get_parent_list()]
        fields = (f for m in chain if m in self.admins for f in self.admin_fields(m))
        return tuple(dict.fromkeys(fields))

    def admin_fields(self, model) -> tuple[str, ...]:
        """Union over the model's admins of ``get_search_index_fields()``, else the local fields of
        ``search_fields`` and ``api_search_fields``, minus the fields any of those admins redacts."""
        names: list = []
        model_admins = self.admins[model]
        for model_admin in model_admins:
            hook = getattr(model_admin, "get_search_index_fields", None)
            if hook is not None:
                names.extend(hook())
            else:
                names.extend(getattr(model_admin, "search_fields", None) or ())
                names.extend(getattr(model_admin, "api_search_fields", None) or ())
        redactors = [Redactor(model_admin, None) for model_admin in model_admins]
        return tuple(f for f in local_fields(model, names) if not any(redact(f) for redact in redactors))

    def admin_model(self, model):
        return nearest_model(model, self.admins)

    def indexed_children(self, model) -> list:
        """The multi-table descendants of ``model`` with an indexed admin, deepest first: each holds
        the rows of the objects in its table."""
        found = (m for m in descendants(model) if m in self.admins and not m._meta.proxy)
        return sorted(found, key=lambda m: len(m.__mro__), reverse=True)

    # --- object rows --------------------------------------------------------------------------
    def stored_as(self, obj):
        """``obj`` read as the deepest indexed child whose table holds its row, else ``obj`` itself."""
        for child in self.indexed_children(type(obj)):
            found = child._base_manager.filter(pk=obj.pk).first()
            if found is not None:
                return found
        return obj

    def row_target(self, obj):
        """``(content type, admin model)`` of ``obj``'s rows: the django-polymorphic leaf when the
        model has one, else the model of the admin the object belongs to."""
        ctype_id = getattr(obj, "polymorphic_ctype_id", None)
        leaf = ContentType.objects.get_for_id(ctype_id).model_class() if ctype_id else type(obj)
        admin_model = self.admin_model(leaf) if leaf else None
        if admin_model is None:
            return None, None
        return content_type_of(leaf if ctype_id else admin_model), admin_model

    def object_entries(self, obj, content_type, admin_model) -> tuple[list[Entry], list[str]]:
        """The rows of ``obj`` and the index fields it leaves empty."""
        entries, empty = [], []
        object_pk = str(obj.pk)
        for name in self.index_fields(admin_model):
            value = getattr(obj, obj._meta.get_field(name).attname, None)
            norm = fold(value) if value is not None else ""
            if not norm:
                empty.append(name)
                continue
            entries.append(Entry(OBJECT, content_type, object_pk, name, "", str(value), norm))
        return entries, empty

    def index_object(self, obj) -> None:
        """Write ``obj``'s rows under its row target and delete the rows of the fields it leaves empty."""
        obj = self.stored_as(obj)
        content_type, admin_model = self.row_target(obj)
        if content_type is None:
            return
        entries, empty = self.object_entries(obj, content_type, admin_model)
        with transaction.atomic():
            if entries:
                self.engine.upsert(entries)
            if empty:
                self.engine.delete_rows(content_type, str(obj.pk), fields=empty)

    def delete_targets(self, obj) -> dict:
        """``{content type: index fields}`` that can hold ``obj``'s rows: its row target and every
        indexed model on the same concrete model (proxies with their own admin)."""
        content_type, admin_model = self.row_target(obj)
        targets = {content_type: self.index_fields(admin_model)} if content_type else {}
        concrete = obj._meta.concrete_model
        for model in self.admins:
            if model._meta.concrete_model is concrete:
                targets[content_type_of(model)] = self.index_fields(model)
        return {ct: fields for ct, fields in targets.items() if fields}

    def unindex_object(self, targets: dict, object_pk: str) -> None:
        """Delete the rows of a deleted object from each of its ``delete_targets``."""
        with transaction.atomic():
            for content_type, fields in targets.items():
                self.engine.delete_rows(content_type, object_pk, fields=fields)

    # --- model rows ---------------------------------------------------------------------------
    def model_entries(self) -> list[Entry]:
        """Each indexed model's verbose name, plural and model name under every language, plus the
        admin's ``search_aliases``; one row per (model, folded text)."""
        rows, languages = [], _languages()
        for model, model_admins in self.admins.items():
            content_type, seen = content_type_of(model), set()
            for language in languages:
                for field, text in model_names(model, model_admins, language):
                    norm = fold(text)
                    if norm and norm not in seen:
                        seen.add(norm)
                        rows.append(Entry(MODEL, content_type, None, field, language, text, norm))
        return rows

    def refresh_model_rows(self) -> int:
        """Replace the stored model rows and flush the engine. Returns the number of rows."""
        rows = self.model_entries()
        self.engine.replace_model_rows(rows)
        self.engine.flush()
        return len(rows)

    # --- rebuild --------------------------------------------------------------------------------
    def rebuild_model(self, model, *, batch_size: int = 1000, stdout=None) -> int:
        """Rewrite every row of ``model``, one transaction per batch, then prune rows this run did
        not write, and flush the engine. Returns the number of objects processed."""
        started = timezone.now()
        owned_types = [content_type_of(m) for m in owned_models(model, self.admins)]
        if not self.index_fields(model):
            self.engine.prune(owned_types, older_than=started)
            self.engine.flush()
            return 0
        queryset = model._base_manager.order_by("pk")
        for child in self.indexed_children(model):  # the child's own rebuild writes those rows
            queryset = queryset.exclude(pk__in=child._base_manager.values("pk"))
        total, done, label = queryset.count(), 0, model._meta.label_lower
        batch: list = []

        def write_batch() -> None:
            entries = []
            for obj in batch:
                content_type, admin_model = self.row_target(obj)
                if admin_model is model:  # a polymorphic leaf with its own admin is rebuilt there
                    entries.extend(self.object_entries(obj, content_type, admin_model)[0])
            with transaction.atomic():
                self.engine.upsert(entries)
            batch.clear()
            if stdout:
                stdout.write(f"processed {done}/{total} {label}")
                stdout.flush()

        for obj in queryset.iterator(chunk_size=batch_size):
            batch.append(obj)
            done += 1
            if len(batch) >= batch_size:
                write_batch()
        if batch:
            write_batch()
        self.engine.prune(owned_types, older_than=started)
        self.engine.flush()
        return done

    def fingerprint(self, model) -> str:
        """What the rows of ``model`` derive from: its index fields, the languages, the engine, the
        engine's ``identity()``, the owning source and the indexed children, each when not empty."""
        conf = search_settings()
        engine = conf["DEFAULT_ENGINE"]
        payload: list = [
            INDEX_FORMAT,
            model._meta.label_lower,
            self.index_fields(model),
            _languages(),
            engine,
            conf["ENGINES"].get(engine, {}).get("BACKEND"),
        ]
        if identity := self.engine.identity():
            payload.append(identity)
        source = source_for(model)
        if source:  # appended only when set: an unowned model keeps its fingerprint
            payload.append(f"{source.name}:{conf['SOURCES'][source.name]['BACKEND']}")
        if children := self.indexed_children(model):
            payload.append([child._meta.label_lower for child in children])
        return hashlib.sha256(json.dumps(payload, default=str).encode()).hexdigest()

    def rebuild(self, labels=None, *, batch_size: int = 1000, force: bool = True, stdout=None) -> list[str]:
        """Rebuild the indexed models (``labels`` narrows them; without ``force``, only those whose
        fingerprint changed), record fingerprints and drop models no longer indexed. Returns the
        labels rebuilt."""
        from .models import SearchIndexState

        indexed = {m._meta.label_lower: m for m in self.admins}
        state = dict(SearchIndexState.objects.values_list("label", "fingerprint"))
        rebuilt = []
        for label, model in indexed.items():
            if labels is not None and label not in labels:
                continue
            fingerprint = self.fingerprint(model)
            if not force and state.get(label) == fingerprint:
                continue
            self.rebuild_model(model, batch_size=batch_size, stdout=stdout)
            SearchIndexState.objects.update_or_create(label=label, defaults={"fingerprint": fingerprint})
            rebuilt.append(label)
        if labels is None:
            self.drop_stale(set(state) - set(indexed), stdout=stdout)
        return rebuilt

    def drop_stale(self, labels, stdout=None) -> None:
        """Delete the rows and state of models that are no longer indexed."""
        from .models import SearchIndexState

        for label in sorted(labels):
            try:
                model = apps.get_model(label)
            except LookupError:
                model = None
            if model is not None:
                self.engine.prune([content_type_of(model)], older_than=timezone.now())
            SearchIndexState.objects.filter(label=label).delete()
            if stdout:
                stdout.write(f"dropped {label}")


_indexer: Indexer | None = None


def get_indexer() -> Indexer:
    global _indexer
    if _indexer is None:
        _indexer = Indexer()
    return _indexer


def set_indexer(indexer: Indexer | None) -> None:
    """Replace the indexer the signals use (``None``: rebuild it from every MCP site on next use)."""
    global _indexer
    _indexer = indexer


def _index_saved(indexer: Indexer, obj) -> None:
    try:
        indexer.index_object(obj)
    except Exception:
        logger.exception("search index: could not index %s %r", obj._meta.label_lower, obj.pk)


def _unindex_deleted(indexer: Indexer, targets: dict, label: str, object_pk: str) -> None:
    """Delete a deleted object's rows, logging a failure."""
    try:
        indexer.unindex_object(targets, object_pk)
    except Exception:
        logger.exception("search index: could not unindex %s %r", label, object_pk)


@contextlib.contextmanager
def indexing_suspended():
    """Saves and deletes inside the block (this thread or task only) skip the index, for bulk loads.
    Run ``rebuild_search_index`` after the load."""
    token = _suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(token)


def on_post_save(sender, instance, raw=False, using=DEFAULT_DB_ALIAS, **kwargs):
    if raw or _suspended.get():
        return
    try:
        indexer = get_indexer()
        admin_model = indexer.admin_model(sender)
        if admin_model is None or source_for(admin_model):
            return
    except Exception:
        logger.exception("search index: could not load the indexed models")
        return
    transaction.on_commit(lambda: _index_saved(indexer, instance), using=using)


def on_post_delete(sender, instance, using=DEFAULT_DB_ALIAS, **kwargs):
    """Delete the rows of an indexed object on commit."""
    if _suspended.get():
        return
    try:
        indexer = get_indexer()
        targets = indexer.delete_targets(instance)
    except Exception:
        logger.exception("search index: could not load the indexed models")
        return
    if targets:  # read now: the pk is None once the delete finishes
        label, object_pk = instance._meta.label_lower, str(instance.pk)
        transaction.on_commit(lambda: _unindex_deleted(indexer, targets, label, object_pk), using=using)


def on_post_migrate(using=DEFAULT_DB_ALIAS, **kwargs):
    if using != DEFAULT_DB_ALIAS:
        return
    try:
        get_indexer().refresh_model_rows()
    except Exception:
        logger.exception("search index: could not refresh the model rows")
