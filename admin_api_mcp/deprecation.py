"""Renamed options: the old name keeps working with a warning until the release it is removed in.
The policy is in CONTRIBUTING.md, section "Deprecations"."""

import warnings


def renamed(old: str, new: str, removed_in: str) -> str:
    """The message for ``old`` renamed to ``new``, removed in release ``removed_in``."""
    return f"{old} is renamed {new} and stops working in {removed_in}."


def warn_renamed(old: str, new: str, removed_in: str) -> None:
    """Emit a ``DeprecationWarning`` for ``old`` renamed to ``new``, pointing at the caller of the deprecated API."""
    warnings.warn(renamed(old, new, removed_in), DeprecationWarning, stacklevel=3)
