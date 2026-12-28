# admin_api_mcp: Design (v1)

> A thin layer that makes an existing Django `ModelAdmin` API-ready, and later MCP-ready,
> **without a second admin class**. The `ModelAdmin` stays the single source of truth;
> the API differs from the HTML admin only where you write an `api_` twin.

Status: REST API built (milestones 1–8), MCP add-on built (milestones 9–15, §14).
Package: `admin_api_mcp`. Repo: `django-admin-api-mcp/`.

---

## 1. Principles

1. **One class, two surfaces.** HTML admin and JSON API are driven by the same `ModelAdmin`.
   No serializers, no parallel permission system.
2. **Reuse Django's machinery, don't re-implement it.** `ChangeList` for lists, `get_form()` +
   inline formsets for writes, `has_*_permission` for authorization, `LogEntry` for audit.
3. **Override, don't configure.** API-specific behaviour comes from `api_` twins and
   `request.is_api`. These follow the same conventions as `list_display` / `get_list_display(request)`.
4. **Pure Django.** Only Django ≥ 4.2, Python ≥ 3.10. No DRF, no pydantic. Sync views.
5. **Exactly the same business rules.** A write through the API runs the same hooks as a
   save in the HTML admin, including erp_framework's `whole_changeform_validation`, `pre_save`,
   `post_save` and the `changeform_saved` signal, plus reversion.

### Other packages

The comparison with the other packages that put the Django admin behind MCP is in the README:
[choosing a library](../README.md#choosing-a-library). Before MCP, the REST-only packages were
django-api-admin (a parallel `APIModelAdmin` with DRF serializers) and django-admin-rest-api (the same
`ModelAdmin`, session auth only).

Ideas borrowed from django-admin-rest-api: delete-preview, nested `inlines` write block
through real formsets in one transaction, and the error envelope shape.

---

## 2. Architecture

```
                 ┌──────────────────────────── AdminSite (e.g. erp_admin_site) ─────────┐
                 │   ModelAdmin  ModelAdmin  ModelAdmin …   (registered once)            │
                 └───────────────▲──────────────────────────────────────────────────────┘
                                 │ wraps (no separate registration)
   /api/v1/… ──► AdminApiSite ───┤ auth → site.has_permission → resolve admin → view
                                 │
                     ┌───────────┴───────────┬──────────────┬───────────────┐
                 ListView              DetailView      WriteViews      ActionView …
                 (ApiChangeList)       (api_detail_     (process_       (get_api_actions)
                                        fields)          changeform)
                                 │
                       resolve(admin, "list_display", request)
                       get_api_X(request) → api_X → get_X(request) → X
```

### Components

| Component | Responsibility |
|---|---|
| `AdminApiSite` | Wraps an existing `AdminSite`. Global config: authenticators, page-size cap, version, `has_permission`. Generates URLs. Like `ERPFrameworkAdminSite`, it can be subclassed to change global behaviour. |
| `ApiAdminMixin` (optional) | Routes Django's getters to the `api_` twins when `request.is_api`, and adds `process_changeform()`. Admins **without** the mixin get it at runtime: `AdminApiSite.get_api_admin()` builds a cached subclass `(ApiAdminMixin, TheirAdmin)` for the API. |
| `resolver` | Single function implementing the twin lookup order (§3). |
| `ApiChangeList` | Subclass of `django.contrib.admin.views.main.ChangeList`, built from resolved api_ twins. |
| views | Plain Django function/class views returning `JsonResponse`. |
| `encoders` | Value → JSON (dates, decimals, FK objects, files, choices). |
| `auth` | Pluggable authenticator classes (session, token; OAuth later). |
| `ApiToken` model | Personal access tokens (§9). |

### Exposure

All admins on the wrapped site are exposed **by default**. To hide one:

```python
class InternalAdmin(admin.ModelAdmin):
    api_enabled = False
```

`AdminApiSite.is_exposed(model_admin)` is the hook for site-wide rules. Its default rule is
`settings.ADMIN_API_MODELS = {"exclude": [...], "include": [...]}` (app labels or `app_label.model`;
include wins), replaced per site by `AdminApiSite(models=...)`. `api_enabled = False` hides an admin
whatever the lists say. REST and MCP both read `is_exposed`, so one rule governs both surfaces. The
setting has no default exclusions. `AdminMcpSite.is_exposed` adds `AdminMcpSite.models`, a rule of the same shape
evaluated by the same `rule_allows`, whose default excludes `auth`, `sessions`, `contenttypes`, `admin` and
`admin_api_mcp`: an agent reaches the user table only when a site lists it.
`AdminMcpSite.resolve_excluded_models` (default empty) only narrows `resolve_entities` and the search index.

```python
# project urls.py
from admin_api_mcp import AdminApiSite
from erp_framework.sites import erp_admin_site

api_site = AdminApiSite(admin_site=erp_admin_site)  # version="v1" default
urlpatterns = [
    path("admin/", erp_admin_site.urls),
    path("api/", api_site.urls),  # → /api/v1/…
]
```

---

## 3. The `api_` convention

### Lookup order

For a hook `X` that has a twin:

```
get_api_X(request[, obj])  →  api_X  →  get_X(request[, obj])  →  X
```

The first one that is *defined* wins: a method overridden on the class, or an attribute
that is not `None`. Your Django code stays idiomatic and the API only diverges where you say.

### Hooks with twins (v1)

| Normal | Attribute twin | Method twin |
|---|---|---|
| `list_display` | `api_list_display` | `get_api_list_display(request)` |
| `list_filter` | `api_list_filter` | `get_api_list_filter(request)` |
| `search_fields` | `api_search_fields` | `get_api_search_fields(request)` |
| `ordering` | `api_ordering` | `get_api_ordering(request)` |
| `fields` / `fieldsets` | `api_fields` / `api_fieldsets` | `get_api_fields(request, obj)` / `get_api_fieldsets(request, obj)` |
| `readonly_fields` | `api_readonly_fields` | `get_api_readonly_fields(request, obj)` |
| `form` | `api_form` | `get_api_form(request, obj, change)` |
| `inlines` | `api_inlines` | `get_api_inlines(request, obj)` |
| `actions` | `api_actions` | `get_api_actions(request)` |
| `get_queryset` | — | `get_api_queryset(request)` |
| `list_per_page` | `api_list_per_page` | — |
| *(new)* | `api_detail_fields` | `get_api_detail_fields(request, obj)` |

### Everything else: `request.is_api`

`ApiRequestMiddleware` sets `request.is_api = False` on every request, and API views set it
to `True`. Any other hook can branch on it:

```python
def has_delete_permission(self, request, obj=None):
    if request.is_api:
        return False
    return super().has_delete_permission(request, obj)
```

### Example

```python
class SalesAdmin(TransactionAdmin):  # no mixin required
    list_display = ["slug", "date", "client", "get_stats_icon", "value"]
    api_list_display = ["slug", "date", "client", "balance", "value"]

    @admin_api_mcp.display(description="Balance")
    def balance(self, obj):
        return obj.get_balance()

    def get_api_queryset(self, request):
        return super().get_queryset(request).select_related("client", "store")
```

### Callables in `list_display`

Callables are **left out** of the API unless they are marked in one of two ways:
- (a) they are listed explicitly in `api_list_display`, or
- (b) they are decorated with `@admin_api_mcp.display(...)`.

That stops HTML-returning admin methods (`format_html`, icons) from leaking into JSON.
`@admin_api_mcp.display` behaves like `@admin.display` (description, ordering, boolean) and
also marks the method as safe for the API.

---

## 4. URL map

All URLs are under `<mount>/v1/`. The version comes from `AdminApiSite.version`.

| Method | Path | View | Permission |
|---|---|---|---|
| GET | `/` | registry: apps → models, with per-model perms | `site.has_permission` |
| GET | `/<app>/<model>/` | list | `has_view_permission` (or change) |
| GET | `/<app>/<model>/schema/` | columns, filters, actions, form fields, inlines | view |
| POST | `/<app>/<model>/` | create | `has_add_permission` |
| GET | `/<app>/<model>/<pk>/` | detail | `has_view_or_change_permission(obj)` |
| PATCH | `/<app>/<model>/<pk>/` | partial update | `has_change_permission(obj)` |
| PUT | `/<app>/<model>/<pk>/` | full update | `has_change_permission(obj)` |
| DELETE | `/<app>/<model>/<pk>/` | delete | `has_delete_permission(obj)` |
| GET | `/<app>/<model>/<pk>/delete-preview/` | cascade preview | `has_delete_permission(obj)` |
| GET | `/<app>/<model>/<pk>/history/` | admin history, newest first, `?limit=` | `has_view_or_change_permission(obj)` |
| POST | `/<app>/<model>/actions/<name>/` | preview an action; `"confirm": true` runs it | action's `allowed_permissions`, `change` when it declares none |
| any | `/<app>/<model>/<pk>/<child>/[<pk>/<child>/…]` + any tail above | nested admins (§15) | same, plus view on every ancestor |
| GET/POST | `/<app>/<model>/views/<name>/` | custom view (§16) | the view's `permissions` |
| GET/POST | `/<app>/<model>/<pk>/views/<name>/` | custom view on one object (§16) | the view's `permissions`, with `obj` |
| — | `/reports/<slug>/` | **reserved** (slick_reporting, later) | — |
| — | `/mcp/` (outside `/v1/`) | **reserved** (MCP, later) | — |

---

## 5. Read side

### 5.1 List: `ApiChangeList`

The list is built by a `ChangeList` subclass constructed exactly like
`ModelAdmin.get_changelist_instance()`, but from the resolved twins:

```python
cl = ApiChangeList(
    request_for_changelist,
    model,
    list_display=resolve("list_display"),
    list_display_links=(),
    list_filter=resolve("list_filter"),
    date_hierarchy=admin.date_hierarchy,
    search_fields=resolve("search_fields"),
    list_select_related=admin.get_list_select_related(request),
    list_per_page=resolve("list_per_page"),
    list_max_show_all=admin.list_max_show_all,
    list_editable=(),
    model_admin=admin,
    sortable_by=admin.get_sortable_by(request),
    search_help_text=admin.search_help_text,
)
```

`ApiChangeList.get_queryset()` starts from `get_api_queryset(request)` instead of
`get_queryset(request)`, by overriding `root_queryset`.

**Query parameters use the admin format** (decision 8): filters as `?client__id__exact=2`,
search as `?q=`, ordering as `?o=2.-1`, page as `?p=`, date hierarchy as `?date__year=2025`.

**Reserved API parameters** are an explicit set, `{_shape, _per_page}`. They are removed
from `request.GET` before `ChangeList` sees it, because `ChangeList` treats every unknown GET
key as a lookup. The prefix `_` alone can't be the rule: the admin owns `_facets`, `_popup`
and `_to_field`. `_per_page` is capped by `AdminApiSite.max_page_size`.
`IncorrectLookupParameters`, `SuspiciousOperation` and out-of-range pages map to `400 bad_lookup`.
`DisallowedModelAdminLookup` keeps its text; the rest answer a fixed detail, without ORM field names.

**Free-form lookups** (the ones no list filter consumes) must start at a field the API shows:
the pk, `list_display` field columns, `list_filter` fields, `date_hierarchy` and the API detail
fields of the add and the change form (`ApiChangeList.get_filters`, after the admin's own
`lookup_allowed`). `api_lookup_fields` / `get_api_lookup_fields(request)` replaces that set.
Django alone allows lookups on any local field, `?secret__startswith=a` included.

**Ordering** uses `?o=` with 0-based indexes into the API columns. Unmarked callables are
removed *before* the `ChangeList` is built, so the indexes match `/schema/`'s `order_index`.

### 5.2 Response (decision 10: lean + `/schema/`)

```json
GET /api/v1/store/sales/?q=S-00&p=1
{
  "count": 120, "page": 1, "pages": 3, "per_page": 50,
  "next": "/api/v1/store/sales/?q=S-00&p=2", "previous": null,
  "results": [
    {"pk": 7, "slug": "S-0007", "date": "2025-01-03",
     "client": {"pk": 2, "str": "Ahmed"}, "balance": "300.00", "value": "1500.00"}
  ]
}
```

Column labels, types, filter choices, actions and form fields live in `GET …/schema/`.

### 5.3 Columnar shape

The columnar shape matches `list_display` well, since rows are already ordered columns:

```json
{"count": 120, "page": 1, "pages": 3,
 "columns": ["pk", "slug", "date", "client", "balance", "value"],
 "rows": [[7, "S-0007", "2025-01-03", {"pk": 2, "str": "Ahmed"}, "300.00", "1500.00"]]}
```

| | Object rows | Columnar |
|---|---|---|
| Payload size | baseline | ~40–60 % smaller on wide lists |
| LLM / MCP token cost | higher | **lower** |
| Generic HTTP clients, JS, Python | natural | must zip columns and rows |
| Mirrors `list_display` order | implicitly | explicitly |

Object rows are the default and `?_shape=columnar` is the opt-in. The MCP layer always requests
columnar. The detail endpoint always returns an object.

### 5.4 Foreign keys and query budget (decision R4)

FKs are encoded as `{"pk": …, "str": …}`. `str` needs the related row, so:

- **List:** we reuse `ChangeList.apply_select_related()` unchanged. With
  `list_select_related = False` (the default), `ChangeList` already calls `select_related()`
  when a FK is in the (api_)list_display. Admins that set `list_select_related`
  explicitly keep control. M2M columns get `prefetch_related` added by `ApiChangeList`.
- **Detail:** FK and M2M fields in `api_detail_fields` are added to `select_related` /
  `prefetch_related` on `get_api_queryset()`.
- **`__str__` that touches more relations** remains the admin author's concern, the same
  as in the HTML changelist. `get_api_queryset` is the place to fix it.
- **Guarantee by test:** every endpoint has an `assertNumQueries` test proving that the query
  count does not grow with the number of rows (N+1 guard).
- Escape hatch: a custom encoder per field via `api_field_encoders = {"client": fn}`.

### 5.5 Detail

`api_detail_fields` sets the fields returned. Default: the fields of
`get_api_fieldsets(request, obj)`, flattened, plus `pk` and `str`. Readonly callables follow
the same marking rule as list callables. Inlines are included as nested lists, each read
through the inline's `get_queryset` and permission checks.

### 5.6 Sensitive fields (0.1.0)

`admin_api_mcp/sensitive.py`. `Redactor(model_admin, request)` decides per output key: the patterns of
`settings.ADMIN_API_SENSITIVE_FIELDS` (default `DEFAULT_SENSITIVE_FIELDS`: `password`, `passwd`,
`secret`, `token`, `api_key`, `apikey`, `private_key`, `access_key`, `credential`, `credentials`)
match whole `_`-separated parts of the key, case-insensitively; the admin's `api_sensitive_fields`
adds exact keys and `api_sensitive_exclude` removes them (`get_api_sensitive_*(request)` win).
Inlines use their own lists. A sensitive value becomes `REDACTED` (`"[redacted]"`), the key stays.
`Redactor.redact` walks dicts and lists, so keys inside a JSON value follow the same rule. Without a
request (`Redactor(model_admin, None)`) only the `api_sensitive_*` attributes count.

- Applied in `detail.serialize_object` (detail, write results), `serialize_inlines`,
  `serialize_totals` and `services.changelist` (both shapes; a redacted column's value is never
  computed). History carries field names, not values, and needs no redaction.
- `ApiChangeList.get_filters` refuses a free-form lookup with a sensitive part
  (`?api_key__startswith=a`, `?client__api_key=…`), and `get_ordering_field` refuses `?o=` on a
  sensitive column or order field; `describe_columns` marks those columns not sortable.
- `writes.build_post_data` refuses `REDACTED` sent as the value of a sensitive field, or of a sensitive
  key inside a JSON value (`Redactor.holds_placeholder`), in the main form and inline rows, with a field error.
- `contrib.search.indexer.Indexer.index_fields` drops a field any of the model's admins redacts; the
  fingerprint follows, and `search_index ensure` prunes the old rows.
- `mcp.resolve.allowed_targets` drops a search field whose value path the admin redacts, and
  `LiveEntityBackend` runs the admin's `get_search_results` over the fields left.
- The user model's `password` matches the default list. With it excluded, it shows the admin's
  masked summary (`encoders.encode_field_value`).

---

## 6. Write side

### 6.1 The pipeline refactor (decision 11a), as built

Today erp_framework's hooks run only inside `EntityAdmin._changeform_view`, which also renders
HTML. We extract the non-HTML part into a method that **both** surfaces call.

**Contract:** `process_changeform(self, request, obj, change) -> result`
- `request` is a POST request. The form data is in `request.POST` / `request.FILES`, exactly
  as the HTML change form submits it. For the API, this is a copy of the API request with
  `method = "POST"` and the JSON translated into change-form POST data (§6.2).
- `result` has attributes `valid`, `obj`, `form`, `formsets` and `change`
  (`admin_api_mcp.writes.ChangeformResult`, or any object with those attributes).
- The pipeline must not render or redirect. The caller does that: the HTML view renders the
  page or redirects, and the API serializes the object or the errors.

Because the API hands the pipeline a real POST request, every hook that reads
`request.POST` (`_create_formsets`, `get_formset_kwargs`, `save_formset`) behaves exactly as
in the HTML admin. No `data`/`files` arguments are needed.

`admin_api_mcp.writes.default_process_changeform(model_admin, request, obj, change)` mirrors
`ModelAdmin._changeform_view` minus rendering and is used when the admin defines no
`process_changeform`. The mixin deliberately does **not** define `process_changeform`: the
runtime subclass `(ApiAdminMixin, TheirAdmin)` must not shadow erp_framework's version.

erp_framework's `EntityAdmin.process_changeform` adds its hooks:

```python
def process_changeform(self, request, obj, change):
    ModelForm = self.get_form(request, obj, change=change)
    form = ModelForm(request.POST, request.FILES, instance=obj)
    formsets, inline_instances = self._create_formsets(request, form.instance, change=change)
    form_validated = form.is_valid()
    new_object = self.save_form(request, form, change=change) if form_validated else form.instance
    valid = all_valid(formsets) and form_validated and self.whole_changeform_validation(request, form, formsets, change)
    if valid:
        self.pre_save(form, formsets, change)
        self.save_model(...)
        self.save_related(...)
        log_addition / log_change
        self.post_save(request, new_object, form, formsets, change)
        changeform_saved.send(...)
    return ChangeformResult(valid, new_object if valid else None, form, formsets, change, ...)
```

### 6.2 Request handling around the pipeline

```
parse JSON → reject unknown / readonly keys (400)
→ POST data: PATCH = current values (form initial) + payload; POST/PUT = add-form initial + payload
→ "inlines" block → formset POST data (management form, row ids, DELETE)  (§6.3)
→ file uploads → FILES (UploadedFile per field, main form and inline rows)  (§6.3)
→ post_request = copy(request) with method="POST", POST=data, FILES, in-memory message storage
→ with transaction.atomic():
     with admin.create_revision(post_request) if VersionAdmin else nullcontext():
         result = admin.process_changeform(post_request, obj, change)  # or the default
     if not result.valid: set_rollback(True)
→ 201/200 with detail payload (+ "messages" from message_user)  |  400 validation_failed | 409 conflict
```

Messages raised with `message_user` / `messages.*` during an API write are captured in
memory and returned in the response. They never reach the session, so they don't show up
later in the HTML admin.

**Reversion (decision 23):** `VersionAdmin` records revisions only by wrapping
`add_view`/`change_view` in `self.create_revision(request)`, so the API must open that
context itself. Its `log_addition`/`log_change` overrides then attach the comment, as
they do in the HTML admin.

### 6.3 Inline payload (decision 12)

```json
PATCH /api/v1/store/sales/7/
{
  "client": 2,
  "inlines": {
    "items": [
      {"product": 5, "quantity": 3, "price": "10.00"},
      {"pk": 41, "quantity": 1},
      {"pk": 42, "_delete": true}
    ]
  }
}
```

- The key is the formset **prefix** (`get_default_prefix()`), also listed in `/schema/`.
- Translated into real formset data: `items-TOTAL_FORMS`, `items-INITIAL_FORMS`,
  `items-N-id`, `items-N-DELETE`, …
- Row semantics (same for POST, PUT and PATCH): a row with `pk` updates that row, merged onto
  its current values; `"_delete": true` deletes it. A row without `pk` creates a new row.
  Existing rows that are **not mentioned are kept unchanged**: they are still submitted as
  initial forms with their current values, so formset-level validation sees the whole set.
- Inline permissions (`has_add/change/delete_permission` on the inline) are checked by the
  formset machinery, as in the HTML admin. `TransactionItemAdmin`'s overrides apply unchanged.
- erp_framework's `PrepopulatedAdmin` initial-data logic is **not** applied on API writes
  (initial values are a UI concern). → *Decided (round 3).*

**File and image fields** (main form and inline rows, REST and MCP):

- `{"filename": "a.pdf", "content_base64": "..."}` uploads. `writes.Uploads` decodes it into a
  `SimpleUploadedFile` in the post request's `FILES` before the admin form runs, so the field's own
  validation applies (`ImageField` checks the image, validators, `required`).
- Bad base64, a missing or invalid `filename`, or more bytes than `AdminApiSite.max_upload_size`
  (default 5 MiB) is a field error in the `validation_failed` envelope.
- `null` posts the `ClearableFileInput` clear checkbox (`<field>-clear`): an optional file is
  cleared, a required one is kept. Any other value, such as what reads return, keeps the file.
  Form initial values leave file fields out, so a write that does not name the field keeps it.
- Reads return `{"name", "url"}` (the storage's url), or `null` when empty.
- Base64 adds a third: `DATA_UPLOAD_MAX_MEMORY_SIZE` (Django default 2.5 MB) must hold the whole
  JSON body. A larger body answers `413 payload_too_large` (REST and MCP HTTP).
- An MCP dry run validates the upload (base64, name, size, the form field) and stores nothing.

### 6.4 Error envelope

```json
400 {"error": "validation_failed",
     "fields": {"client": ["This field is required."]},
     "non_field_errors": ["Total does not match items."],
     "inlines": {"items": {"rows": [{"index": 1, "pk": 41, "errors": {"quantity": ["…"]}}],
                           "non_form_errors": []}}}
401 {"error": "not_authenticated"}
403 {"error": "permission_denied", "help": "GET /api/v1/ to see what you may do on each model."}
404 {"error": "not_found"}
400 {"error": "bad_lookup", "detail": "…"}
409 {"error": "conflict"}            # IntegrityError
405 {"error": "method_not_allowed", "detail": "Allowed: GET"}
500 {"error": "server_error", "detail": "The request failed; see the server log."}
```

`AdminApiSite.api_view` authenticates first (401), then checks the method (405) and the site
permission (403). Any other exception goes through `errors.server_error` (also used by MCP tools): logged
to `admin_api_mcp.api`, an `ATOMIC_REQUESTS` transaction rolled back, the JSON 500 returned. Django's
`Http404`, `PermissionDenied`, `MultiPartParserError`, `BadRequest` and `SuspiciousOperation` keep Django's
own answer.

---

## 7. Actions (decision 13), as built

`POST /api/v1/<app>/<model>/actions/<name>/` with body `{"pks": [1, 2, 3]}` or `{"all": true}`.
`all` honours the changelist filters passed as query params, e.g. `…/actions/post/?status__exact=draft`.
The call returns a preview and runs nothing; `"confirm": true` in the body runs the action (0.1.0).

- `actions.select` resolves the action, checks its permissions and builds the selection (404, 403
  and `nothing_selected` come from here). `actions.preview` returns `{"action", "description",
  "count", "objects": [first 20 as {"pk", "str"}], "more"?, "confirm_required": true}`, plus the
  admin's delete confirmation data as `preview` for `delete_selected` without an API twin.
  `actions.execute` runs it.

- The action set comes from `get_api_actions(request)` → `api_actions` → `get_actions(request)`.
  `actions.available_actions` keeps the actions the token scopes allow for every operation in
  `scopes.required_ops`. The user needs one of the declared `allowed_permissions`, as in the
  admin, and `change` for an action that declares none of them (stricter than the admin). A read-only action declares `permissions=["view"]`. An
  unknown or forbidden action returns 404.
- The queryset is the API changelist's (`get_api_queryset` + filters) narrowed to `pks`.
- The action receives a POST request with `action`, `_selected_action`/`select_across` and
  `post=yes`, so confirmation-style actions such as `delete_selected` complete.
- `message_user` output is captured in memory and returned:
  `{"action", "count", "messages": [{"level", "text"}], "result"}`.
- **HttpResponse actions** (exports, intermediate pages): the action runs in a transaction. If it
  returns an `HttpResponse`, the transaction is rolled back and `400 action_not_supported` is
  returned. To expose such an action, define its **API twin**
  `api_<action_name>(self, request, queryset)` returning JSON-serializable data, which becomes
  `"result"`.
- `PermissionDenied` raised inside an action → 403.
- `/schema/` lists the available actions with `api_twin: true|false`.

## 8. Delete (decision R5)

- `DELETE …/<pk>/` → `has_delete_permission(obj)` → `get_deleted_objects()` check (protected
  relations → 409 with the list) → `delete_model()` → `log_deletion`.
- `GET …/<pk>/delete-preview/` → the same `get_deleted_objects()` output as JSON:
  `{"to_delete": [...nested str...], "model_count": {...}, "perms_needed": [...], "protected": [...]}`.

---

## 9. Authentication (decisions 15, R6, R7)

### 9.1 Authenticators

```python
class AdminApiSite:
    authenticators = [TokenAuthenticator, SessionAuthenticator]  # v1, as built
    # OAuth: a project-side OAuthAuthenticator (django-oauth-toolkit) goes first, see oauth.md
```

Each authenticator returns a user, or `None` to let the next one try. Then
`site.has_permission(request)` is enforced: the wrapped `AdminSite.has_permission`, i.e.
is_active + is_staff by default, or erp_framework's rule.
`SessionAuthenticator` enforces CSRF for unsafe methods. `TokenAuthenticator` does not
(it isn't cookie based). A request that sends a Bearer token is **never** authenticated by the
session: an invalid, revoked or expired token is `401 invalid_token`, not a fall-through.

### 9.2 `ApiToken`: built small, with room to grow

```python
class ApiToken(models.Model):
    user = FK(AUTH_USER_MODEL, related_name="api_tokens")
    name = CharField(max_length=100)  # "mobile app"
    prefix = CharField(max_length=12, unique=True)  # shown in admin, used for lookup
    key_hash = CharField(max_length=128)  # sha256(secret); secret shown once
    created = DateTimeField(auto_now_add=True)
    expires_at = DateTimeField(null=True, blank=True)
    last_used_at = DateTimeField(null=True, blank=True)  # throttled update
    revoked_at = DateTimeField(null=True, blank=True)
    scopes = JSONField(default=list, blank=True)  # [] = full user permissions; see 9.3
    kind = CharField(default="pat", max_length=20)  # "pat" | "mcp" | "service"
```

Header: `Authorization: Bearer aapi_<prefix>_<secret>`.

**Planned expansion:**
1. **Scopes (built, §9.3).**
2. **MCP tokens (built):** `kind="mcp"` tokens for MCP clients, filterable in the token admin.
3. **OAuth 2.1 (documented, [oauth.md](oauth.md)):** a project-side authenticator backed by
   django-oauth-toolkit. `ApiToken` is untouched, and OAuth access tokens map to the same user
   and scopes model through `request.api_token`. The library ships no OAuth server.
4. **Swappable model (built):** `ApiToken.Meta.swappable = "ADMIN_API_TOKEN_MODEL"` with an
   `AbstractApiToken` base, in case a project needs extra columns (org, tenant).

**As built:**
- `ApiToken.objects.create_token(user, name, expires_at=None, kind="pat")` returns
  `(token, raw)`. Only `sha256(secret)` is stored, and lookup is by `prefix` with
  `hmac.compare_digest`. `last_used_at` is updated at most once a minute.
- `ApiTokenAdmin` is registered on the **wrapped** admin site by `AdminApiSite`
  (`register_token_admin=True`), and never exposed through the API itself (`api_enabled = False`).
  On add, the raw token is shown once on the add response page, not in a message. Staff users see only their own
  tokens, and a "Revoke selected tokens" action is provided.
- `manage.py create_api_token <username> [--name] [--kind pat|mcp|service] [--expires-days N]
  [--scope S ...]` prints a raw token (for CI or MCP clients).

### 9.3 Token scopes (milestone 10, as built)

A scope is `"<app_label>.<model_name>:<op>"`, `op ∈ {view, add, change, delete}`, `*` allowed in
any part: `store.sales:view`, `store.*:view`, `cash.*:*`. `scopes = []` means the user's full
permissions. Scopes only **narrow**: `has_*_permission` stays the ceiling. As in Django,
`change` implies `view`.

- **Enforcement** in `ApiAdminMixin.has_{view,add,change,delete}_permission` (AND with the
  scopes when `request.api_token` is set). Every API request goes through the mixin, so the
  registry perms, `/schema/`, actions (`scopes.required_ops`) and the changelist follow.
- **Inlines** are separate `InlineModelAdmin` instances, not covered by the mixin: for scoped
  requests `get_inlines` returns cached `Scoped<Inline>` subclasses whose `has_*_permission`
  check the inline model's own scope (auto-created M2M inlines use the parent's).
- **Second line of defense** in `admin_api_mcp.services` (lookup, create, update, delete,
  delete-preview) and actions, for admins that override `has_*_permission` without `super()`.
- Edited as a textarea in `ApiTokenAdmin` (the model field stays `editable=False`, so no
  migration) and with `create_api_token --scope`.

Related fix (milestone 10): inline rows the user may not add, change or delete are **rejected**
with a 400 row error. Django's inline forms (`DeleteProtectedModelForm.has_changed`) silently
ignore them, so the API used to answer 200 for changes it did not make.

---

## 10. Out of scope for v1 (reserved in the design)

| Item | Reservation |
|---|---|
| Custom admin views (`view_view`, `get_by_slug`) | **built**: `@admin_api_mcp.view` (§16) |
| MCP server | **built** (§14) |
| JSON Schema | **built**: `/schema/` → `input_schema` (§14.4) |
| OpenAPI | **built**: `/openapi.json` and Swagger UI at `/docs/`, from the same `schema/` payload ([rest-api.md](rest-api.md#openapi-and-swagger-ui)) |
| OAuth 2.1 (remote MCP connectors) | **documented**: [oauth.md](oauth.md), a project-side authenticator (django-oauth-toolkit) in `AdminMcpSite.authenticators` |

The items not built yet (reports, bulk edit, async views) are on the [roadmap](roadmap.md).

---

## 11. Testing strategy

- **Parity tests:** the same payload via HTML admin POST and via API must give identical DB
  state, `LogEntry` rows and reversion versions.
- **Twin resolution tests:** every hook in §3 against all four lookup levels.
- **Query budget:** `assertNumQueries` on list/detail with 1 and 20 rows; the count must be equal.
- **Permission matrix:** anonymous / non-staff / staff-without-perm / staff-with-perm × every endpoint.
- **ERP integration:** in erp_framework's test suite, a `TransactionAdmin` with
  `whole_changeform_validation` returning `False` must reject the API write.

---

## 12. Prototype milestones

1. Skeleton: package, `AdminApiSite`, resolver, `request.is_api`, session auth, registry endpoint.
2. List: `ApiChangeList`, encoders, FK objects, `/schema/` (columns + filters).
3. Detail + delete + delete-preview.
4. Writes: default `process_changeform`, JSON → form data, inlines translation, errors, reversion.
5. erp_framework refactor: `EntityAdmin.process_changeform`, with `_changeform_view` calling it.
6. Actions with message capture.
7. `ApiToken` + `TokenAuthenticator` + token admin.
8. erp_framework hook: `erp_framework.api.erp_api_site` + docs + erp-side tests, and a smoke
   test against the framework's `api_tests` app (`Order` + `OrderLine` inline):
   `examples/erp_smoke/`.

**Status: all 8 done.** Commits: django-admin-api `a67d75c…`; django-erp-framework `e1a9766`
(process_changeform refactor) and `259c3f7` (`erp_framework.api`).

Phase 2 (MCP), one commit each:

9. Service layer: views → `admin_api_mcp.services` (`(request, …) → dict`).
10. Token scopes (§9.3).
11. JSON Schema for write payloads (§14.4).
12. MCP tool layer, SDK-free (§14.2–14.3).
13. Streamable HTTP `/mcp/` on the official SDK (§14.5).
14. stdio `manage.py mcp_serve` (§14.6).
15. Conformance with the official client + version matrix (§14.8).
16. erp_framework: `erp_framework.api.erp_mcp_site`, `changeform_saved` now sends `request`
    (so receivers can check `is_dry_run`); MCP smoke test. django-erp-framework PR #55
    (`feature/admin-api`, with the two phase-1 commits rebased onto `develop`).

Phase 3:

17. Nested admins: generic layer (`admin_api_mcp.nested`) + django-subadmin adapter
    (`admin_api_mcp.contrib.subadmin`), REST routes, MCP `parents` (§15).
18. Custom views: `@admin_api_mcp.view`, REST `views/<name>/` routes, `run_view` + promoted MCP
    tools (§16).

### Next

The plan ahead is in [roadmap.md](roadmap.md).

### Package name

- PyPI distribution name: settled on `django-admin-api-mcp` (`django-admin-api` was taken, and the first alpha shipped as `django-admin-api2`; the import package is `admin_api_mcp` since 0.1.0, the unrelated package installs `admin_api`).

---

## 13. Request flags and twin routing

1. **Columnar:** object rows by default; `?_shape=columnar` opt-in. MCP uses columnar.
2. **PrepopulatedAdmin on API writes:** skipped.
3. **`request.is_api`:** set by `admin_api_mcp.middleware.ApiRequestMiddleware` (`False` on
   every request). API views set it to `True`. A system check (`admin_api_mcp.E001`) fails if the
   middleware is missing, so `request.is_api` can be used without `getattr`.
4. **Automatic routing in the mixin.** `ApiAdminMixin` overrides the normal Django getters
   (`get_form`, `get_fieldsets`, `get_fields`, `get_readonly_fields`, `get_inlines`,
   `get_list_display`, …) so that when `request.is_api` they return the resolved twin.

   *Why this matters:* Django's getters call each other internally. `get_form()` calls
   `get_fieldsets()`, which calls `get_fields()`, and `get_readonly_fields()` decides what is
   excluded. The rejected option was "API views call the resolver explicitly": the view would
   fetch `api_form` itself, but when Django then builds the form, its *internal* calls still
   hit the normal `get_fieldsets` and `get_readonly_fields`, so `api_readonly_fields` would be
   silently ignored. Routing inside the getters makes every internal call API-aware, and
   `process_changeform` needs no API branch.

   *Consequence (revised in milestone 2):* routing needs `ApiAdminMixin` in the MRO. Admins
   without it get a cached runtime subclass `(ApiAdminMixin, TheirAdmin)` from
   `AdminApiSite.get_api_admin()`, used only for API requests. All twins therefore work with
   or without the mixin, and the planned system check W001 was dropped.

   MRO note: with an explicit mixin (`class A(ApiAdminMixin, ModelAdmin)`), your own
   `get_X` override sits *above* the mixin and wraps the twin's result when it calls `super()`.
   With the runtime subclass, the mixin sits above your class, so a twin replaces your `get_X`
   for API requests. Both follow the lookup order: a twin beats `get_X`.

---

## 14. MCP (milestones 9–15, as built)

Decisions (phase 2): both transports; the official `mcp` SDK (a core dependency from 0.1.0a2; first an optional `[mcp]` extra, now gone),
bridged into a sync Django view; 8 generic tools; permissions as the ceiling plus `dry_run`,
delete `confirm` and a site-level `read_only`; no `mcp_` twin chain; API tokens only (OAuth
later); scopes now; JSON Schema + `structuredContent`.

### 14.1 Layers

| Layer | Module | Imports the SDK |
|---|---|---|
| Services: `(request, …) → dict`, shared with the REST views | `admin_api_mcp.services` | no |
| Tools: `ToolSpec`, 8 handlers, `AdminMcpSite` | `admin_api_mcp.mcp.{tools,handlers,sites}` | no |
| Glue: SDK `Server`, Django ⇄ ASGI bridge, view, stdio | `admin_api_mcp.mcp.{server,bridge,views,stdio}` | **yes** |

`admin_api_mcp.mcp` imports without the SDK (so `erp_framework` can define a site
unconditionally); `mcp_site.urls` and `mcp_serve` raise `ImproperlyConfigured` with the install
hint when it is missing. (The planned system check W002 was dropped: the URLconf already fails
loudly.)

```python
# pip install django-admin-api-mcp           (pulls in mcp>=2.3,<3)
from admin_api_mcp.mcp import AdminMcpSite

mcp_site = AdminMcpSite(api_site)            # read_only=False, server_name=…, instructions=…
urlpatterns += [path("mcp/", mcp_site.urls)]
```

### 14.2 Tools

| Tool | Arguments | Backed by |
|---|---|---|
| `list_models` | – | `services.registry` + `mcp_description`; per model `can` (allowed operations), `actions` (allowed names), `views` |
| `describe_model` | `model`, `id?` | `services.schema(instance=, row_id="id")`: the input schema built once (per object with `id`) |
| `list_objects` | `model`, `filters{}`, `search`, `ordering[]`, `page`, `per_page` | `services.changelist`, always columnar, 25/page default |
| `get_object` | `model`, `id` | `services.detail` |
| `get_history` | `model`, `id`, `limit` | `services.history`: the object's LogEntry rows (`when`, `user`, `action`, `message` as rendered by `get_change_message`), newest first, 20 by default, at most 100, a `hint` when older rows exist |
| `create_object` | `model`, `data`, `dry_run` | `services.create` |
| `update_object` | `model`, `id`, `data`, `dry_run` | `services.update(partial=True)` |
| `delete_object` | `model`, `id`, `confirm`, `confirm_token` | `services.delete_preview` unless `confirm`, then `services.delete` (with `require_dry_run`, plus a `confirm_token`) |
| `run_action` | `model`, `action`, `ids[]` or `all` + `filters{}`, `confirm`, `confirm_token` | `services.run_action`: `actions.select`, then `actions.preview` without `confirm` (with `require_dry_run`, plus a `confirm_token`), `actions.execute` with it |
| `run_view` | `model`, `view`, `id?`, `params{}`, `dry_run` | `services.run_view` (§16) |
| *view tools* | `id?`, the view's params, `dry_run?` | views with `mcp_tool=` (§16) |

- MCP speaks `id` and `label` where REST speaks `pk` and `str` (0.1.0): object heads, inline
  rows, every related record (`{"id", "label"}`), `list_objects` `columns[0]`, `describe_model`
  `id_field`. The arguments `pk` and `pks` stay accepted as aliases of `id` and `ids` for one
  release; an inline row sent with `id` updates that row. The rename lives in
  `admin_api_mcp/mcp/handlers.py` (`mcp_keys`); services and REST keep `pk`/`str`.
- Messages name records by verbose name and say "ID" (`"No sales with ID 9."`). Unknown, hidden
  and excluded models all answer `"This kind of record is not available here."`. A
  `PermissionDeniedError` without a detail gets a default one; the services pass one per
  operation (`"You may not change this sales."`). Library messages are wrapped in `gettext`.
- `list_objects` with a `search` that finds nothing adds `searched_fields`, `id_filters` (the
  `list_filter` relation parameters, `<path>__<target field>__exact`, as Django's
  `RelatedFieldListFilter` names them) and a `hint`.
- `model` is `"app_label.model_name"`. `ordering` takes column names (`"-date"`), translated to
  the admin's `o=` indexes; `filters` are the admin's own changelist parameters, as listed by
  `describe_model` (`filters[].choices[].params`).
- Errors are `isError` results carrying the REST envelope plus `status`. Permission errors add
  `help`: call `list_models` to see what the user may do. An invalid **dry run**
  is a normal result (`{"dry_run": true, "valid": false, "errors": …}`).
- Annotations: reads are `readOnlyHint`; update/delete/actions `destructiveHint`.

### 14.3 Admin and request hooks

- `mcp_enabled = False` hides an admin from MCP only. `AdminMcpSite.is_exposed()` for site rules.
- `mcp_description` (str or `callable(request)`) is shown to the LLM in `list_models` and
  `describe_model`. It is read through `ApiAdminMixin.get_mcp_description(request)`, which an
  admin overrides to return another attribute, e.g.
  `def get_mcp_description(self, request): return self.description`.
- `request.is_mcp` (MCP requests are also `is_api`, so all `api_` twins apply).
- **Dry runs validate only** (0.1.0). `services.create/update(dry_run=True)` run the permission
  checks and `get_object` (the admin's queryset), build the POST data and call the admin's
  `validate_changeform(request, obj, change)` when it defines one, else
  `writes.validate_changeform`: `get_form`, `_create_formsets`, `form.is_valid()`, `all_valid`.
  No `save_form`, `save_model`, `save_related`, `log_*` or custom `process_changeform` runs:
  no signals, side effects or writes. `request.is_dry_run` is `True` during the
  validation. A write view's dry run runs `view_object`, the permission checks and `clean_params`
  and does not call the view; invalid params give `valid: false`. Results:
  `{"dry_run", "valid", "errors" | "note"}` plus `confirm_token` when gated; `object` and
  `totals` come with the real write.
- `ApiRequestMiddleware` sets `is_api`, `is_mcp` and `is_dry_run` to `False` on every request.
- `AdminMcpSite.get_instructions(request)` is sent at `initialize`; the HTTP view builds one SDK
  `Server` per request, stdio asks once at start. Default: `instructions` plus the user's
  `McpUserInstructions` (§14.11). `AdminMcpSite.get_language(request)` (default `None`: keep the
  active language, e.g. from `LocaleMiddleware`) wraps `call_tool` and `get_tools` in
  `translation.override`.

### 14.4 JSON Schema

`admin_api_mcp.jsonschema.input_schemas(model_admin, request, obj=None)` → `{"create", "update"}`
(draft 2020-12, `null` when not permitted), generated from `get_form()` and the inline
formsets, so readonly fields and `api_` twins apply. Create: required = form-required fields
**without an initial value** (the API fills those in; given as `default`). Update: PATCH
semantics; inline rows may carry `pk` and `_delete`. Relations as pk with `x-related-model`;
decimals as string or number; choices as `enum`; file fields as an object
`{filename, content_base64}` (§6.3). Also on `/schema/` as
`input_schema`.

### 14.5 Streamable HTTP (`/mcp/`)

Stateless, JSON responses (no SSE, no sessions). In the Django view, **before** the SDK:
POST only (GET/DELETE → 405); `Origin` must be the request host or in `CSRF_TRUSTED_ORIGINS`
(DNS-rebinding rule of the spec); `AdminMcpSite.authenticators` (default: Bearer API token
only; a session is not enough) → 401 with `WWW-Authenticate`; `api_site.has_permission`. Then
`async_to_sync(bridge.handle)`: a fresh stateless `StreamableHTTPSessionManager` per request, a
hand-built ASGI scope, and the Django request in a contextvar. Tool calls run via
`sync_to_async(thread_sensitive=True)`, i.e. back on the view's thread and DB connection, so
transactions behave as in a normal view. Works under WSGI and ASGI.

### 14.6 stdio (`manage.py mcp_serve`)

`--token` or `$ADMIN_API_TOKEN`; `--user` only with `DEBUG`; `--site dotted.path` (default: the
only `AdminMcpSite` the URLconf creates). One synthetic request per message: the token is looked
up on every call (revocation is immediate, scopes apply), `close_old_connections()`, in-memory
message capture. The SDK diverts stray stdout to stderr while serving.

### 14.7 Write safety (0.1.0a2)

Three generic additions to the create/update/dry-run path. None is specific to one project.

**Header totals.** `ApiAdminMixin` admins may declare `api_totals = ["value", "quantity"]` (or
`get_api_totals(request, obj)`): field names, admin methods or model attributes, resolved like
`api_detail_fields` entries. A write result carries them as `totals` next to `object` (REST:
`totals` inside the object, like `messages`). `services._saved` reloads the object through the
admin's queryset after the save, inside the transaction, so values written by signals or
`QuerySet.update()` show up in `object` and `totals`.

**`require_dry_run`.** `AdminApiSite(admin_site, require_dry_run=True)` (default `False`, 0.1.0; before,
on `AdminMcpSite`); an admin overrides it with `mcp_require_dry_run = True | False`. The gate lives in
`services` and covers REST and MCP alike: creates, updates, actions, deletes and write views (MCP
`create_object`, `update_object`, `run_action`, `delete_object`, `run_view` and promoted view tools; REST
`POST`, `PATCH`/`PUT`, `actions/<name>/`, `DELETE`, `views/<name>/`). REST asks for a dry run with
`?dry_run=1` and sends the token in the `Confirm-Token` header. A valid dry run (for actions and deletes:
the preview) returns `confirm_token`; the real write must pass it, or fails with 409 `dry_run_required`
(no token) or 409 `invalid_confirm_token` (expired, forged, already used, for other arguments, or the
object changed).

- The token is a `TimestampSigner` signature (salt `admin_api_mcp.confirm.<API site name>`) over a
  random `jti`, stored in `McpConfirmation` (0.1.0a3) with a SHA-256 fingerprint of the user pk,
  the API token pk, the operation, the model path, the parents, the exact `data` / `pk` /
  `params`, the object's stored row (all concrete fields, read fresh; inline rows are not
  included) and the admin's `get_mcp_confirm_state(request, obj)` (default `None`; `obj` is `None`
  for a create). The hook pins state stored outside the row, such as the last row of a status
  log, and returns plain values. Valid for `AdminApiSite.confirm_token_max_age` seconds (900).
- Single use: the real write spends the row with one conditional `UPDATE` (`jti`, fingerprint,
  `used_at IS NULL`); a replay or a concurrent second call matches no row. A call that does not
  match leaves the token unspent. The real write reads the object's row `FOR UPDATE`, spends the
  token and saves in one transaction: a failed write leaves the token unspent. Each row has
  `expires_at`; issuing a token deletes expired rows.
- 404 and 403 come before the 409: the services load the object and run the write's permission
  and scope checks (`services.check_add_permission` / `check_change_permission` / `check_delete_permission`,
  `custom_views.check_view_permission`) before `confirm.verify`.
- An action's token is bound to the action, the sorted `ids` (or `all`), the `filters` and, as
  state, the sorted pks the selection holds when the preview ran and when the run starts: a
  record that joins or leaves the selection voids it. Selected rows are not locked.
- A delete's token is bound to the `id` and, as state, the row, `get_mcp_confirm_state` and the
  deletion summary of the preview: a cascade row added or removed voids it.
- An invalid dry run returns no token. Read tools are not gated.

**Audit log.** `admin_api_mcp.audit.log` writes one INFO record per REST request (`AdminApiSite.api_view`) and
MCP tool call (`AdminMcpSite.call_tool`) to `admin_api_mcp.audit` (`extra={"audit": {...}}`): channel,
operation, user pk, token prefix, `REMOTE_ADDR`, model, pk, view, action, pks, `all`, `dry_run`, `confirm`,
outcome. REST fills the MCP argument names from the URL, `?dry_run`, `Confirm-Token` and an action's body
(`audit.rest_arguments`). Caller strings are logged with `repr`. `data`, `params` and `confirm_token` are left
out. A view or tool that raises is logged as `server_error`; a 404, 403 or 400 Django answers itself as
`not_found`, `permission_denied` or `bad_request`.

**LogEntry.** For API requests `ApiAdminMixin.log_addition` / `log_change` store a plain-text
message, the rendered change message plus the note of `audit.note` (`Changed Status. Via API, token 1a2b3c4d.`).
The HTML admin keeps Django's structured message. Django's `log_deletions` (`log_deletion` before 5.1)
takes no message: for an API delete the mixin sets the note on the rows it returns. A write view run
on one record logs a change, `Ran <view title>.`, inside its transaction (REST and MCP; a dry run rolls
it back). The message carries no
parameter values. Write views without a record log nothing.

### 14.8 Tests

`tests/test_mcp_tools.py` (handlers via `call_tool`), `tests/test_mcp_write_safety.py` (totals,
confirm token, LogEntry note), `test_mcp_http.py` (raw JSON-RPC through
the test client, gatekeeping, ASGI), `test_mcp_stdio.py` (official client in-process, CLI),
`test_mcp_conformance.py` (official client vs. live HTTP server and a real `mcp_serve`
subprocess, in both the 2025-11-25 handshake era and the 2026-07-28 stateless era).
`noxfile.py` (`uvx nox`): Django 4.2 / 5.2 / 6.1 × `mcp` 2.3.0 / latest `<3`, each Django on
the lowest Python it supports within our range (3.10 / 3.12 / 3.13), one row each for Python 3.11
(Django 5.2), Django 6.0 (Python 3.12) and Python 3.14 (Django 6.1), plus a `lint` session.

---

### 14.9 Resolving names (0.1.0)

Users type names ("john", "invoices"), tools take ids. `resolve_entities` closes that gap
across every model the user can see, in one read-only call.

- **Contract.** `terms[]` of `{text, kind?, models?, for_field?}`, `limit` (default 5, cap 20), and a
  top-level `models`: the default for every term without its own `models` or `for_field` and with
  `kind` other than `models`.
  Per term: `objects` and `models`, each `{status, more, candidates}`; `objects` also lists
  `searched_models` when its status is `none` or the call passes `verbose=true`. `kind` (`any`, `objects`, `models`) picks the lists; `models` and
  `for_field` imply `objects`. Object candidates: `model`, `id`, `label` (`str(obj)` read from
  the scoped queryset), `confidence`, `match`, `matched_field`. Model candidates: `model`,
  `label`, `language`, `confidence`, `match`. No other field values leave the server.
- **Two lists.** A model name and an object name can both match one word ("server": the model
  and the object "Server Maintenance"); each list gets its own status, so a label hit never
  decides an object's status.
- **Allowed set**, per request: admins exposed to MCP, `has_view_or_change_permission`, token
  scope `view`, not in `AdminMcpSite.resolve_excluded_models` (app labels or `app_label.model`;
  default empty). Objects come from the admin's
  `get_queryset(request)` and its live `get_search_fields(request)`. An unknown, hidden or
  excluded model in `models` is skipped the same way, and a hidden `for_field` source or target
  answers the same 404 as an unknown one.
- **`for_field`**: `{model, field}` with a relation field of the add form or
  `inlines.<prefix>.<field>`; the target is the related admin's queryset with the form field's
  `limit_choices_to`, as Django's autocomplete does. With `to_field_name`, `id` is that field.
- **Match and confidence** (casefolded, whitespace collapsed): `exact` 1.0, `exact_code` 0.95
  (field named `slug`, `code`, `reference`, `ref_number`), `prefix` 0.85, `word` 0.8,
  `word_prefix` 0.75, `contains` 0.6, `search` 0.5 (the admin's search found the row, no single
  field holds the whole term). A candidate scores its best field.
- **Status**, computed over all scored candidates before `limit`: `none` without candidates; with
  `exact` / `exact_code` candidates, `unique` when exactly one is; else `unique` when exactly one
  candidate reaches 0.7; else `ambiguous`. For objects, candidates at 0.7 or more in two models are
  `ambiguous` too. The instructions turn it into behaviour: reads use any
  `unique`, writes only an `exact` / `exact_code` `unique`, `ambiguous` and `none` ask.
- **Backend seam.** `AdminMcpSite.get_entity_backend()` (class attribute `entity_backend_class`)
  returns the object that finds candidates: `search_objects(request, term, targets)` returns
  scored hits plus a "scan capped" flag, `search_models(request, term, targets)` returns model
  hits. The tool keeps the contract, the allowed set, the status and the labels. The default
  `LiveEntityBackend` runs `get_search_results` over each target queryset on any database,
  fetches the exact (`iexact`) rows first, then scores at most `scan_limit` (200) rows per model, and
  at most `max_searches` (100) model searches per call.
  Model names are matched under every `settings.LANGUAGES` code when the project sets it, else
  the active language and `LANGUAGE_CODE`.
- Rejected: one `list_objects` call per model (the agent must guess the models, gets no ranking,
  and hidden rows of other admins stay unscoped in reports); a fuzzy match on the default manager
  (ignores the admin's `get_queryset`); a single merged list (a model name decides an object's
  status).
- Tests: `tests/test_mcp_resolve.py`.

### 14.10 Search index (`admin_api_mcp.contrib.search`)

An opt-in app (`INSTALLED_APPS`, label `admin_api_mcp_search`) that stores searchable text for
`resolve_entities`. A REST-only project does not get its table, signals or migrations.

| Concern | Owner |
|---|---|
| Which rows exist: field derivation, label rows, aliases, `fold()`, signals, rebuild, `ensure` | `indexer.py`, `fold.py` |
| Allowed set, match and confidence from `norm`, `status`, live labels | `admin_api_mcp/mcp/resolve.py` (tool), `backend.py` |
| Storing rows, finding candidates, fuzzy ordering | the engine (`engines/`) |

- **Rows.** Object rows: one per (object, field) for each MCP-exposed admin minus
  `resolve_excluded_models`, from its `search_fields` and `api_search_fields` reduced to local
  `CharField` / `TextField` / integer / decimal fields (prefixes and lookups stripped; relation
  paths, dates, booleans skipped). `get_search_index_fields()` on the admin replaces that list.
  Empty values make no row. Model rows: `verbose_name`, `verbose_name_plural`, `model_name` and
  `search_aliases[code]` under every `LANGUAGES` code, one row per (model, folded text).
- **Row identity.** `content_type` is the django-polymorphic leaf when the model has
  `polymorphic_ctype`, else the model of the admin the object belongs to (the class itself, or its
  nearest registered ancestor for a multi-table child without an admin). `object_pk` is
  `str(pk)`. An object whose row is in the table of a multi-table descendant with an indexed admin
  (`Indexer.indexed_children`, deepest first) is stored there once: a save through a parent instance
  reads it as that child, and the parent's rebuild skips those pks. A model's rows hold its admins'
  index fields plus those of each multi-table ancestor with an admin.
- **Folding** (`fold()`, Python, both sides): NFKC; Arabic alef forms to ا, ى to ي, ة to ه, ؤ to
  و, ئ to ي, tatweel dropped, Persian kaf and yeh, Arabic-Indic and Persian digits to 0-9; NFKD and
  combining marks dropped; casefold; whitespace collapsed; a leading "ال" stripped from each word
  that keeps 2 letters.
- **Freshness.** `post_save` (one receiver, any sender, checked against the indexed models) upserts
  on commit and deletes rows of fields now empty; errors are logged, never raised into the save.
  `post_delete` (one receiver, any sender) deletes on commit the rows of the deleted object under its
  row target and every indexed model on the same concrete model; the pk is read in the receiver.
  It turns off Django's fast delete for every model. `post_migrate` replaces the model rows.
  `indexing_suspended()` (a `ContextVar`, nests) makes both receivers skip writes in its block.
  `rebuild_search_index` iterates each model's base manager in batches (one transaction each,
  progress per batch), then prunes rows of that model not written by the run. `search_index
  ensure` refreshes model rows and rebuilds models whose fingerprint (index fields, `LANGUAGES`,
  engine, `INDEX_FORMAT`, and the engine's `identity()`, the source and the indexed children when
  not empty) differs from
  `SearchIndexState`; models no longer indexed lose their rows.
- **Engines.** `ADMIN_API_SEARCH = {"DEFAULT_ENGINE": ..., "ENGINES": {name: {"BACKEND", "OPTIONS"}}}`
  merged over the `db` default. Interface `engines.base.SearchEngine`: `upsert(entries)`,
  `delete_rows(content_type, object_pk, fields)`, `replace_model_rows(rows)`,
  `prune(content_types, older_than)`, `search(query) -> list[Hit]`, flag `scope_pushdown`, and three
  hooks with no-op defaults: `prepare()` (create the index, apply its settings; both commands call it
  before their first write), `flush()` (wait for queued writes, raise on a failed one; called after
  the model rows are replaced and after each model's prune) and `identity() -> str` (names the stored
  index; a non-empty value joins the fingerprint, `""` keeps the `db` fingerprints of 0.1.0). `Hit`
  carries `content_type`, `object_pk`, `field`, `norm`, `engine_score` (0 to 1). One engine holds the rows; with an external engine the table stays empty.
- **Query.** The backend turns the tool's targets into scopes (the content types of the target's
  model and of each descendant sharing its pk, proxies with their own admin excepted, each content
  type given to its nearest searched target; the live search fields, code fields, the target queryset with `limit_choices_to`)
  and asks for `limit + 1` candidates (at least 2: enough to tell `unique` from `ambiguous`).
  Engines with `scope_pushdown` scope inside the query. The others get the post-filter path: pages
  of `5 x (limit + 1)` hits, kept when `get_queryset(request).filter(pk__in=...)` holds them, at
  most 3 pages. The core rescores each hit from `norm` with the tool's `match_text`; anything else
  is `fuzzy` at `0.6 x engine_score`. Labels stay `str(obj)` from the scoped queryset;
  stored `text` never leaves the server. Model labels are read live under the row's language.
- **`db` engine.** Table `admin_api_mcp_search_entry` (`kind`, `content_type`, `object_pk`, `field`,
  `language`, `text`, `norm`, `updated_at` moved only when `norm` changes, `indexed_at` moved on
  every write for prune), unique (`content_type`, `object_pk`, `field`, `language`), which also
  serves lookups by (`content_type`, `object_pk`). On Postgres the migration runs `CREATE EXTENSION IF NOT EXISTS
  pg_trgm` and a GIN `gin_trgm_ops` index on `norm` (skipped with a warning when the role may not
  create the extension). Upserts are `INSERT ... ON CONFLICT DO UPDATE` on Postgres and SQLite.
  Pass 1: `norm = q` or `LIKE '%q%'` (terms under 3 characters: exact and prefix), ranked in SQL by
  the match tiers, then `updated_at`, content type and pk. Pass 2 (Postgres with `pg_trgm`, only
  when pass 1 found fewer candidates than asked): `q <% norm` under
  `set_config('pg_trgm.word_similarity_threshold', 0.4, true)`, ordered by `word_similarity`.
  Scoping: per target `content_type IN (...) AND field IN (...) AND EXISTS (target queryset WHERE
  pk = CASE WHEN content_type IN (...) THEN object_pk::bigint END)`; the guard keeps the cast off
  rows of other models, the cast on the outer side keeps the inner pk index usable.
- **Meilisearch engine** (`engines/meilisearch.py`, extra `[meilisearch]`; `contrib/search/meili.py` is the one
  module that imports the SDK, on first use). One index `OPTIONS["INDEX"]` holds every row: document id the hex
  sha256 of (`content_type`, `object_pk`, `field`, `language`), `norm` searchable, `kind`,
  `content_type`, `field`, `object_key`, `indexed_at` filterable. `prepare()` creates the index with
  `primaryKey` `id` and applies those settings, once per process before the first read or write. Writes
  are queued tasks; `flush()` waits for the last one (`TIMEOUT_MS`) and raises on a failed document task
  since the previous flush. `scope_pushdown` is off: the core post-filters. `identity()` is `URL/INDEX`.
  Check `E005` (database tag): the server does not answer.
- **Database ctype.** pg_trgm splits words by the database `LC_CTYPE`; under `C` or `POSIX` Arabic
  words yield no trigrams. Check `admin_api_mcp_search.W001` (database tag) warns, `search_index
  ensure` exits non-zero.
- Not indexed: relation paths (`client__name`), rows changed by `QuerySet.update()`, bulk writes,
  `loaddata` and raw SQL until the next rebuild.
- Tests: `tests/test_search_fold.py`, `test_search_index.py`, `test_search_resolve.py`,
  `test_search_engines.py` (settings, an in-memory engine without `scope_pushdown`),
  `test_search_sources.py` (an in-memory source, the hidden-field drop, ownership, checks),
  `test_search_sources_haystack.py` (Whoosh in RAM; nox `tests_haystack`, CI job `haystack`),
  `test_search_sources_modelsearch.py` (nox `tests_modelsearch`, CI job `modelsearch`, SQLite FTS5),
  `test_search_sources_dsl.py` (a canned transport; nox `tests_dsl`, CI job `dsl` on Elasticsearch 9.5 and
  OpenSearch 3.10),
  `test_search_meilisearch.py` and `test_search_sources_meilisearch.py` (nox `tests_meilisearch`, CI job
  `meilisearch` on Meilisearch 1.60, the source's indexes written by django-meili),
  `test_search_postgres.py` (nox `tests_postgres`, CI job `postgres` on Postgres 17). The source sessions
  run under `tests/settings_sources.py`.

#### Sources

A search index the project already runs answers for some models, read only:
`ADMIN_API_SEARCH["SOURCES"] = {name: {"BACKEND", "OPTIONS", "MODELS"}}`. `MODELS` takes labels of indexed
admin models; a label in two sources is `ImproperlyConfigured`.

| Artifact | Model in a source | Every other indexed model |
|---|---|---|
| Which models it answers for | `SOURCES[name]["MODELS"]` | every indexed model not listed |
| Index schema, analyzers, connection | their library: Haystack `SearchIndex`, modelsearch `Indexed`, DSL `Document`, the Meilisearch index; `OPTIONS` names only an alias, backend or index | the ModelAdmin through `Indexer.index_fields`; the engine's `OPTIONS` |
| Signals, freshness, rebuild | their library (`rebuild_index`, `rebuild_modelsearch_index`, `search_index --rebuild`) | our `post_save` / `post_delete` receivers, `search_index ensure`, `rebuild_search_index` |
| Label rows (`kind="model"`) | our engine | our engine |
| Allowed fields, redaction, scoping, folding, ranking, `status` | the core (`resolve.py`, `backend.py`) | the core |
| Rebuild state | `SearchIndexState`; the fingerprint appends `name:BACKEND` | `SearchIndexState` |

- **Seam.** `sources.base.SearchSource(name, options, labels)`: `search(SourceQuery) -> [(model, pk)]`
  best first; `check()` (setup, every `check`); `check_server()` (calls its server; run by `check_engine`
  under the database tag and by `search_index ensure`). `SourceQuery` carries the stripped raw term (not
  folded), the source's models in the request, `limit` and `offset`. The source gets neither the
  queryset nor the allowed fields. `get_sources()` builds them once per process; `source_for(model)`
  finds the owner.
- **Ownership.** For an owned model `index_fields()` is empty (`ensure` prunes its object rows, label
  rows stay), `post_save` schedules nothing, and the fingerprint appends `name:BACKEND`: moving a model
  in or out of a source rebuilds or prunes it on the next `ensure`.
- **How a source answers** (`SearchEntityBackend.search_objects`): engine targets run the engine path;
  per source, pages of `5 x (limit + 1)` results, at most 3, `more` when the third was full. Per model
  one query, `get_queryset(request).filter(pk__in=...)`, reads the live values of the request's
  allowed search fields (relation paths included). A (pk, field) row is kept when `match_text`
  matches or `similarity()` (best `difflib` ratio over the first 64 words) reaches
  `source_similarity` 0.7. Kept rows score like engine hits (`fuzzy`: `0.6 x similarity`); engine
  candidates come first on a tie, a source's in pk order.
- **Redaction.** Their index holds what their schema says, not what the admin allows. The re-match
  reads only the fields `get_search_fields(request)` minus the `Redactor` allows: a pk found through a
  redacted field (similarity 0.14 for `TX-4471` against `Acme Trading`) or a stale value is dropped.
  Residual: a row found through a hidden field survives when an allowed field of the same object also
  matches; the output shows only what the allowed field supports.
- **Checks.** `check_sources` (every `check`): each source's `check()`, `E001` a `MODELS` entry that is
  not a model label, `W002` a label no MCP site indexes. `check_engine` (database tag): the engine's
  `check()` and each source's `check_server()`. `search_index ensure` stops on any engine message and
  on a source error.
- **Haystack** (`sources/haystack.py`, `HaystackSource`, `OPTIONS["USING"]`, default `"default"`). One
  query per page: `SearchQuerySet().using(USING).models(*models)` with an exact, `__startswith` and
  `__fuzzy` lookup on the document field (what the index template holds). Checks: `E002` (a `MODELS`
  label the connection has no `SearchIndex` for), `E003` (an unknown connection).
- **modelsearch** (`sources/modelsearch.py`, `ModelSearchSource`, `OPTIONS["BACKEND"]`): per model
  `autocomplete()`, `search()`, then `search(Fuzzy(...))` in a savepoint, skipped where the backend
  raises `NotImplementedError` or a database error (SQLite, MySQL, Postgres without `pg_trgm`). Check
  `E002`: a `MODELS` model modelsearch does not index.
- **DSL** (`sources/dsl.py`). `ElasticsearchDslSource` and `OpenSearchDslSource` share one code path
  over the library's `registries.registry`, imported on first use. Per model one request: `bool.should`
  of a lenient `multi_match` with `fuzziness: "AUTO"` and a lenient exact one, `_source` off, sliced by
  `offset` / `limit`, pks from `hit.meta.id`. On Elasticsearch 9.5 and OpenSearch 3.10 the fuzzy clause
  alone matches no number, date or boolean field. `OPTIONS["DOCUMENTS"]` picks among several
  Documents. Checks: `E002` (no single Document), `E003` (`DOCUMENTS` path), `E004` (`generate_id`).
- **Meilisearch** (`sources/meilisearch.py`, `MeilisearchSource`, extra `[meilisearch]`). One index per
  model (`OPTIONS["INDEXES"]`, default the class name), one `multi_search` per page with
  `attributesToRetrieve` the index's primary key, read as the pk (django-meili's default key `pk`).
  `check_server()`: `W003` (no answer), `E002` (no index), `E006` (the index does not display its key).
- **Check ids**, one meaning each: `E002` a `MODELS` label the source has no index for; `E003` an
  `OPTIONS` entry that names nothing (Haystack `USING`, DSL `DOCUMENTS`); `E004` a DSL Document with its
  own `generate_id`; `E005` the Meilisearch engine's server does not answer; `E006` a Meilisearch index
  hides its primary key; `W003` a Meilisearch source's server does not answer.

### 14.11 Per-user instructions (0.1.0)

- **Store.** `admin_api_mcp.McpUserInstructions`: `user` (one-to-one, CASCADE) and `instructions`
  (text). `admin_api_mcp` is in the default `AdminMcpSite.models` exclude and `McpUserInstructionsAdmin` has
  `api_enabled = False`: no generic tool lists or reads it. Only superusers view or edit
  rows (`has_*_permission`).
- **Instructions.** `get_instructions` runs one query for an authenticated user (none for
  anonymous) and appends `USER_INSTRUCTIONS_HEADING` and the text after `instructions`. A total
  over `instructions_max_length` (4,096), with or without a user row, is cut to that length,
  ending in `TRIMMED_NOTE`.
- The business wording is the site default; a developer user gets "model paths and field names
  are fine" in their own instructions.
- Tests: `tests/test_mcp_instructions.py`.

## 15. Nested admins (milestone 17, as built)

Goal: admins nested with django-subadmin (`SubAdmin` hung off a registered `RootSubAdmin`, any
depth) work in REST and MCP. All the work is in admin_api_mcp; django-subadmin is not modified and
not a dependency.

### 15.1 Addressing

One path drives every surface. The REST path minus the pks is the MCP `model`; the pks in order
are `parents`. Each child segment is the child's `model_name` (as subadmin's own URLs).

| | items of sale 7 of client 1 |
|---|---|
| HTML | `/admin/store/client/1/sales/7/salesitem/` |
| REST | `/api/v1/store/client/1/sales/7/salesitem/` (+ `schema/`, `actions/<name>/`, `<pk>/`, `<pk>/delete-preview/`, `<pk>/history/`) |
| MCP | `model="store.client/sales/salesitem"`, `parents=[1, 7]` |

`admin_api_mcp.nested.ModelPath` (`parse`, `label`, `child`, `url`, `url_template`). A nested
admin also registered top level (e.g. `Sales`) is listed twice: different admins, different
paths.

### 15.2 Layers

- **Core (`admin_api_mcp.nested`, generic).** `NestedAdapter` protocol: `get_children(admin)`,
  `is_child(admin)`, `segment(child)`, `init_args(child)`, `prepare_request(admin, request,
  parents)`. `AdminApiSite.nested_adapters` (default `[SubAdminAdapter]`).
  `AdminApiSite.get_api_children(admin) → {segment: api_admin}` (exposed only),
  `get_admin_chain(path) → [root, …, target]` or `None`, `prepare_nested_request(…)`.
- **API twins of nested admins.** `get_api_admin(child)` builds `(ApiAdminMixin, ChildCls)
  (*adapter.init_args(child))`, i.e. `(parent_model, api_parent)` for subadmin, cached per
  child instance. Children are always taken from the **API** parent's `subadmin_instances`, so
  the whole chain is API-aware (ancestor `get_object` goes through api twins and scoped
  `has_*_permission`).
- **subadmin adapter (`admin_api_mcp.contrib.subadmin`, duck-typed).** Children =
  `subadmin_instances`; `prepare_request` sets `request.subadmin =
  admin.get_subadmin_helper(request, parents)` (loads each ancestor via its admin's
  `get_object`, requires `has_view_or_change_permission(obj)` on each, checks the chain).
  `Http404` → `not_found`, `PermissionDenied` → `permission_denied`. With the helper set,
  subadmin itself filters the queryset, excludes the parent FK and sets it on save.
- **Services.** `get_model_admin(…, segments=, parents=)` resolves the chain, checks the parent
  count (`400 bad_parents`), prepares the request, then the usual view check + scope; it sets
  `request.admin_api_target` (`Target(api_site, path, parents, chain)`). Everything after that
  (changelist, schema, detail, writes, actions, delete) is unchanged.
- **REST.** One catch-all route after the flat ones, `<app>/<model>/<path:nested>/`, parsed by
  `views.nested.parse_nested` into `(segments, parents, kind, kwargs)` and dispatched to the
  normal view classes with `segments`/`parents`. Segments must look like a `model_name`; a pk
  of `actions` / a tail of `delete-preview` or `history` resolve as on flat models, so a child
  admin cannot be named `history`.
- **MCP.** Every model tool takes optional `parents`; `model` accepts a path. Hiding an admin
  (`api_enabled` / `mcp_enabled = False`, `is_exposed`) hides its descendants.

### 15.3 Discovery

- Registry / `list_models`: nested entries after a viewable parent (children of a model the
  user cannot view are not listed). REST: `path`, `nested_under` (the model of each parent pk),
  `url: null`, `url_template` (`/api/v1/store/client/{0}/sales/`). MCP: `model` = path,
  `nested_under`.
- `/schema/` / `describe_model`: `children: [{model, name, name_plural}]` (REST also
  `segment`); nested schemas carry `model.path` and `model.parents`.
- Detail: REST `children: {"sales": "/api/v1/store/client/1/sales/"}`; MCP `get_object`
  `children: {"sales": {"model": "store.client/sales", "parents": [1]}}`. Only children the
  user may view (scopes included). No counts (no extra queries). Not on write responses.

### 15.4 Permissions and scopes

Free from the design: ancestors are checked by subadmin through the API parents'
`has_view_or_change_permission`, which includes token scopes. A token therefore needs a view
scope on every ancestor (`store.client:view` + `store.sales:view` for `store.client/sales`).

### 15.5 Tests and versions

`tests/test_subadmin.py` (REST + MCP + permissions + scopes + 2 levels) on
`tests/subadmin_site.py`; `tests/test_nested.py` for path parsing (always runs).
django-subadmin is a dev dependency (5.2.x for Django 5.2, 6.1.x for Django ≥ 6.1, Python ≥
3.12); it has no Django 4.2 release, so the module skips there (`importorskip(…,
exc_type=ImportError)`). `noxfile.py` installs the matching subadmin per Django row.

HTML caveat (not an API issue): erp_framework's `EntityAdmin` and `SubAdminMixin` both set
`change_form_template`, `change_list_template` and `get_urls`; combining them in the HTML admin
needs care.

---

## 16. Custom views (milestone 18, as built)

Goal: custom admin pages (views added with `get_urls()`: statements, balances, "post this
invoice") reachable from REST and MCP, declared once on the ModelAdmin.

### 16.1 Declaration

`@admin_api_mcp.view(...)` on a ModelAdmin method attaches a `ViewSpec` (`admin_api_mcp.custom_views`).
The method holds the data part of the page; the HTML view calls it and renders, the API encodes
its return value with `encode_value` (models → `{pk, str}`, dates ISO, Decimals as strings).

- `detail=True` → `method(request, obj, **params)`; `False` → `method(request, **params)`.
- `params`: a `Form` class (bound to the query string / the JSON body translated with
  `field_post_values`, `cleaned_data` as kwargs, schema from `form_object_schema`) or a dict of
  JSON Schema properties + `required` (a small validator: types, `enum`, `minimum`/`maximum`,
  array items, `default`; `format` date/date-time/time are parsed; GET strings are coerced to
  the declared type; unknown keys are rejected). Errors: `400 invalid_params` with `fields`.
- `permissions` (default `["view"]`): like `@admin.action(permissions=…)`. `view` →
  `has_view_or_change_permission(request, obj)`, `add` → `has_add_permission(request)`,
  `change`/`delete` → `has_X_permission(request, obj)`, other → `has_<perm>_permission(request)`.
  For listing (`/schema/`, `list_models`) detail views are checked without an object.
- `writes` (default: `permissions` asks for more than `view`; `writes=True` with the default
  permissions means `["change"]`). Write views: POST only, `atomic()`, hidden on read-only MCP
  sites, `dry_run` in MCP.
- Token scopes: the built-in permissions of the view; a write view naming only custom permissions
  also needs `change`, so a view-only token never runs a write.
- Discovery walks the class MRO; an override without the decorator removes the view.
- `api_enabled=False` hides a view everywhere, `mcp_enabled=False` from MCP only,
  `AdminMcpSite.is_view_exposed(model_admin, spec)` site-wide.

### 16.2 Running

`services.run_view(model_admin, request, name, object_id=, data=)` (REST and MCP): resolve the
spec, load the object through `get_object` (so `get_api_queryset` and nested parents apply), check
permissions and scopes, then the dry run or the confirm token gate. `custom_views.run_view(model_admin,
request, spec, obj, data)` validates params and calls the method on a copy of the request with
in-memory message capture. `PermissionDenied` →
403, `ValidationError` → `400 validation_failed`, a returned `HttpResponse` → `400
view_not_supported` (and a write view is rolled back). Response:
`{"view", "pk" (detail), "result", "messages"?}`.

### 16.3 REST

`<model>views/<name>/` and `<model><pk>/views/<name>/`, before the nested catch-all;
`parse_nested` knows the same tails for nested admins. `/schema/` → `views: [{name, title,
description, detail, writes, permissions, params_schema, output_schema?, mcp_tool?, methods,
url}]` (`{pk}` in detail urls). Object detail → `views: {name: url}` for the detail views the
user may run on that object (skipped if the model has a field named `views`).

### 16.4 MCP: telling the LLM

A generic tool only works if the model knows what it can call, so discovery is layered:

1. **Server instructions** (sent at connect): custom views exist, where they are listed, and
   `run_view` runs them.
2. **`list_models`**: `views: [{name, description, detail, writes?, mcp_tool?}]` per model,
   so the LLM sees which models have views before choosing one.
3. **`describe_model`**: the full contract, `params_schema` per view (with `pk`: only the
   views allowed on that object).
4. **`get_object`**: `views: [names]` runnable on that object.
5. **`run_view(model, parents?, view, pk?, params, dry_run)`**: one generic tool, so the tool
   list stays the same size however many views there are. On read-only sites it stays (write
   views are hidden and refused).
6. **Promoted tools** (`mcp_tool="name"`): the view as its own tool, arguments flattened (`pk`
   for detail views, the params, `dry_run` for write views; params named `pk`/`dry_run` are
   refused at declaration). Listed per request: only for users (and token scopes) that may run
   the view. Top-level admins only (nested views go through `run_view`). Names must be unique
   per MCP site and not clash with the built-in tools: `ImproperlyConfigured` from
   `get_tools()`, reported at startup by system check `admin_api_mcp.E002`.

### 16.5 Tests

`tests/test_custom_views.py` (declaration, REST discovery/running/params/permissions/scopes,
nested routing, MCP discovery, `run_view`, dry run, promoted tools, permissions, clashes);
`tests/test_subadmin.py` (views on a nested admin, REST and MCP); the conformance scenario
calls a promoted tool and `run_view` (dry run) through the official client.
