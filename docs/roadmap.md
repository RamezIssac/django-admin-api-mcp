# Roadmap

Candidates for the work ahead, with no dates. Each one starts as a decision in [DESIGN.md](DESIGN.md)
before it is built.

## Tests and stress tests

- **Load.** Concurrent REST and MCP clients against one site, with response times and query counts per tool.
- **Large tables.** Changelists, `resolve_entities` and the search index on tables with millions of rows.
- **Concurrency.** Two writers on one document: confirm tokens, inline formsets and the search index under
  parallel saves.
- **Postgres.** The full suite on Postgres, beyond today's search-index job.

## Agent output

- **TOON for MCP list results.** [TOON](https://github.com/toon-format/toon) (Token-Oriented Object Notation)
  as an optional shape for `list_objects` and other tabular results, next to today's columnar JSON.
- **Agent-ergonomics review.** Check every tool against agent-ergonomics ideas: a small default output,
  hints that name the next tool to call, and structured errors that say how to recover.
- **Per-label token settings.** Different site settings per use case (read-only, tool set, instructions),
  chosen by a label on the API token.
- **Small-model benchmarks.** Publish tool-routing results for small models: which tool they pick for a
  question, and how often they pick right.
- **MCP resources and prompts.** Model schemas as MCP resources and common tasks as MCP prompts.

## REST and admin

- **OpenAPI export.** An OpenAPI document generated from the `/schema/` endpoints.
- **Reports.** django-slick-reporting reports at `/api/v1/reports/<slug>/` and a `run_report` tool.
- **Packaged OAuth authenticator.** Today it is the project-side class in [oauth.md](oauth.md).
- **Writes.** Generic inlines on writes; `list_editable` bulk edit.
- **Async views.**
- **htmx admin companion.** An htmx-based admin that reuses the same Python layer as REST and MCP.
