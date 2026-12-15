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
    """``(URL, Client)`` for ``options["URL"]`` (default ``http://127.0.0.1:7700``) and ``options["API_KEY"]``."""
    url = options.get("URL", "http://127.0.0.1:7700").rstrip("/")
    return url, sdk().Client(url, options.get("API_KEY"))
