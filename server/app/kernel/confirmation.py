"""Signed confirmation ids.

preview_order issues one; place_order refuses to run without a valid, unexpired, unused id
that matches the current cart. Token format: base64url(JSON payload) + "." + base64url(HMAC-SHA256).
The database row provides single use; this layer provides tamper-proofing, user binding,
cart binding and expiry.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass

from .types import Refusal


@dataclass(frozen=True)
class ConfirmationPayload:
    cid: str  # confirmations.id
    user_id: str
    cart_hash: str
    total: int
    high_value: bool
    exp: int  # unix seconds


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(body: str, secret: str) -> bytes:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()


def sign(payload: ConfirmationPayload, secret: str) -> str:
    body = _b64(json.dumps(asdict(payload), separators=(",", ":")).encode())
    return f"{body}.{_b64(_mac(body, secret))}"


def verify(
    token: str, secret: str, *, user_id: str, cart_hash: str | None, now: int | None = None
) -> ConfirmationPayload:
    """Return the payload or raise Refusal. Pass cart_hash=None to skip the cart comparison."""
    now = int(time.time()) if now is None else now
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise Refusal("CONFIRMATION_INVALID", "Malformed confirmation id.")
    body, sig = parts
    try:
        given = _unb64(sig)
    except Exception:
        raise Refusal("CONFIRMATION_INVALID", "Confirmation id signature is not valid.") from None
    if not hmac.compare_digest(given, _mac(body, secret)):
        raise Refusal("CONFIRMATION_INVALID", "Confirmation id signature is not valid.")
    try:
        payload = ConfirmationPayload(**json.loads(_unb64(body)))
    except Exception:
        raise Refusal("CONFIRMATION_INVALID", "Confirmation id could not be read.") from None

    if payload.user_id != user_id:
        raise Refusal("CONFIRMATION_INVALID", "Confirmation id is not valid for this user.")
    if now >= payload.exp:
        raise Refusal("CONFIRMATION_EXPIRED", "Confirmation id has expired. Preview the order again.")
    if cart_hash is not None and payload.cart_hash != cart_hash:
        raise Refusal("CONFIRMATION_CART_CHANGED", "The cart changed after the preview. Preview the order again.")
    return payload
