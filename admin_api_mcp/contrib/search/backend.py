"""The ``resolve_entities`` backend over the configured search engine and sources: scopes from the
tool's allowed targets, candidates from the engine or a source, scores from the tool's own match rules
(see docs/DESIGN.md)."""

from __future__ import annotations

from difflib import SequenceMatcher

from ...mcp.resolve import CODE_FIELDS, CONFIDENCE, DEFAULT_LIMIT, Hit, _languages, match_text, value_paths
from .conf import get_engine, source_for
from .engines.base import MODEL, OBJECT, Scope, SearchQuery
from .engines.base import Hit as EngineHit
from .fold import fold
from .indexer import content_type_of, descendants, local_fields, model_names, nearest_model
from .sources.base import SourceQuery

FUZZY_WEIGHT = 0.6  # a fuzzy hit's confidence is the engine's own score (0 to 1) times this
SIMILARITY_WORDS = 64  # similarity() reads at most this many words of a value


def similarity(term: str, norm: str) -> float:
    """The best ``difflib`` ratio of ``term`` against each run of as many words in the first
    :data:`SIMILARITY_WORDS` words of ``norm``."""
    words, size = norm.split()[:SIMILARITY_WORDS], max(len(term.split()), 1)
    runs = (" ".join(words[i : i + size]) for i in range(max(len(words) - size + 1, 1)))
    return max(SequenceMatcher(None, term, run).ratio() for run in runs)


def code_fields(target) -> frozenset:
    """Field names whose exact match is ``exact_code``: :data:`CODE_FIELDS` and the admin's
    ``search_index_code_fields``."""
    return CODE_FIELDS | frozenset(getattr(target.admin, "search_index_code_fields", None) or ())


class SearchEntityBackend:
    """Finds ``resolve_entities`` candidates in the search index (``admin_api_mcp.contrib.search``)."""

    post_filter_factor = 5
    post_filter_pages = 3
    source_similarity = 0.7  # a source row that match_text misses survives at this similarity

    def __init__(self, site):
        self.site = site
        self.engine = get_engine()

    def _score(self, term: str, hit, code: bool) -> tuple[str, float]:
        match = match_text(term, hit.norm, code=code)
        if match:
            return match, CONFIDENCE[match]
        return "fuzzy", round(FUZZY_WEIGHT * hit.engine_score, 2)

    # --- objects --------------------------------------------------------------------------------
    def _scopes(self, targets) -> dict:
        """``{content type id: (target, scope)}`` for the targets with indexed search fields. A target
        reads the rows of its model and of each descendant sharing its pk whose nearest searched model it is."""
        registered = {m for m, a in self.site.api_site.exposed_admins() if self.site.is_exposed(a)}
        fields_of = {t.label: local_fields(t.model, t.search_fields) for t in targets}
        searched = {t.model for t in targets if fields_of[t.label]}
        by_ct = {}
        for target in targets:
            fields = fields_of[target.label]
            if not fields:
                continue
            # a proxy with its own admin keeps a copy of the rows under its own content type
            read = [target.model, *(m for m in descendants(target.model) if not (m._meta.proxy and m in registered))]
            owned = [m for m in read if nearest_model(m, searched) is target.model]
            scope = Scope([content_type_of(m) for m in owned], fields, code_fields(target), target.queryset)
            for ct in scope.content_types:
                by_ct[ct.pk] = (target, scope)
        return by_ct

    def search_objects(self, request, term: str, targets, limit: int = DEFAULT_LIMIT):
        """The best ``limit + 1`` candidates, best first, and whether a source had more pages than
        were read. Engine candidates come before source candidates of equal confidence."""
        wanted = fold(term)
        if not wanted:
            return [], False
        count = max(limit + 1, 2)  # two candidates decide between unique and ambiguous
        by_ct = self._scopes([t for t in targets if source_for(t.model) is None])
        scopes = list({id(s): s for _t, s in by_ct.values()}.values())
        if not scopes:
            engine_hits = []
        elif self.engine.scope_pushdown:
            engine_hits = self.engine.search(SearchQuery(wanted, OBJECT, scopes, limit=count))
        else:
            engine_hits = self._post_filtered(wanted, scopes, by_ct, count)
        rows, capped = self._source_rows(term, wanted, [t for t in targets if source_for(t.model)], count, by_ct)
        best: dict = {}
        for engine_hit in [*engine_hits, *rows]:
            target, scope = by_ct.get(engine_hit.content_type.pk, (None, None))
            if target is None:
                continue
            match, confidence = self._score(wanted, engine_hit, engine_hit.field in scope.code_fields)
            pk = target.model._meta.pk.to_python(engine_hit.object_pk)
            key = (target.label, pk)
            if key not in best or confidence > best[key].confidence:
                best[key] = Hit(target, pk, match=match, confidence=confidence, matched_field=engine_hit.field)
        hits = sorted(best.values(), key=lambda h: -h.confidence)
        return hits[:count], capped

    def _post_filtered(self, wanted, scopes, by_ct, count) -> list:
        """Engine hits whose objects the admin querysets hold, paging until ``count`` candidates."""
        page_size, kept, kept_keys = count * self.post_filter_factor, [], set()
        for page in range(self.post_filter_pages):
            hits = self.engine.search(SearchQuery(wanted, OBJECT, scopes, limit=page_size, offset=page * page_size))
            located = [(hit, by_ct[hit.content_type.pk][0]) for hit in hits if hit.content_type.pk in by_ct]
            pks_by_target: dict = {}
            for hit, target in located:
                pks_by_target.setdefault(id(target), (target, set()))[1].add(hit.object_pk)
            visible = set()
            for target, pks in pks_by_target.values():
                found = target.queryset.filter(pk__in=[target.model._meta.pk.to_python(pk) for pk in pks])
                visible.update((target.label, str(pk)) for pk in found.values_list("pk", flat=True))
            for hit, target in located:
                if (target.label, hit.object_pk) in visible:
                    kept.append(hit)
                    kept_keys.add((target.label, hit.object_pk))
            if len(kept_keys) >= count or len({(h.content_type.pk, h.object_pk) for h in hits}) < page_size:
                break
        return kept

    # --- sources --------------------------------------------------------------------------------
    def _source_rows(self, term: str, wanted: str, targets, count: int, by_ct: dict) -> tuple[list, bool]:
        """Engine ``Hit`` rows for the sources' candidates of ``targets``, read from the live values of
        the request's allowed search fields; adds the targets' scopes to ``by_ct``."""
        by_source: dict = {}
        for target in targets:
            paths = value_paths(target)
            if not paths:
                continue
            codes, content_type = code_fields(target), content_type_of(target.model)
            code_paths = frozenset(p for p in paths if p.split("__")[-1] in codes)
            scope = Scope([], code_fields=code_paths)  # pragma: no mutate, only code_fields is read
            by_ct[content_type.pk] = (target, scope)
            by_source.setdefault(source_for(target.model), {})[target.model] = (target, content_type, paths)
        rows, capped = [], False
        for source, of_model in by_source.items():
            found, more = self._source_pages(source, term, wanted, of_model, count)
            rows.extend(found)
            capped = capped or more
        return rows, capped

    def _source_pages(self, source, term: str, wanted: str, of_model: dict, count: int) -> tuple[list, bool]:
        """One source's rows, a page of ``count x post_filter_factor`` results at a time, until
        ``count`` candidates or ``post_filter_pages``. A row matches or reaches ``source_similarity``."""
        rows, seen, size = [], set(), count * self.post_filter_factor
        for page in range(self.post_filter_pages):
            found = source.search(SourceQuery(term.strip(), tuple(of_model), limit=size, offset=page * size))
            pks_of: dict = {}
            for model, pk in found:
                if model in of_model:  # a model outside the query is dropped
                    pks_of.setdefault(model, []).append(model._meta.pk.to_python(pk))
            for model, pks in pks_of.items():
                found_rows = self._live_rows(wanted, *of_model[model], pks)
                rows.extend(found_rows)
                seen.update((hit.content_type.pk, hit.object_pk) for hit in found_rows)
            if len(seen) >= count or len(found) < size:
                return rows, False
        return rows, True

    def _live_rows(self, wanted: str, target, content_type, paths: tuple, pks: list) -> list:
        """A row per (pk, path) of ``pks`` in the target's queryset, in pk order, whose live value
        matches ``wanted`` or reaches ``source_similarity``."""
        rows = []
        for pk, *values in target.queryset.filter(pk__in=pks).order_by("pk").values_list("pk", *paths):
            for path, norm in zip(paths, map(fold, values)):
                if match_text(wanted, norm):
                    score = 0.0  # pragma: no mutate, engine_score is read for fuzzy rows only
                elif (score := similarity(wanted, norm)) < self.source_similarity:
                    continue
                rows.append(EngineHit(content_type, str(pk), path, norm, engine_score=score))
        return rows

    # --- models ---------------------------------------------------------------------------------
    def search_models(self, request, term: str, targets, limit: int = DEFAULT_LIMIT) -> list[Hit]:
        wanted = fold(term)
        content_types = [content_type_of(t.model) for t in targets]
        by_ct = {ct.pk: t for ct, t in zip(content_types, targets)}
        if not wanted or not by_ct:
            return []
        scope = Scope(content_types)
        engine_hits = self.engine.search(SearchQuery(wanted, MODEL, [scope], limit=max(limit + 1, 2)))
        best: dict = {}
        for engine_hit in engine_hits:
            target = by_ct.get(engine_hit.content_type.pk)
            if target is None:
                continue
            match, confidence = self._score(wanted, engine_hit, False)
            if target.label not in best or confidence > best[target.label].confidence:
                label, language = model_label_text(target, engine_hit.norm)
                best[target.label] = Hit(target, match=match, confidence=confidence, label=label, language=language)
        return sorted(best.values(), key=lambda h: -h.confidence)


def model_label_text(target, norm: str) -> tuple[str, str | None]:
    """The label string and language whose folded form is ``norm``, read live."""
    for language in _languages():
        for _field, name in model_names(target.model, [target.admin], language):
            if fold(name) == norm:
                return name, language
    return norm, None
