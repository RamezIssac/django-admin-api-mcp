"""The API changelist: Django's ``ChangeList`` driven by the resolved ``api_`` twins."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from itertools import islice
from typing import Any

from django.contrib.admin.exceptions import DisallowedModelAdminLookup
from django.contrib.admin.utils import label_for_field, lookup_field
from django.contrib.admin.views.main import ORDER_VAR, ChangeList
from django.core.exceptions import FieldDoesNotExist
from django.db.models.constants import LOOKUP_SEP
from django.http import QueryDict

from .decorators import is_api_display
from .encoders import encode_field_value, encode_value, field_type
from .errors import ApiError
from .resolver import api_value, resolve
from .sensitive import Redactor

# Query parameters owned by the API. Removed from request.GET before ChangeList sees it,
# because ChangeList treats every unknown key as a field lookup. Admin's own params
# (o, q, p, all, _facets, _to_field, ...) are left alone.
SHAPE_PARAM = "_shape"
PER_PAGE_PARAM = "_per_page"
API_PARAMS = frozenset({SHAPE_PARAM, PER_PAGE_PARAM})
SHAPES = ("objects", "columnar")
PK_ORDER = "pk"  # the ?o= entry that sorts on the primary key ("-pk": descending), next to the order_index values
# The operators a free-form filter lookup '<field>__<operator>' is described with.
LOOKUP_OPERATORS = ("exact", "in", "gt", "gte", "lt", "lte", "isnull", "icontains", "istartswith")


class BadLookup(ApiError):
    status = 400
    code = "bad_lookup"


@dataclass(frozen=True)
class Column:
    name: Any  # list_display entry (str or callable)
    key: str  # key in the JSON row
    kind: str  # "str" | "field" | "callable"
    field: Any = None

    def label(self, model_admin) -> str:
        if self.kind == "str":
            return str(model_admin.model._meta.verbose_name)
        return str(label_for_field(self.name, model_admin.model, model_admin))

    def value(self, obj, model_admin):
        if self.kind == "str":
            return str(obj)
        field, _attr, value = lookup_field(self.name, obj, model_admin)
        return encode_field_value(field, value)


def _list_display_is_explicit(model_admin) -> bool:
    """True when list_display comes from an api_ twin (``get_api_list_display`` / ``api_list_display``)."""
    return (
        getattr(model_admin, "get_api_list_display", None) is not None
        or getattr(model_admin, "api_list_display", None) is not None
    )


def _model_field(model, name):
    if not isinstance(name, str):
        return None
    try:
        return model._meta.get_field(name)
    except FieldDoesNotExist:
        return None


def _name_key(name):
    return name if isinstance(name, str) else getattr(name, "__name__", repr(name))


def get_columns(model_admin, request) -> list[Column]:
    """Resolve list_display for the API.

    Model fields and ``__str__`` are always included. Anything else (admin methods, model
    methods/properties, plain callables) is a *callable* and is only included when the list
    comes from an api_ twin, or when it is decorated with ``@admin_api_mcp.display``.
    """
    explicit = _list_display_is_explicit(model_admin)
    model = model_admin.model
    columns = []
    for name in api_value(model_admin, "list_display", request):
        if name == "action_checkbox":
            continue
        if name == "__str__":
            columns.append(Column(name, "str", "str"))
            continue
        field = _model_field(model, name)
        if field is not None:
            columns.append(Column(name, name, "field", field))
            continue
        if isinstance(name, str) and "__" in name and not hasattr(model_admin, name) and not hasattr(model, name):
            # related lookup ("client__name"), supported by Django >= 5.1
            columns.append(Column(name, name, "field"))
            continue
        func = name if callable(name) else getattr(model_admin, name, None) or getattr(model, name, None)
        if explicit or is_api_display(func):
            columns.append(Column(name, _name_key(name), "callable"))
    return columns


def lookup_fields(model_admin, request) -> set[str]:
    """Names of the fields a free-form filter lookup may start from: ``api_lookup_fields`` /
    ``get_api_lookup_fields(request)``, else the fields the API shows (columns, filters, detail)."""
    from .detail import detail_fields

    model = model_admin.model
    getter = getattr(model_admin, "get_api_lookup_fields", None)
    explicit = getter(request) if getter else getattr(model_admin, "api_lookup_fields", None)
    if explicit is not None:
        names = list(explicit)
    else:
        names = [model._meta.pk.name, model_admin.date_hierarchy]
        names += [c.name for c in get_columns(model_admin, request) if c.kind == "field"]
        for item in model_admin.get_list_filter(request):
            names.append(item[0] if isinstance(item, (list, tuple)) else item)
        names += detail_fields(model_admin, request, None)[0]  # the add form's fields
        with contextlib.suppress(Exception):  # the change form's fields, for a blank object
            names += detail_fields(model_admin, request, model())[0]
    roots = (_model_field(model, n.split(LOOKUP_SEP)[0]) for n in names if isinstance(n, str))
    return {field.name for field in roots if field is not None}


def describe_lookups(model_admin, request) -> dict[str, str]:
    """``{field: type}`` of the fields a free-form filter lookup may start from, without the redacted ones
    and the to-many relations."""
    redactor = Redactor(model_admin, request)
    fields = (model_admin.model._meta.get_field(name) for name in sorted(lookup_fields(model_admin, request)))
    return {
        field.name: field_type(field)
        for field in fields
        # Django's lookup_allowed takes a to-many relation from list_filter only (6.0.11, 6.1.4 and later)
        if field.concrete and not field.many_to_many and not redactor(field.name)
    }


class ApiChangeList(ChangeList):
    """ChangeList that can skip fetching results (used by the schema endpoint), refuses free-form
    filter lookups on fields the API does not show or redacts, and refuses a sort on a redacted column."""

    def __init__(self, request, *args, schema_only=False, **kwargs):
        self._schema_only = schema_only
        self._request = request
        super().__init__(request, *args, **kwargs)

    def get_filters(self, request):
        filters = super().get_filters(request)  # runs the admin's own lookup_allowed
        allowed = None
        redactor = Redactor(self.model_admin, request)
        for key in filters[2]:  # the lookups no list filter consumed
            if redactor.on_path(key):  # a redacted value is not a filter either
                raise DisallowedModelAdminLookup(f"Filtering by {key} not allowed")
            field = _model_field(self.model, key.split(LOOKUP_SEP)[0])
            if field is None:
                continue
            if allowed is None:
                allowed = lookup_fields(self.model_admin, request)
            if field.name not in allowed:
                raise DisallowedModelAdminLookup(f"Filtering by {key} not allowed")
        return filters

    def get_ordering(self, request, queryset):
        """Django's ordering; a ``pk`` or ``-pk`` entry of ``?o=`` sorts on the primary key and ends the order."""
        entries = self.params.get(ORDER_VAR, "").split(".")  # pragma: no mutate, a default without a pk entry
        pk_entry = next((entry for entry in entries if entry.removeprefix("-") == PK_ORDER), None)
        if pk_entry is not None:
            # Django skips the entry it cannot read and appends the queryset's own order
            self.params[ORDER_VAR] = ".".join(entries[: entries.index(pk_entry) + 1])
            queryset = queryset.order_by(pk_entry)
        return super().get_ordering(request, queryset)

    def get_ordering_field(self, field_name):
        """The field ``?o=`` sorts ``field_name`` on; a redacted column or order field is refused."""
        order_field = super().get_ordering_field(field_name)
        key = _name_key(field_name)
        if sorts_on_redacted(Redactor(self.model_admin, self._request), key, order_field):
            raise DisallowedModelAdminLookup(f"Ordering by {key} not allowed")
        return order_field

    def get_results(self, request):
        if self._schema_only:
            self.result_count = self.full_result_count = None
            self.result_list = []
            self.can_show_all = self.multi_page = False
            self.paginator = None
            self.show_full_result_count = False
            self.show_admin_actions = False
            return
        super().get_results(request)


def split_api_params(request) -> dict:
    """Move API-owned params out of request.GET. Returns them; keeps the original as ``request.api_query``."""
    original = request.GET
    api = {k: original.get(k) for k in API_PARAMS if k in original}
    cleaned = original.copy()
    for k in API_PARAMS:
        cleaned.pop(k, None)
    cleaned._mutable = False
    request.api_query = original
    request.GET = cleaned
    return api


def build_changelist(model_admin, request, columns, *, per_page=None, schema_only=False) -> ApiChangeList:
    from django.contrib.admin.options import IncorrectLookupParameters
    from django.core.exceptions import SuspiciousOperation

    if per_page is None:
        per_page = resolve(model_admin, "list_per_page", request)
    try:
        return ApiChangeList(
            request,
            model_admin.model,
            [c.name for c in columns],
            (),
            model_admin.get_list_filter(request),
            model_admin.date_hierarchy,
            model_admin.get_search_fields(request),
            model_admin.get_list_select_related(request),
            per_page,
            model_admin.list_max_show_all,
            (),
            model_admin,
            model_admin.get_sortable_by(request),
            model_admin.search_help_text,
            schema_only=schema_only,
        )
    except DisallowedModelAdminLookup as exc:
        raise BadLookup(str(exc)) from exc
    except (IncorrectLookupParameters, SuspiciousOperation) as exc:  # ORM text names the model's fields
        raise BadLookup("Invalid filter, ordering or page parameter.") from exc


def describe_filters(cl: ApiChangeList, max_choices: int | None = None) -> list[dict]:
    """The changelist's filters with their choices. Past ``max_choices`` a filter gets ``choices: None``
    and the ``related_model`` its values are records of (``None`` for plain values)."""
    out = []
    for spec in cl.filter_specs:
        expected = list(spec.expected_parameters())
        entry = {"title": str(spec.title), "parameters": expected}
        choices = []
        for choice in islice(spec.choices(cl), None if max_choices is None else max_choices + 1):
            qs = QueryDict(choice.get("query_string", "").lstrip("?"))
            choices.append(
                {
                    "display": str(choice.get("display")),
                    "selected": bool(choice.get("selected")),
                    "params": {k: qs.get(k) for k in expected if k in qs},
                }
            )
        if max_choices is not None and len(choices) > max_choices:
            related = getattr(getattr(spec, "field", None), "related_model", None)
            entry.update(choices=None, related_model=related._meta.label_lower if related else None)
        else:
            entry["choices"] = choices
        out.append(entry)
    return out


def sorts_on_redacted(redactor, key, order_field) -> bool:
    """True when sorting column ``key`` on ``order_field`` would order rows by a redacted value."""
    return redactor(key) or (isinstance(order_field, str) and redactor.on_path(order_field.lstrip("-")))


def describe_columns(columns, model_admin, request) -> list[dict]:
    sortable = set(model_admin.get_sortable_by(request) or ())
    redactor = Redactor(model_admin, request)
    out = []
    for index, col in enumerate(columns):
        entry = {"name": col.key, "label": col.label(model_admin), "kind": col.kind, "type": None}
        if col.field is not None:
            entry["type"] = field_type(col.field)
            if getattr(col.field, "choices", None):
                entry["choices"] = [{"value": encode_value(v), "display": str(d)} for v, d in col.field.flatchoices]
        order_field = col.name if col.kind == "field" else _order_field(col, model_admin)
        entry["sortable"] = (
            col.name in sortable and bool(order_field) and not sorts_on_redacted(redactor, col.key, order_field)
        )
        entry["order_index"] = index  # value to use in ?o=
        out.append(entry)
    return out


def _order_field(col, model_admin):
    """The ``admin_order_field`` of a callable column, or ``None``."""
    func = col.name if callable(col.name) else getattr(model_admin, col.name, None)
    return getattr(func, "admin_order_field", None)
