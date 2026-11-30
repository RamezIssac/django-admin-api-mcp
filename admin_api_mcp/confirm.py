"""Confirm tokens for ``AdminApiSite(require_dry_run=True)``, used by REST and MCP through the services.

A token is a signed random ``jti`` stored in :class:`admin_api_mcp.models.McpConfirmation` with a SHA-256
fingerprint of the user, API token, operation, arguments and stored state of the write it allows.
The real write spends it in one conditional UPDATE: once, while that state is unchanged.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta

from django.core import signing
from django.db import router
from django.utils import timezone

from .errors import ApiError


class DryRunRequired(ApiError):
    """A gated write was called without a confirm token."""

    status = 409
    code = "dry_run_required"


class InvalidConfirmToken(ApiError):
    """The confirm token is expired, used, forged, or for another write or state."""

    status = 409
    code = "invalid_confirm_token"


def object_state(obj, *, lock: bool = False) -> dict | None:
    """The stored row of ``obj`` (all concrete fields, read fresh from the database), or ``None``.
    ``lock`` selects it FOR UPDATE (inside the caller's transaction)."""
    if obj is None:
        return None
    model = type(obj)
    rows = model._base_manager.using(router.db_for_write(model)).filter(pk=obj.pk)
    return (rows.select_for_update() if lock else rows).values().first()


def write_state(model_admin, request, obj, *, lock: bool = False) -> dict:
    """What a confirm token pins: the object's stored row and the admin's extra state, such as
    the last row of a log the write appends to (``get_mcp_confirm_state``)."""
    return {"row": object_state(obj, lock=lock), "extra": model_admin.get_mcp_confirm_state(request, obj)}


def fingerprint(request, operation: str, scope: dict, state) -> str:
    """SHA-256 of who writes (user, API token), the operation, its ``scope`` and the ``state`` it depends on."""
    token = getattr(request, "api_token", None)
    body = [request.user.pk, getattr(token, "pk", None), operation, scope, state]
    encode = lambda v: bytes(v).hex() if isinstance(v, (bytes, memoryview)) else str(v)
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=encode).encode()).hexdigest()


def _model():
    """The confirmation model (imported late: this module loads before the app registry)."""
    from .models import McpConfirmation

    return McpConfirmation


def issue(api_site, request, operation: str, scope: dict, state) -> str:
    """A new token for this write on ``api_site``; expired rows are deleted on the way."""
    model, now = _model(), timezone.now()
    model.objects.filter(expires_at__lt=now).delete()
    jti = secrets.token_urlsafe(32)
    expires_at = now + timedelta(seconds=max(api_site.confirm_token_max_age, 0))
    model.objects.create(jti=jti, fingerprint=fingerprint(request, operation, scope, state), expires_at=expires_at)
    return signing.TimestampSigner(salt=api_site.confirm_salt).sign(jti)


def verify(api_site, token, request, operation: str, scope: dict, state) -> None:
    """Spend ``token`` for this write or raise. A token that does not match is left unspent."""
    try:
        jti = signing.TimestampSigner(salt=api_site.confirm_salt).unsign(
            str(token), max_age=api_site.confirm_token_max_age
        )
    except signing.SignatureExpired:
        raise InvalidConfirmToken("The confirm_token has expired. Repeat the dry run.") from None
    except signing.BadSignature:
        jti = None
    model = _model()
    expected = fingerprint(request, operation, scope, state)
    if jti and model.objects.filter(jti=jti, fingerprint=expected, used_at__isnull=True).update(used_at=timezone.now()):
        return
    row = model.objects.filter(jti=jti).first() if jti else None
    if row is not None and row.fingerprint == expected:
        raise InvalidConfirmToken("The confirm_token was already used. Repeat the dry run.")
    raise InvalidConfirmToken(
        "The confirm_token does not belong to this write, or the object changed since the dry run. "
        "Repeat the dry run with exactly the arguments you are about to save."
    )
