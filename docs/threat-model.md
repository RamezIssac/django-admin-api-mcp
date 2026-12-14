# Threat model

What the library enforces when an AI agent works on the Django admin through REST or MCP, and what it leaves
to the deployment. The controls themselves are documented where they live: the
[README security model](../README.md#security-model), [how confirmation works](confirmation.md),
[token scopes](connect-claude-code.md#create-tokens) and [sensitive fields](rest-api.md#sensitive-fields).
Report a vulnerability as described in [SECURITY.md](../SECURITY.md).

## Actors and trust

| Actor | Trusted for | Controls |
|---|---|---|
| The developer of the Django project | Admin code, permissions, `get_queryset`, the site's `instructions`, `get_mcp_description`, custom views | Everything the library enforces is the admin's own rules |
| A superuser | `McpUserInstructions` rows, which are added to another user's server instructions | The admin for these rows answers to superusers only and has `api_enabled = False` (`admin_api_mcp/admin.py`) |
| The token's user | What the Django admin lets them see and change | Every call runs as this user, through `has_*_permission()` and the admin queryset |
| The agent (MCP client or script holding a token) | Nothing beyond the token | Token scopes, `AdminMcpSite(read_only=True)`, `require_dry_run`, redaction, audit |
| Any user who can write a field | Nothing | Their text reaches the agent as data in tool results (see below) |

## Prompt injection

Tool results carry record values verbatim: names, notes, descriptions, uploaded file names, values of custom
views. Any user who can write such a field can plant text that reads like an instruction, and the agent reads it
in the same context as the user's request. The library returns these values as JSON data and does not filter or
mark the text inside them.

The library does not decide whether the agent obeys such text. It bounds what an agent that does obey can do:

- **Permissions.** The agent acts as the token's user, through the admin's `has_*_permission()` and
  `get_queryset`. It cannot read or write what that user cannot in the HTML admin.
- **Scopes.** A token scoped to `store.*:view` cannot write, whatever the agent is told (see
  [What token scopes cover](#what-token-scopes-cover)).
- **Read-only server.** `AdminMcpSite(api_site, read_only=True)` leaves the write tools and write views out of
  `tools/list` and refuses them if called.
- **Redaction.** Sensitive fields (`password`, `secret`, `token`, `api_key` and similar) come back as
  `"[redacted]"` on both surfaces, and cannot be filtered or sorted on. An injected request for them returns the
  placeholder.
- **Validation.** Every write runs the admin's form, inline formsets and `clean()`.
- **Audit.** API writes and deletes record a LogEntry marked with the channel and token prefix
  ("Via MCP, token 1a2b3c4d."), and every REST request and tool call logs one INFO record to `admin_api_mcp.audit`.

Trusted text reaches the agent only through the site's `instructions`, `get_mcp_description` of each admin, and
`McpUserInstructions`. All three are written by the developer or a superuser.

Outside the library: what the agent does with data once it has it. An agent with other tools in the same session
(web access, other MCP servers, a shell) can send what it read elsewhere. Approval of each tool call is the MCP
client's setting.

Note: give an agent that reads text written by others a token scoped to `view` or a `read_only=True` site, and
turn on the client's per-call approval for write tools, because the confirm token alone does not involve a human
(next section).

## What a confirm token proves

With `AdminApiSite(admin_site, require_dry_run=True)` a write needs the `confirm_token` of a valid dry run or
preview ([how confirmation works](confirmation.md)). A token that the real write accepts proves:

- A dry run or preview of **this exact write** passed: the same operation, model, parents, ID, `data`, `params`,
  partial or full update, action name and selection.
- It was made by **the same user and the same API token**. A token issued to another API token is refused.
- The record's **stored row has not changed** since, nor the value of the admin's `get_mcp_confirm_state`.
- It is **younger than `confirm_token_max_age`** (900 seconds by default), **unspent**, and issued by **the same
  `AdminApiSite`** (the signing salt carries the site name).

It does not prove:

- **That a human saw or approved the write.** The agent receives the token from its own dry run and can spend it
  in the next call. The gate makes the agent validate the exact write first; human approval is the MCP client's
  job.
- That inline rows are unchanged, unless the admin pins them in `get_mcp_confirm_state`.
- That an action's selected rows stay as they were between preview and run: they are not locked.

The token is bound to the API token, not to the surface. Whoever holds the same API token can spend it over REST
or MCP. Session-authenticated REST requests carry no API token; their confirm tokens are bound to the user alone.

## What token scopes cover

A scope is `<app_label>.<model_name>:<view|add|change|delete>`, with `*` in any part
([syntax](connect-claude-code.md#create-tokens)). Scopes cover:

- The four model operations, on REST and MCP, checked in `has_*_permission()` of `ApiAdminMixin` and again in
  the services (`admin_api_mcp/services.py`).
- Inline formsets, through scoped inline classes. An auto-created many-to-many inline follows its parent model.
- Admin actions and custom views: the operations they declare, plus `change` for a write that declares none of
  `add`, `change` or `delete` (`scopes.required_ops`).
- What the agent is shown: `list_models`, `describe_model`, autocomplete, the search index and
  `openapi.json` follow the token's scopes.

Rules:

- A scope only narrows. The user's admin permissions stay the ceiling, and no scope adds a permission.
- `change` implies `view`, as in Django.
- A token with no scopes has its user's full permissions.
- A stored scope that does not parse grants nothing.
- Requests without an API token have no scopes: session-authenticated REST and `manage.py mcp_serve --user`
  (refused unless `DEBUG=True`).

Scopes do not cover which rows (the admin's `get_queryset`), which fields (the admin's fieldsets,
`api_detail_fields` and redaction), or URLs outside the API.
With OAuth in front of the MCP endpoint, the token's scopes are whatever the project's authenticator sets on
`request.api_token`; the example in the [OAuth guide](oauth.md) refuses a token with no scopes.

## Authentication

- REST takes the admin session (with CSRF on unsafe methods) or `Authorization: Bearer aapi_…`. A request that
  sends a bearer token is never authenticated by the session: an invalid, revoked or expired token answers 401.
- MCP over HTTP takes bearer tokens only. A browser `Origin` must be the request's own host or in
  `CSRF_TRUSTED_ORIGINS`; requests without an `Origin` header (non-browser clients) pass.
- Only `sha256` of the token secret is stored, compared in constant time. The raw token is shown once.
- `ADMIN_API_MCP_ENABLED = False` turns both MCP transports off.
