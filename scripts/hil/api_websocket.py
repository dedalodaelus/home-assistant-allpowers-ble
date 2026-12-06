"""Persistent authenticated websocket operations for HIL authorization."""

from __future__ import annotations

import json
import re
from typing import Any, TYPE_CHECKING
from urllib import parse

from .api import API_TIMEOUT, HIL_EXECUTE_TIMEOUT, MAX_JSON_BYTES
from .api_transport import _is_websocket_failure, _json_object, _load_json
from .api_types import HAAPIError

if TYPE_CHECKING:
    from .api import HAClient


class AuthenticatedWebSocketSession:
    """Persistent authenticated websocket for one HIL authorization sequence."""

    def __init__(self, client: HAClient) -> None:
        self._client = client
        self._socket: Any = None
        self._next_id = 1

    def __enter__(self) -> "AuthenticatedWebSocketSession":
        try:
            from websockets.sync.client import connect
        except ImportError as ex:
            raise HAAPIError(
                "Missing HIL dependency; install requirements_hil.txt"
            ) from ex
        origin = parse.urlsplit(self._client.origin)
        scheme = "wss" if origin.scheme == "https" else "ws"
        url = f"{scheme}://{origin.netloc}/api/websocket"
        try:
            self._socket = connect(
                url,
                open_timeout=API_TIMEOUT,
                close_timeout=2,
                max_size=MAX_JSON_BYTES,
                proxy=None,
            )
            hello = _json_object(
                _load_json(self._socket.recv(timeout=API_TIMEOUT), "WebSocket"),
                "handshake",
            )
            if hello.get("type") != "auth_required":
                raise HAAPIError("Unexpected Home Assistant WebSocket handshake")
            self._socket.send(
                json.dumps({"type": "auth", "access_token": self._client._token})
            )
            auth = _json_object(
                _load_json(self._socket.recv(timeout=API_TIMEOUT), "WebSocket"),
                "authentication",
            )
            if auth.get("type") != "auth_ok":
                raise HAAPIError("Home Assistant WebSocket authentication failed")
            return self
        except HAAPIError:
            self.close()
            raise
        except Exception as ex:
            if not _is_websocket_failure(ex):
                raise
            self.close()
            raise HAAPIError(
                "Home Assistant WebSocket connection failed or timed out"
            ) from ex

    def command(self, command: dict[str, Any], *, timeout: float = API_TIMEOUT) -> Any:
        """Send one command over this authenticated connection."""
        if self._socket is None:
            raise HAAPIError("WebSocket session is not open")
        request_id = self._next_id
        self._next_id += 1
        try:
            self._socket.send(json.dumps({"id": request_id, **command}))
            reply = _json_object(
                _load_json(self._socket.recv(timeout=timeout), "WebSocket"),
                "command",
            )
        except Exception as ex:
            if not _is_websocket_failure(ex):
                raise
            raise HAAPIError("Home Assistant WebSocket request failed") from ex
        if reply.get("type") != "result" or reply.get("id") != request_id:
            raise HAAPIError("Unexpected WebSocket reply order or type")
        if reply.get("success") is not True:
            error_data = reply.get("error")
            code = error_data.get("code") if isinstance(error_data, dict) else None
            safe_code = (
                code
                if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code)
                else "unsupported_or_denied"
            )
            raise HAAPIError(
                f"Home Assistant WebSocket command rejected ({safe_code})",
                code=safe_code,
            )
        return reply.get("result")

    def experimental_output(
        self,
        entry_id: str,
        feature: str,
        target: bool,
        *,
        authorization_confirmed: bool,
        execution_confirmed: bool,
    ) -> dict[str, Any]:
        """Run one attended grant/execute/revoke sequence on this same socket."""
        if (
            type(target) is not bool
            or not authorization_confirmed
            or not execution_confirmed
        ):
            raise HAAPIError("Attended confirmation is required for each HIL action")
        authorized = self.command(
            {
                "type": "allpowers_ble/hil/write/authorize",
                "version": 1,
                "entry_id": entry_id,
                "feature": feature,
                "target": target,
                "confirmed": authorization_confirmed,
            }
        )
        if not isinstance(authorized, dict) or not isinstance(
            authorized.get("token"), str
        ):
            raise HAAPIError("Home Assistant returned an invalid HIL grant")
        token = authorized["token"]
        try:
            if (
                type(authorized.get("schema_version")) is not int
                or authorized["schema_version"] != 1
            ):
                raise HAAPIError("Home Assistant returned an invalid HIL grant")
            result = self.command(
                {
                    "type": "allpowers_ble/hil/write/execute",
                    "version": 1,
                    "entry_id": entry_id,
                    "token": token,
                    "confirmed": execution_confirmed,
                },
                timeout=HIL_EXECUTE_TIMEOUT,
            )
            if (
                not isinstance(result, dict)
                or type(result.get("schema_version")) is not int
                or result.get("schema_version") != 1
                or not isinstance(result.get("outcome"), str)
                or result["outcome"] not in {"confirmed", "unchanged", "inconclusive"}
                or type(result.get("confirmed")) is not bool
                or result["confirmed"] is not (result["outcome"] == "confirmed")
            ):
                raise HAAPIError("Home Assistant returned an invalid HIL execution")
            return result
        finally:
            try:
                self.command(
                    {
                        "type": "allpowers_ble/hil/write/revoke",
                        "version": 1,
                        "token": token,
                    }
                )
            except HAAPIError:
                # Consumption happens before BLE I/O. If execution was
                # ambiguous, preserve that result; any unused token expires.
                pass

    def close(self) -> None:
        """Close the persistent connection and erase its local handle."""
        socket = self._socket
        self._socket = None
        if socket is not None:
            try:
                socket.close()
            except Exception as ex:
                if not _is_websocket_failure(ex, include_value_error=False):
                    raise

    def __exit__(self, *_exc: object) -> None:
        self.close()
