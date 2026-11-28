# Nested admins (django-subadmin)

Admins nested with [django-subadmin](https://github.com/inueni/django-subadmin) work in the REST
API and in MCP with no configuration. The address follows the admin URL:

| | items of sale 7 of client 1 |
|---|---|
| HTML admin | `/admin/store/client/1/sales/7/salesitem/` |
| REST | `/api/v1/store/client/1/sales/7/salesitem/` (+ `schema/`, `actions/<name>/`, `views/<name>/`, `<pk>/`, `<pk>/delete-preview/`, `<pk>/history/`, `<pk>/views/<name>/`) |
| MCP | `model="store.client/sales/salesitem"`, `parents=[1, 7]` |

Lists are scoped to the parent, the parent FK is set on create (and is not accepted in payloads),
and every ancestor must be viewable by the user (and by the token's scopes). The registry /
`list_models` list nested admins with `nested_under`; object details and `/schema/` /
`describe_model` link to `children`. `api_enabled = False` / `mcp_enabled = False` on a
`SubAdmin` hides it and everything nested under it. Other nesting libraries can plug in with a
`NestedAdapter` (`admin_api_mcp.nested`).

Design: [DESIGN.md §15](DESIGN.md#15-nested-admins-milestone-17-as-built).
