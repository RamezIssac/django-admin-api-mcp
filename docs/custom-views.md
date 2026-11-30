# Custom views (custom admin pages)

A custom admin page (a statement, a stock balance, "post this invoice") is usually a view added
with `get_urls()` that computes data and renders a template. Move the computing part into a
method decorated with `@admin_api_mcp.view`. The HTML view keeps calling it, and the REST API and
MCP expose it with the same permissions:

```python
class StatementForm(forms.Form):
    date_from = forms.DateField(required=False)
    date_to = forms.DateField(required=False)


class ClientAdmin(admin.ModelAdmin):
    @admin_api_mcp.view(detail=True, params=StatementForm, mcp_tool="client_statement")
    def statement(self, request, obj, date_from=None, date_to=None):
        """Account statement of one client between two dates."""   # the description for the LLM
        return {"opening": ..., "lines": [...], "closing": ...}     # JSON-able; models/dates/Decimals encoded

    @admin_api_mcp.view(detail=True, permissions=["change"], params={"note": {"type": "string"}})
    def post(self, request, obj, note=""):
        """Post a draft invoice."""
        ...
        self.message_user(request, "Posted.")                       # returned under "messages"
        return {"status": obj.status}

    def get_urls(self):                                            # the HTML page, unchanged
        return [path("<pk>/statement/", self.admin_site.admin_view(self.statement_page))] + super().get_urls()

    def statement_page(self, request, pk):
        obj = self.get_object(request, pk)
        form = StatementForm(request.GET)
        form.is_valid()
        context = {**self.admin_site.each_context(request), **self.statement(request, obj, **form.cleaned_data)}
        return TemplateResponse(request, "admin/client_statement.html", context)
```

| Option | |
|---|---|
| `detail` | `True`: `method(request, obj, **params)`, at `<pk>/views/<name>/`. `False` (default): `method(request, **params)`, at `views/<name>/` |
| `params` | a `Form` class (validated; `cleaned_data` passed as arguments; JSON Schema generated from it) or a dict of JSON Schema properties (+ `required=[...]`; `format: date / date-time / time` arrive parsed) |
| `permissions` | like `@admin.action(permissions=...)`: every `has_<perm>_permission` must pass (`view` = view or change). Default `["view"]` |
| `writes` | default: `True` when `permissions` asks for more than `view`. Write views are POST only, run in a transaction, need a write token scope, are hidden from read-only MCP sites and support a dry run, MCP `dry_run=true` or REST `POST ?dry_run=1` (permissions and params checked, the view not called). Read views take GET (query string) or POST (JSON body) |
| `name`, `title`, `description` | default: method name, derived title, docstring |
| `mcp_tool="name"` | also publish the view as its own MCP tool (top-level admins) |
| `api_enabled=False` / `mcp_enabled=False` | hide from both / from MCP only |

The response is `{"view", "pk" (detail), "result", "messages"}`. Errors use the usual envelope:
`400 invalid_params` (with `fields`), `ValidationError` → `400 validation_failed`,
`PermissionDenied` → `403`, a returned `HttpResponse` → `400 view_not_supported` (rolled back).

**How an agent finds them.** The MCP server instructions mention custom views; `list_models`
lists each model's views (name, description, `detail`, `writes`); `describe_model` gives each
view's `params_schema`; `get_object` names the views of that object; `run_view(model, view, id?,
params, dry_run)` runs any of them. Views the agent uses often can also be published as their own
tool with `mcp_tool=` (typed arguments, listed in `tools/list` only for users who may run them).
REST clients get the same from `/schema/` (`views`, with `url` and `methods`) and object
details (`views: {name: url}`). `AdminMcpSite.is_view_exposed(model_admin, spec)` filters views
site-wide.

Design: [DESIGN.md §16](DESIGN.md#16-custom-views-milestone-18-as-built).
