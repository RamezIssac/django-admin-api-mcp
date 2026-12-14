"""Serialize one object, and its inlines, the way the admin change form shows it."""

from __future__ import annotations

from django.contrib.admin.utils import flatten_fieldsets, lookup_field

from .changelist import _model_field, _name_key
from .decorators import is_api_display
from .encoders import encode_field_value, encode_value
from .resolver import resolve
from .sensitive import Redactor
from .sites import request_api_site


def field_value(obj, field):
    if field.many_to_many:
        return [encode_value(o) for o in getattr(obj, field.name).all()]
    if field.is_relation and (field.many_to_one or field.one_to_one) and field.concrete:
        return encode_value(getattr(obj, field.name))
    return encode_field_value(field, field.value_from_object(obj))


def detail_fields(model_admin, request, obj) -> tuple[list, bool]:
    """Return (field names, explicit). Explicit = from ``api_detail_fields`` / ``get_api_detail_fields``."""
    explicit = resolve(model_admin, "detail_fields", request, obj)
    if explicit is not None:
        return list(explicit), True
    return flatten_fieldsets(model_admin.get_fieldsets(request, obj)), False


def serialize_values(model_admin, obj, names, explicit) -> dict:
    model = type(obj)
    out = {}
    for name in names:
        field = _model_field(model, name)
        if field is not None:
            out[name] = field_value(obj, field)
            continue
        func = name if callable(name) else getattr(model_admin, name, None) or getattr(model, name, None)
        if explicit or is_api_display(func):
            _f, _attr, value = lookup_field(name, obj, model_admin)
            out[_name_key(name)] = encode_value(value)
    return out


def inline_prefixes(model_admin, request, obj, change):
    """``[(prefix, FormSet, inline)]`` with the same prefix rules as ``ModelAdmin._create_formsets``."""
    out = []
    prefixes = {}
    args = [request, obj] if change else [request]
    for FormSet, inline in model_admin.get_formsets_with_inlines(*args):
        prefix = FormSet.get_default_prefix()
        prefixes[prefix] = prefixes.get(prefix, 0) + 1
        if prefixes[prefix] != 1 or not prefix:
            prefix = f"{prefix}-{prefixes[prefix]}"
        out.append((prefix, FormSet, inline))
    return out


def inline_queryset(FormSet, inline, request, obj):
    qs = inline.get_queryset(request)
    fk = getattr(FormSet, "fk", None)
    if fk is not None:
        return qs.filter(**{fk.name: obj})
    ct_field = getattr(FormSet, "ct_field", None)  # generic inlines
    if ct_field is not None:
        from django.contrib.contenttypes.models import ContentType

        ct = ContentType.objects.get_for_model(obj, for_concrete_model=FormSet.for_concrete_model)
        return qs.filter(**{ct_field.name: ct, FormSet.ct_fk_field.name: obj.pk})
    return qs.none()


def inline_field_names(FormSet, inline, request, obj) -> list:
    fk = getattr(FormSet, "fk", None)
    return [n for n in flatten_fieldsets(inline.get_fieldsets(request, obj)) if fk is None or n != fk.name]


def serialize_inlines(model_admin, request, obj) -> tuple[dict, dict]:
    """``({prefix: rows}, {prefix: rows left out})``: each inline lists at most the API's ``max_page_size`` rows."""
    out, more = {}, {}
    max_rows = request_api_site(request).max_page_size
    for prefix, FormSet, inline in inline_prefixes(model_admin, request, obj, change=True):
        names = inline_field_names(FormSet, inline, request, obj)
        qs = inline_queryset(FormSet, inline, request, obj)
        related = [n for n in names if (f := _model_field(qs.model, n)) is not None and f.many_to_one]
        many = [n for n in names if (f := _model_field(qs.model, n)) is not None and f.many_to_many]
        if related:
            qs = qs.select_related(*related)
        if many:
            qs = qs.prefetch_related(*many)
        if not qs.query.order_by and not qs.ordered:
            qs = qs.order_by("pk")
        redactor = Redactor(inline, request)
        rows = list(qs[: max_rows + 1])  # pragma: no mutate, a larger slice is cut to max_rows too
        if len(rows) > max_rows:
            rows, more[prefix] = rows[:max_rows], qs.count() - max_rows
        out[prefix] = [
            {"pk": encode_value(row.pk), **redactor.redact(serialize_values(inline, row, names, explicit=False))}
            for row in rows
        ]
    return out, more


def serialize_totals(model_admin, request, obj) -> dict:
    """The header totals named by ``api_totals`` (field names, admin methods or model attributes)."""
    getter = getattr(model_admin, "get_api_totals", None)
    names = getter(request, obj) if getter else getattr(model_admin, "api_totals", None)
    if not names:
        return {}
    return Redactor(model_admin, request).redact(serialize_values(model_admin, obj, names, explicit=True))


def serialize_object(model_admin, request, obj) -> dict:
    names, explicit = detail_fields(model_admin, request, obj)
    payload = {"pk": encode_value(obj.pk), "str": str(obj)}
    payload.update(Redactor(model_admin, request).redact(serialize_values(model_admin, obj, names, explicit)))
    inlines, more = serialize_inlines(model_admin, request, obj)
    if inlines:
        payload["inlines"] = inlines
    if more:
        payload["inlines_more"] = more
    return payload
