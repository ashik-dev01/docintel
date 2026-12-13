"""Shared API dependencies: authentication and common helpers."""

from __future__ import annotations

import secrets

from fastapi import Header, HTTPException, status

from ..config import get_settings


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """If DOCINTEL_API_KEY is configured every request must carry it (constant-time compare)."""
    expected = get_settings().api_key
    if not expected:
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key", headers={"WWW-Authenticate": "ApiKey"})


def not_found(what: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found")
