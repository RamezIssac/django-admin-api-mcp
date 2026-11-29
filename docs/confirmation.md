# How confirmation works

A write can be checked before it runs: a dry run for creates, updates and write views, a preview for
deletes and admin actions. With `require_dry_run`, an MCP write or delete also needs the single-use
`confirm_token` of that check. This page covers each step, what voids a token, and how REST differs from MCP. The design
record is [DESIGN.md §14.7](DESIGN.md#147-write-safety-010a2).

## At a glance

| Operation | Without `require_dry_run` | With `require_dry_run` (MCP) |
|---|---|---|
| `create_object`, `update_object` | `dry_run=true` validates and saves nothing; without it the write runs at once | The real write needs the `confirm_token` of a valid dry run of the same write |
| `run_view` and view tools of a write view | `dry_run=true` checks permissions and params; the view does not run | The real run needs the `confirm_token` of a valid dry run |
| `run_action` | A preview unless `confirm=true` | The preview returns a `confirm_token`; `confirm=true` also needs it |
| `delete_object` | A preview unless `confirm=true` | The preview returns a `confirm_token`; `confirm=true` also needs it |
| Read tools | No confirmation | No confirmation |

## Dry run of create and update

`create_object` and `update_object` with `dry_run=true`:

1. Check the permissions and token scopes, and load the object through the admin's `get_queryset`
   (an update of a record the user cannot see answers 404).
2. Translate the JSON into change-form POST data, as for a real write.
3. Run the admin's validation: its own `validate_changeform(request, obj, change)` when it defines one,
   else `get_form`, `_create_formsets`, `form.is_valid()` and the inline formsets.
4. Return `{"dry_run": true, "valid": true, "note": …}`, or `{"dry_run": true, "valid": false, "errors": …}`
   with the same error fields as a failed write.

A dry run calls no `save_form`, `save_model`, `save_related`, `log_addition` or `log_change`, and no custom
`process_changeform`. The validation runs in a transaction that is always rolled back: rows a `clean()`
writes are undone and nothing is committed. Hooks see `request.is_dry_run = True`.
`object`, `totals` and values computed on save come with the real write.

Note: an admin with its own `process_changeform` defines `validate_changeform(request, obj, change)` too,
returning a `writes.ChangeformResult`, because a dry run runs that (or the default validation) and never
`process_changeform`.

A write view's dry run (`@admin_api_mcp.view(writes=True)`) loads its record, checks the view's permissions
and cleans the params; the view itself does not run. A read view with `dry_run=true` runs and changes
nothing.

## The confirm token

`AdminMcpSite(api_site, require_dry_run=True)` turns the gate on. A valid dry run, or an action preview,
then returns a `confirm_token`, and the real call must pass it back:

```text
create_object(model="store.client", data={"name": "Zeta"}, dry_run=true)
  -> {"dry_run": true, "valid": true, "confirm_token": "aBc…:1t2…", "note": "Valid. Nothing was saved. …"}
create_object(model="store.client", data={"name": "Zeta"}, confirm_token="aBc…:1t2…")
  -> {"object": {"id": 41, "label": "Zeta", …}}
```

The token is a signed random id. The server stores it in `McpConfirmation` with a SHA-256 fingerprint of
what it allows: the user, the API token, the operation, the model path and parents, the exact arguments
(`data`, `id`, `params`; for an action its name, `ids` or `all`, and `filters`), and the state the write
depends on. A delete's token also pins the deletion summary of its preview.

**What voids a token**

- It was already used. The real write spends it with one conditional `UPDATE`: a replay or a concurrent
  second call matches no row.
- It is older than `AdminMcpSite.confirm_token_max_age` (900 seconds).
- The call differs from the dry run: another user or API token, another tool, model, parents, ID, or any
  change in `data` or `params`.
- The object's stored row changed since the dry run (every concrete field, read fresh from the database).
- The admin's `get_mcp_confirm_state(request, obj)` returns something else (see below).
- For an action: a record joined or left the selection between the preview and the run.
- For a delete: what it removes changed since the preview (a cascade row added or removed, a new
  protected object).
- It was issued by another `AdminMcpSite` (the signature salt carries the site name), or it was altered.

**What does not void a token**

- A call that fails verification leaves the token unspent: a mismatched token can still be used for the
  write it was issued for.
- A write that fails (validation, a database error, a protected delete) rolls back in the same transaction as
  the token, which stays unspent.
- Inline rows are not part of the row state. Pin them with `get_mcp_confirm_state` when the write depends
  on them.
- An action's selected rows are not locked between the preview and the run.

**Errors.** 404 (no such record) and 403 (no permission) come first: the handlers load the object and check
the write's permissions and scopes before the token. Then 409 `dry_run_required` (no token) or 409
`invalid_confirm_token` (expired, used, forged, for another write, or the object changed). An invalid dry
run returns no token. The real write reads the object's row `FOR UPDATE`, spends the token and saves in
one transaction.

## Action preview

`run_action` without `confirm=true` runs nothing and returns what the action would do:

```json
{"action": "mark_posted", "description": "Mark as posted", "count": 2,
 "objects": [{"id": 1, "label": "S-1"}, {"id": 2, "label": "S-2"}],
 "confirm_required": true, "note": "Nothing ran. Call again with confirm=true to run it."}
```

`objects` names the first 20 records of the selection; `more` counts the rest. `delete_selected` without
an API twin adds the admin's delete confirmation data as `preview`, with the fields of
[REST actions](rest-api.md#actions). With `require_dry_run` the preview carries a `confirm_token`
bound to the selection (the sorted IDs it holds, or `all` with its `filters`), and `confirm=true` without
it answers 409 `dry_run_required`.

`delete_object` without `confirm=true` returns `{"deleted": false, "confirm_required": true, "preview": …}`
with the same delete confirmation data (cascades, protected objects) and deletes nothing. With
`require_dry_run` it adds a `confirm_token` bound to the record, its row and that deletion summary, and
`confirm=true` without it answers 409 `dry_run_required`:

```text
delete_object(model="store.client", id=41)
  -> {"deleted": false, "confirm_required": true, "preview": {…}, "confirm_token": "aBc…:1t2…", …}
delete_object(model="store.client", id=41, confirm=true, confirm_token="aBc…:1t2…")
  -> {"deleted": true, "object": {"id": 41, "label": "Zeta"}}
```

## REST and MCP

| | REST | MCP |
|---|---|---|
| Create, update | Writes at once; no dry run | `dry_run=true`; optional token gate |
| Write views | Run at once | `dry_run=true`; optional token gate |
| Admin actions | Preview unless `"confirm": true` ([REST actions](rest-api.md#actions)) | Preview unless `confirm=true`; optional token gate |
| Delete | `DELETE` deletes at once; `GET <pk>/delete-preview/` is a separate call | Preview unless `confirm=true`; optional token gate |
| `confirm_token` | Never issued | Issued with `require_dry_run` |

## Settings

| Setting | Where | Default | Effect |
|---|---|---|---|
| `require_dry_run=True` | `AdminMcpSite(api_site, …)` | `False` | Token gate on creates, updates, write views, actions and deletes |
| `mcp_require_dry_run = True` / `False` | `ModelAdmin` | `None` (follow the site) | Turns the gate on or off for one admin |
| `confirm_token_max_age` | `AdminMcpSite` subclass | `900` | Seconds a token stays valid |
| `get_mcp_confirm_state(self, request, obj)` | `ModelAdmin` (`ApiAdminMixin`) | `None` | Extra state the token is bound to, such as the ID of a status log's last row; plain values; `obj` is `None` for a create |
| `read_only=True` | `AdminMcpSite(api_site, …)` | `False` | The write tools and write views are not listed, and refuse to run |

An admin that changes state stored outside its own row returns that state from `get_mcp_confirm_state`:

```python
class SalesAdmin(admin_api_mcp.ApiAdminMixin, admin.ModelAdmin):
    def get_mcp_confirm_state(self, request, obj):
        return None if obj is None else obj.status_log.order_by("-pk").values_list("pk", flat=True).first()
```
