"""The ``ADMIN_API_SEARCH`` setting, merged over the defaults, the configured engine and sources."""

from __future__ import annotations

from functools import cache

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver
from django.utils.module_loading import import_string

DB_ENGINE = "admin_api_mcp.contrib.search.engines.db.DatabaseEngine"
DEFAULTS = {
    "DEFAULT_ENGINE": "db",
    "ENGINES": {"db": {"BACKEND": DB_ENGINE}},
    "SOURCES": {},
}


def search_settings() -> dict:
    """``ADMIN_API_SEARCH`` merged over :data:`DEFAULTS`."""
    user = getattr(settings, "ADMIN_API_SEARCH", None) or {}
    return {
        "DEFAULT_ENGINE": user.get("DEFAULT_ENGINE", DEFAULTS["DEFAULT_ENGINE"]),
        "ENGINES": {**DEFAULTS["ENGINES"], **user.get("ENGINES", {})},
        "SOURCES": user.get("SOURCES", DEFAULTS["SOURCES"]),
    }


@cache
def get_engine():
    """The engine named by ``DEFAULT_ENGINE``, built once per process."""
    conf = search_settings()
    name = conf["DEFAULT_ENGINE"]
    spec = conf["ENGINES"].get(name)
    if not spec or not spec.get("BACKEND"):
        raise ImproperlyConfigured(f"ADMIN_API_SEARCH: no engine {name!r} with a BACKEND in ENGINES.")
    return import_string(spec["BACKEND"])(name, spec.get("OPTIONS"))


@cache
def get_sources() -> list:
    """The ``SOURCES``, built once per process. A model label in two sources is an error."""
    sources, owner = [], {}
    for name, spec in search_settings()["SOURCES"].items():
        if not spec.get("BACKEND"):
            raise ImproperlyConfigured(f"ADMIN_API_SEARCH: source {name!r} has no BACKEND.")
        labels = tuple(spec.get("MODELS", ()))
        for label in labels:
            if owner.setdefault(label, name) != name:
                raise ImproperlyConfigured(f"ADMIN_API_SEARCH: {label!r} is in sources {owner[label]!r} and {name!r}.")
        sources.append(import_string(spec["BACKEND"])(name, spec.get("OPTIONS"), labels))
    return sources


def source_for(model):
    """The source whose ``MODELS`` name ``model``, else ``None`` (the engine holds its rows)."""
    label = model._meta.label_lower if model is not None else None
    return next((source for source in get_sources() if label in source.labels), None)


@receiver(setting_changed)
def _reset(setting, **kwargs):
    """Rebuild the engine and the sources when ``ADMIN_API_SEARCH`` changes (tests)."""
    if setting == "ADMIN_API_SEARCH":
        get_engine.cache_clear()
        get_sources.cache_clear()
