# How confirmation works

A write can be checked before it runs: a dry run for creates, updates and write views, a preview for
deletes and admin actions. With `require_dry_run` on the `AdminApiSite`, a write over REST or MCP also needs
the single-use `confirm_token` of that check. Both surfaces call the same service functions: the check, the
token and the errors are the same, and only the request differs. This page covers each step and what voids
a token. The design record is [DESIGN.md §14.7](DESIGN.md#147-write-safety-010a2).

## At a glance

| Operation | The check: REST / MCP | Without `require_dry_run` | With `require_dry_run` |
|---|---|---|---|
| Create, update | `?dry_run=1` on `POST`, `PATCH`, `PUT` / `create_object`, `update_object` with `dry_run=true` | The check validates and saves nothing; the write runs at once | The real write needs the `confirm_token` of a valid dry run of the same write |
| Write views | `POST …/views/<name>/?dry_run=1` / `run_view` or the view's tool with `dry_run=true` | The check verifies permissions and params; the view does not run | The real run needs the `confirm_token` of a valid dry run |
| Admin actions | The call without `"confirm": true` / without `confirm=true` | The check is a preview; `confirm` runs the action | The preview returns a `confirm_token`; the run also needs it |
| Delete | `GET <pk>/delete-preview/` or `DELETE <pk>/?dry_run=1` / `delete_object` without `confirm=true` | `DELETE <pk>/` and `confirm=true` delete at once | The preview returns a `confirm_token`; the delete also needs it |
| Reads | | No confirmation | No confirmation |

The token goes back in the `Confirm-Token` header on REST and in the `confirm_token` argument on MCP.

## Dry run of create and update

A dry run of a create or update (REST `?dry_run=1`, MCP `dry_run=true`):

1. Checks the permissions and token scopes, and loads the object through the admin's `get_queryset`
   (an update of a record the user cannot see answers 404).
2. Translates the JSON into change-form POST data, as for a real write.
3. Runs the admin's validation: its own `validate_changeform(request, obj, change)` when it defines one,
   else `get_form`, `_create_formsets`, `form.is_valid()` and the inline formsets.
4. Returns `{"dry_run": true, "valid": true, "note": …}`, or `{"dry_run": true, "valid": false, "errors": …}`
   with the same error fields as a failed write. REST answers it with status 200.

A dry run calls no `save_form`, `save_model`, `save_related`, `log_addition` or `log_change`, and no custom
`process_changeform`. The validation runs in a transaction that is always rolled back: rows a `clean()`
writes are undone and nothing is committed. Hooks see `request.is_dry_run = True`.
`object`, `totals` and values computed on save come with the real write.
`admin_api_mcp.writes.dry_run_changeform(model_admin, request, obj, change)` runs step 3 on a POST request
and returns the `writes.ChangeformResult`, invalid or not, without raising.

REST reads `?dry_run=1` or `?dry_run=true` as a dry run and `0`, `false` or no parameter as a real write. Any
other value answers 400 `invalid_arguments` and writes nothing.

Note: an admin with its own `process_changeform` defines `validate_changeform(request, obj, change)` too,
returning a `writes.ChangeformResult`, because a dry run runs that (or the default validation) and never
`process_changeform`.

A write view's dry run (`@admin_api_mcp.view(writes=True)`) loads its record, checks the view's permissions
and cleans the params; the view itself does not run. A read view with a dry run runs and changes nothing.

## The confirm token

`AdminApiSite(admin_site, require_dry_run=True)` turns the gate on for the REST API and for every
`AdminMcpSite` built on that site. A valid dry run, a delete preview or an action preview then returns a
`confirm_token`, and the real call must pass it back:

```text
POST /api/v1/store/client/?dry_run=1        {"name": "Zeta"}
  -> 200 {"dry_run": true, "valid": true, "confirm_token": "aBc…:1t2…", "note": "Valid. Nothing was saved. …"}
POST /api/v1/store/client/                  {"name": "Zeta"}
     Confirm-Token: aBc…:1t2…
  -> 201 {"pk": 41, "str": "Zeta", …}

create_object(model="store.client", data={"name": "Zeta"}, dry_run=true)
  -> {"dry_run": true, "valid": true, "confirm_token": "aBc…:1t2…", "note": "Valid. Nothing was saved. …"}
create_object(model="store.client", data={"name": "Zeta"}, confirm_token="aBc…:1t2…")
  -> {"object": {"id": 41, "label": "Zeta", …}}
```

The token is a signed random id. The server stores it in `McpConfirmation` with a SHA-256 fingerprint of
what it allows: the user, the API token, the operation, the model path and parents, the exact arguments
(`data`, `id`, `params`; for an update whether it is partial; for an action its name, `ids` or `all`, and
`filters`), and the state the write depends on. A delete's token also pins the deletion summary of its
preview. A token works on either surface: the token of an MCP dry run unlocks the same write over REST sent with
the same API token.

**What voids a token**

- It was already used. The real write spends it with one conditional `UPDATE`: a replay or a concurrent
  second call matches no row.
- It is older than `AdminApiSite.confirm_token_max_age` (900 seconds).
- The call differs from the dry run: another user or API token, another operation, model, parents, ID, or
  any change in `data` or `params`. A `PATCH` token does not unlock a `PUT`.
- The object's stored row changed since the dry run (every concrete field, read fresh from the database).
- The admin's `get_mcp_confirm_state(request, obj)` returns something else (see below).
- For an action: a record joined or left the selection between the preview and the run.
- For a delete: what it removes changed since the preview (a cascade row added or removed, a new
  protected object).
- It was issued by another `AdminApiSite` (the signature salt carries the site name), or it was altered.
  `AdminMcpSite`s built on the same `AdminApiSite` share its tokens.

**What does not void a token**

- A call that fails verification leaves the token unspent: a mismatched token can still be used for the
  write it was issued for.
- A write that fails (validation, a database error, a protected delete) rolls back in the same transaction as
  the token, which stays unspent.
- Inline rows are not part of the row state. Pin them with `get_mcp_confirm_state` when the write depends
  on them.
- An action's selected rows are not locked between the preview and the run.

**Errors.** 404 (no such record) and 403 (no permission) come first: the services load the object and check
the write's permissions and scopes before the token. Then 409 `dry_run_required` (no token) or 409
`invalid_confirm_token` (expired, used, forged, for another write, or the object changed). An invalid dry
run returns no token. The real write reads the object's row `FOR UPDATE`, spends the token and saves in
one transaction.

## Action preview

An action called without `confirm` runs nothing and returns what it would do (MCP keys shown; REST says
`pk` and `str` and adds no `note`):

```json
{"action": "mark_posted", "description": "Mark as posted", "count": 2,
 "objects": [{"id": 1, "label": "S-1"}, {"id": 2, "label": "S-2"}],
 "confirm_required": true, "note": "Nothing ran. Call again with confirm=true to run it."}
```

`objects` names the first 20 records of the selection; `more` counts the rest. `delete_selected` without
an API twin adds the admin's delete confirmation data as `preview`, with the fields of
[REST actions](rest-api.md#actions). With `require_dry_run` the preview carries a `confirm_token`
bound to the selection (the sorted IDs it holds, or `all` with its `filters`), and a run without it
answers 409 `dry_run_required`. REST sends the run as `{"pks": [...], "confirm": true}` with the token in
the `Confirm-Token` header.

## Delete preview

`delete_object` without `confirm=true` returns `{"deleted": false, "confirm_required": true, "preview": …}`
and deletes nothing. REST `GET <pk>/delete-preview/` (or `DELETE <pk>/?dry_run=1`) returns the same delete
confirmation data (cascades, protected objects) as its body. With `require_dry_run` both add a
`confirm_token` bound to the record, its row and that deletion summary, and a delete without it answers
409 `dry_run_required`:

```text
delete_object(model="store.client", id=41)
  -> {"deleted": false, "confirm_required": true, "preview": {…}, "confirm_token": "aBc…:1t2…", …}
delete_object(model="store.client", id=41, confirm=true, confirm_token="aBc…:1t2…")
  -> {"deleted": true, "object": {"id": 41, "label": "Zeta"}}

GET /api/v1/store/client/41/delete-preview/
  -> 200 {"object": {"pk": 41, "str": "Zeta"}, "to_delete": […], …, "confirm_token": "aBc…:1t2…"}
DELETE /api/v1/store/client/41/
     Confirm-Token: aBc…:1t2…
  -> 200 {"deleted": {"pk": 41, "str": "Zeta"}}
```

## REST and MCP

| | REST | MCP |
|---|---|---|
| Dry run of create, update | `?dry_run=1` on `POST`, `PATCH`, `PUT` | `dry_run=true` |
| Write views | `POST …/views/<name>/?dry_run=1` | `dry_run=true` |
| Admin actions | Preview unless `"confirm": true` in the body | Preview unless `confirm=true` |
| Delete | `GET <pk>/delete-preview/` or `DELETE <pk>/?dry_run=1` previews; `DELETE <pk>/` deletes | Preview unless `confirm=true` |
| `confirm_token` | Returned by the check; sent back in the `Confirm-Token` header | Returned by the check; sent back as `confirm_token` |
| Keys and notes | `pk` and `str`; a `note` on valid dry runs only | `id` and `label`; a `note` on every valid dry run and every preview |

## Settings

| Setting | Where | Default | Effect |
|---|---|---|---|
| `require_dry_run=True` | `AdminApiSite(admin_site, …)` | `False` | Token gate on creates, updates, write views, actions and deletes, over REST and MCP |
| `mcp_require_dry_run = True` / `False` | `ModelAdmin` | `None` (follow the site) | Turns the gate on or off for one admin, on both surfaces |
| `confirm_token_max_age` | `AdminApiSite` subclass | `900` | Seconds a token stays valid |
| `get_mcp_confirm_state(self, request, obj)` | `ModelAdmin` (`ApiAdminMixin`) | `None` | Extra state the token is bound to, such as the ID of a status log's last row; plain values; `obj` is `None` for a create |
| `read_only=True` | `AdminMcpSite(api_site, …)` | `False` | The write tools and write views are not listed, and refuse to run |

An admin that changes state stored outside its own row returns that state from `get_mcp_confirm_state`:

```python
class SalesAdmin(admin_api_mcp.ApiAdminMixin, admin.ModelAdmin):
    def get_mcp_confirm_state(self, request, obj):
        return None if obj is None else obj.status_log.order_by("-pk").values_list("pk", flat=True).first()
```
