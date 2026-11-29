# Smoke test: admin_api_mcp over django-erp-framework

End-to-end check against the admins of [django-erp-framework](https://github.com/RamezIssac/django-erp-framework):
its `tests/api_tests` app on the `develop` branch (`Order` under `TransactionAdmin` with an
`OrderLine` inline, plus `Customer` and `Item`). It uses a token, then calls registry, schema,
create with inline rows, search, detail, PATCH (update + delete a row), delete-preview, and
delete. A second test runs the same flow through MCP (`erp_mcp_site`) with the official MCP
client: describe, dry run (nothing left behind), create, inline delete, search, delete preview and
confirmed delete.

Run it from this folder, with a checkout of django-erp-framework (`develop`) next to this repo:

```bash
uv venv /tmp/erp-venv && source /tmp/erp-venv/bin/activate
uv pip install -e ../.. -e ../../../django-erp-framework crispy_bootstrap4
PYTHONPATH=.:../../../django-erp-framework/tests DJANGO_SETTINGS_MODULE=smoke_settings python -m django test smoke_tests
```

Each request and response is printed.

The framework's `develop` branch still imports `admin_api`, the package name before 0.1.0a4, and this example fails at import until it moves to `admin_api_mcp`.
