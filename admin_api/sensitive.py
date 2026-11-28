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
    getter = getattr(model_admin, f"get_api_{name}", None)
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

    def redact(self, values: dict) -> dict:
        """``values`` with the value of each sensitive key replaced by :data:`REDACTED`."""
        return {key: REDACTED if self(key) else value for key, value in values.items()}
