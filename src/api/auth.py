"""Bearer token and loopback-binding security helpers for the localhost n8n API."""

from __future__ import annotations

import hmac

MIN_API_TOKEN_LENGTH = 16
ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def validate_loopback_host(host: str) -> str:
    """Enforce strictly loopback binding so the local API is never network-exposed."""
    cleaned = host.strip().lower()
    if cleaned not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback bind host {host!r}; "
            f"must be one of {sorted(ALLOWED_LOOPBACK_HOSTS)}."
        )
    return host.strip()


def validate_api_token_strength(token: str) -> str:
    """Reject empty or weak shared API tokens."""
    cleaned = token.strip()
    if len(cleaned) < MIN_API_TOKEN_LENGTH:
        raise ValueError(
            f"LOCAL_API_TOKEN must be at least {MIN_API_TOKEN_LENGTH} characters."
        )
    return cleaned


def verify_bearer_token(auth_header: str | None, expected_token: str) -> bool:
    """Constant-time validation of 'Authorization: Bearer <token>'."""
    if not auth_header or not expected_token:
        return False
    parts = auth_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    presented = parts[1].strip()
    if not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected_token.encode("utf-8"))
