# Copyright (c) 2026 Nrupal Akolkar
# SPDX-License-Identifier: MIT
# See LICENSE for the full license text.
"""Shared API-key authentication for every SLLM HTTP server.

One helper used by the daemon (FastAPI and fallback), the production GUI,
the Flask GUI, and the simple GUI, so the execution surface has a single
auth behaviour instead of four copies that can drift.

Configuration: the operator sets the ``SLLM_API_KEY`` environment variable
(the daemon's ``--api-key`` flag overrides it). Clients send the key as an
``Authorization: Bearer <key>`` header or an ``X-API-Key: <key>`` header.

Fail-closed rule: when no key is configured, execution endpoints must NOT
run anything. ``check_auth`` reports that as status 503 with a plain
"authentication not configured" message; read-only informational endpoints
are decided by each server and may stay open.
"""

import hmac
import os

API_KEY_ENV_VAR = "SLLM_API_KEY"

# Result statuses returned by check_auth.
AUTH_OK = 200
AUTH_REJECTED = 401
AUTH_NOT_CONFIGURED = 503

NOT_CONFIGURED_MESSAGE = (
    "Authentication not configured: set the SLLM_API_KEY environment "
    "variable (or pass --api-key to the daemon) to enable execution endpoints."
)
REJECTED_MESSAGE = "A valid API key is required."


def get_api_key(explicit=None):
    """Return the configured API key: the explicit value when given, else the SLLM_API_KEY environment variable, else None."""
    if explicit:
        return explicit
    return os.environ.get(API_KEY_ENV_VAR) or None


def auth_configured(explicit=None):
    """Return True when an API key is configured (explicit value or environment)."""
    return get_api_key(explicit) is not None


def _header_value(headers, name):
    """Return one header's value from any mapping-like header container (FastAPI, Flask, or http.client), matching the name case-insensitively; empty text when absent."""
    value = None
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001
        value = None
    if value:
        return value
    items = headers.items() if hasattr(headers, "items") else []
    for key, val in items:
        if key.lower() == name.lower():
            return val
    return ""


def extract_provided_key(headers):
    """Extract the caller-provided key from a header mapping: the X-API-Key header, or an Authorization Bearer token; empty text when neither is present."""
    provided = _header_value(headers, "x-api-key")
    if not provided:
        auth = _header_value(headers, "authorization")
        if auth.startswith("Bearer "):
            provided = auth[len("Bearer "):]
    return provided.strip()


def check_auth(headers, configured_key=None):
    """Check a request's headers against the configured API key.

    Returns a (status, message) pair: (200, "") when the presented key
    matches, (401, message) when a key is configured but the presented key
    is missing or wrong, and (503, message) when no key is configured at
    all — execution endpoints must refuse to run in that state. The
    comparison is constant-time (hmac.compare_digest).
    """
    key = get_api_key(configured_key)
    if key is None:
        return AUTH_NOT_CONFIGURED, NOT_CONFIGURED_MESSAGE
    provided = extract_provided_key(headers)
    if not provided or not hmac.compare_digest(provided, key):
        return AUTH_REJECTED, REJECTED_MESSAGE
    return AUTH_OK, ""


def client_auth_headers(explicit=None):
    """Return the headers a client should send: X-API-Key carrying the configured key, or an empty dict when no key is configured."""
    key = get_api_key(explicit)
    if key is None:
        return {}
    return {"X-API-Key": key}
