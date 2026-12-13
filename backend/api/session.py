"""Signed session cookie: who is logged in, never what they may do.

The cookie holds only the user name and an expiry, signed with HMAC-SHA256.
The role is read from the staff sheet on every request, so a role change in
the sheet takes effect immediately and the client can't claim a role.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

COOKIE = "geri_session"
MAX_AGE = 12 * 3600


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(secret: str, name: str, now: float | None = None, max_age: int = MAX_AGE, via: str = "") -> str:
    """`via` marks a session the server minted itself (the MCP connector's in-process calls), so the
    audit log can tell those writes apart; such sessions live seconds and never reach a browser."""
    claims = {"n": name, "e": int((now or time.time()) + max_age)}
    if via:
        claims["v"] = via
    payload = _b64(json.dumps(claims, ensure_ascii=False).encode())
    mac = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{mac}"


def verify(secret: str, token: str | None, now: float | None = None) -> str | None:
    """Return the user name for a valid, unexpired token, else None."""
    claims = verify_claims(secret, token, now)
    return claims["n"] if claims else None


def verify_claims(secret: str, token: str | None, now: float | None = None) -> dict | None:
    """{'n': name, 'v': via} for a valid, unexpired token, else None."""
    if not token or "." not in token:
        return None
    payload, mac = token.rsplit(".", 1)
    good = _b64(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(mac, good):
        return None
    try:
        data = json.loads(_unb64(payload))
    except ValueError:
        return None
    if not isinstance(data, dict) or int(data.get("e", 0)) < (now or time.time()):
        return None
    name = str(data.get("n") or "")
    return {"n": name, "v": str(data.get("v") or "")} if name else None
