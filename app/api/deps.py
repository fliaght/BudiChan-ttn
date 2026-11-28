"""Shared helpers for routes: get global objects, check keys, common error type."""
from __future__ import annotations

import hmac

from fastapi import Request, Security
from fastapi.security import APIKeyHeader, APIKeyQuery

from ..config import Settings
from ..db import Database


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        self.status, self.code, self.message, self.details = status, code, message, details


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Database:
    return request.app.state.db


_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="Downstream access key (recommended)")
_key_query = APIKeyQuery(name="api_key", auto_error=False, description="Same key as a URL parameter, handy in a browser")


def require_api_key(request: Request, header_key: str | None = Security(_key_header),
                    query_key: str | None = Security(_key_query)) -> None:
    keys = get_settings(request).api_keys
    if not keys:
        return  # DC_API_KEYS is not set -> open access
    supplied = header_key or query_key
    if supplied and any(hmac.compare_digest(supplied, k) for k in keys):
        return
    raise ApiError(401, "unauthorized", "Missing or invalid API key. Send it in the X-API-Key header.")


def check_ingest_token(request: Request) -> None:
    token = get_settings(request).ingest_token
    if not token:
        raise ApiError(404, "push_disabled", "Push is turned off (DC_INGEST_TOKEN is not set on the server)")
    auth = request.headers.get("authorization", "")
    supplied = auth[7:] if auth.lower().startswith("bearer ") else request.headers.get("x-ingest-token", "")
    if not (supplied and hmac.compare_digest(supplied, token)):
        raise ApiError(401, "unauthorized", "Missing or invalid push token")
