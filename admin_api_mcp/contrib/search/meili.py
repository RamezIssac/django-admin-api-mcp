"""The Meilisearch SDK of the Meilisearch engine and source, installed by ``django-admin-api-mcp[meilisearch]``."""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured


def sdk():
    """The ``meilisearch`` package. ``ImproperlyConfigured`` names the extra when it is not installed."""
    try:
        import meilisearch
    except ImportError as error:
        raise ImproperlyConfigured(
            "The Meilisearch engine and source need the meilisearch SDK: "
            "pip install 'django-admin-api-mcp[meilisearch]'."
        ) from error
    return meilisearch


def client(options: dict) -> tuple:
    """``(URL, TIMEOUT_MS, Client)`` from ``options``: ``URL`` (default ``http://127.0.0.1:7700``), ``API_KEY`` and
    ``TIMEOUT_MS`` (default 60000), the client's HTTP timeout."""
    url, timeout_ms = options.get("URL", "http://127.0.0.1:7700").rstrip("/"), int(options.get("TIMEOUT_MS", 60000))
    return url, timeout_ms, sdk().Client(url, options.get("API_KEY"), timeout=timeout_ms / 1000)
