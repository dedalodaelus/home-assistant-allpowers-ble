"""Bounded Home Assistant HTTP/WebSocket transport helpers."""

from __future__ import annotations

import json
from typing import Any
from urllib import parse, request

from .api_types import HAAPIError


def normalize_url(url: str, *, allow_insecure_http: bool = False) -> str:
    """Accept only a bare HA origin and keep TLS verification enabled."""
    try:
        parts = parse.urlsplit(url.strip())
        port = parts.port  # validates the port without exposing the input
    except ValueError as ex:
        raise HAAPIError("Invalid Home Assistant URL or port") from ex

    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in {"", "/"}
        or (port is not None and port <= 0)
    ):
        raise HAAPIError(
            "Provide only the Home Assistant origin, without credentials or paths"
        )

    hostname = parts.hostname.casefold()
    loopback = hostname in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme == "http" and not (loopback or allow_insecure_http):
        raise HAAPIError(
            "HTTP to a remote host exposes your token; use HTTPS or "
            "explicitly pass --allow-insecure-http on a trusted network"
        )
    # urlsplit() normalizes the scheme but not the original input string. A
    # mixed-case HTTPS:// origin must never become an unencrypted WS URL.
    return parse.urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def _json_object(payload: Any, context: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HAAPIError(f"Unexpected {context} response type")
    return payload


def _load_json(raw: bytes | str, context: str) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError) as ex:
        raise HAAPIError(f"Invalid JSON from {context}") from ex


def _websocket_exception_types() -> tuple[type[BaseException], ...]:
    """Return the optional transport exception class when installed."""
    try:
        from websockets.exceptions import WebSocketException
    except ImportError:
        return ()
    return (WebSocketException,)


def _is_websocket_failure(
    ex: BaseException, *, include_value_error: bool = True
) -> bool:
    """Match only the bounded transport failures handled by these operations."""
    common_types: tuple[type[BaseException], ...] = (
        OSError,
        TimeoutError,
        EOFError,
        *_websocket_exception_types(),
    )
    if include_value_error:
        return isinstance(ex, (*common_types, ValueError))
    return isinstance(ex, common_types)


class _NoRedirectHandler(request.HTTPRedirectHandler):
    """Never send a bearer token to a redirect destination."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        return None


def api_module_getattr(name: str) -> Any:
    """Resolve the websocket session's historical API-module import path."""
    if name == "AuthenticatedWebSocketSession":
        from .api_websocket import AuthenticatedWebSocketSession

        return AuthenticatedWebSocketSession
    raise AttributeError(f"module has no attribute {name!r}")
