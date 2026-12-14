# Security policy

## Supported versions

The latest release on [PyPI](https://pypi.org/project/django-admin-api-mcp/) receives security fixes.
A fix ships as a new release; older releases get no backports.

## Reporting a vulnerability

Report it privately through GitHub:
[Security, Report a vulnerability](https://github.com/RamezIssac/django-admin-api-mcp/security/advisories/new).
The report and the discussion stay private until a fix is released and the advisory is published.

Note: report through the private form and not in a public issue, pull request or discussion, because a public
report reaches every installation before the fix does.

A useful report holds:

- The version of `django-admin-api-mcp`, Django and Python.
- The surface: REST, MCP over HTTP, or MCP over stdio (`manage.py mcp_serve`).
- The settings involved (`AdminApiSite` and `AdminMcpSite` arguments, `require_dry_run`, token scopes).
- Steps or a test that reproduces it, and what an attacker gains.

The maintainer answers in the private advisory, agrees a fix and a disclosure date with the reporter, and credits
the reporter in the published advisory unless they ask otherwise.

## Scope

In scope: anything that lets a caller read or change more than the token's user may in the Django admin, bypasses
token scopes or the `confirm_token` gate, leaks a redacted field, or authenticates a request that should be
refused.

Behaviour the [threat model](docs/threat-model.md) lists as outside what the library enforces (for example an agent
following instructions planted in record text, within the permissions it holds) is a hardening request: open an
issue for it.
