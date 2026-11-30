"""Field names the API redacts in every output (detail, list, inline rows, totals, write results).

The rules (settings list, per-admin include and exclude) are in the README's Security section.
"""

from __future__ import annotations

from django.conf import settings

DEFAULT_SENSITIVE_FIELDS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "access_key",
    "credential",
    "credentials",
)
REDACTED = "[redacted]"


def _names(model_admin, name: str, request) -> frozenset:
    """The admin's ``get_api_<name>(request)``, else its ``api_<name>`` (always without a request)."""
    getter = getattr(model_admin, f"get_api_{name}", None) if request is not None else None
    names = getter(request) if getter else getattr(model_admin, f"api_{name}", None)
    return frozenset(names or ())


class Redactor:
    """``redactor(name)``: is the output key ``name`` of ``model_admin`` sensitive for ``request``?"""

    def __init__(self, model_admin, request):
        self.include = _names(model_admin, "sensitive_fields", request)
        self.exclude = _names(model_admin, "sensitive_exclude", request)
        patterns = getattr(settings, "ADMIN_API_SENSITIVE_FIELDS", DEFAULT_SENSITIVE_FIELDS)
        self.patterns = tuple(f"_{p.lower()}_" for p in patterns)

    def __call__(self, name) -> bool:
        # a pattern matches whole "_"-separated parts: "token" covers "access_token", not "tokens"
        if not isinstance(name, str) or name in self.exclude:
            return False
        return name in self.include or any(p in f"_{name.lower()}_" for p in self.patterns)

    def on_path(self, path: str) -> bool:
        """True when a ``__``-separated part of the lookup or ORM path ``path`` is sensitive."""
        return any(self(part) for part in path.split("__"))

    def redact(self, value):
        """``value`` with the value of each sensitive dict key replaced by :data:`REDACTED`, at every
        nesting level of dicts and lists (JSON values)."""
        if isinstance(value, dict):
            return {key: REDACTED if self(key) else self.redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        return value

    def holds_placeholder(self, value, key=None) -> bool:
        """True when ``value`` (under ``key``) sends :data:`REDACTED` back as the value of a sensitive
        key, at any nesting level."""
        if isinstance(value, dict):
            return any(self.holds_placeholder(item, name) for name, item in value.items())
        if isinstance(value, list):
            return any(self.holds_placeholder(item) for item in value)
        return value == REDACTED and self(key)
