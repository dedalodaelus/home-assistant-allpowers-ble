"""Bounded, authenticated, read-only Home Assistant API operations.

This module never exposes URLs, API responses or transport exceptions in errors:
all can contain network topology or personally identifying information.
"""

from __future__ import annotations

import json
import math
import re
import socket
from dataclasses import dataclass
from typing import Any, NotRequired, TypedDict, cast
from urllib import error, parse, request

MAX_JSON_BYTES = 16 * 1024 * 1024
API_TIMEOUT = 12.0
# Keep this standalone CLI budget aligned with the integration's bounded HIL
# operation: API_TIMEOUT + MAX_STALE_TIMEOUT + WRITE_TIMEOUT + 5s margin.
# Duplicating these numeric limits avoids importing Home Assistant at startup.
HIL_MAX_STALE_TIMEOUT = 300.0
HIL_WRITE_TIMEOUT = 10.0
HIL_EXECUTE_TIMEOUT = API_TIMEOUT + HIL_MAX_STALE_TIMEOUT + HIL_WRITE_TIMEOUT + 5.0
_CONTROL_DOMAINS = {
    "ac_output": "switch",
    "dc_output": "switch",
    "light": "switch",
    "eco_mode": "switch",
    "car_charger": "switch",
    "work_mode": "select",
    "eco_timeout": "select",
}
_CONTROL_OPTIONS = {
    "work_mode": {"mute", "standard", "fast"},
    "eco_timeout": {"one_hour", "two_hours", "four_hours", "six_hours"},
}


class HAAPIError(Exception):
    """Safe message about a Home Assistant API operation."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code)
            else None
        )


@dataclass(frozen=True, slots=True)
class ReadOnlyRefreshButton:
    """Refresh target carrying the registry facts established by discovery."""

    entity_id: str
    unique_id: str
    platform: str
    device_id: str
    config_entry_id: str


class SettingsOptions(TypedDict):
    """Validated timing configuration returned by the integration."""

    keepalive_enabled: bool
    keepalive_interval_seconds: float
    stale_timeout_seconds: float


class CapabilityFlags(TypedDict):
    """Validated device capability flags from the selected config entry."""

    read_telemetry: bool
    write_output_controls: bool
    write_settings_controls: bool
    write_settings_keepalive: bool
    car_charger_enabled: bool


class FeatureCapability(TypedDict):
    """Validated feature authorization facts."""

    physical_presence: str
    production_authorized: bool
    candidate_hil_eligible: bool
    runtime_ready: bool


class HILCapabilities(TypedDict):
    """Normalized capability response after API boundary validation."""

    schema_version: int
    model: str
    profile: str
    classification: str
    verified: bool
    identity_conflicted: bool
    connected: bool
    status_fresh: bool
    settings_fresh: bool
    pending_transaction: bool
    hardware_revision: str | None
    firmware_revision: str | None
    raw_hardware_revision: int | None
    raw_firmware_revision: int | None
    session_generation: int | None
    observed_route: str
    status_notification_count: int | None
    output_states: dict[str, bool | None] | None
    settings_options: SettingsOptions | None
    capabilities: CapabilityFlags
    features: NotRequired[dict[str, FeatureCapability]]
    available: NotRequired[bool]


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


class HAClient:
    """Session-free REST reader and short-lived WebSocket reader."""

    def __init__(self, origin: str, token: str, *, allow_insecure_http: bool = False):
        self.origin = normalize_url(origin, allow_insecure_http=allow_insecure_http)
        if not token or not token.strip():
            raise HAAPIError("An access token is required")
        self._token = token.strip()

    def rest(self, path: str) -> Any:
        """Perform a bounded GET for a fixed API path, with no redirect following."""
        if not path.startswith("/api/") or "?" in path or "#" in path:
            raise HAAPIError("Invalid API path")
        req = request.Request(
            self.origin + path,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        # Do not inherit http_proxy/https_proxy/ALL_PROXY from the runner's
        # environment. Those variables can route a loopback HTTP request
        # (including its Authorization header) to an unexpected proxy.
        opener = request.build_opener(request.ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(req, timeout=API_TIMEOUT) as response:
                if response.status != 200:
                    raise HAAPIError(f"Home Assistant returned HTTP {response.status}")
                content = response.read(MAX_JSON_BYTES + 1)
        except error.HTTPError as ex:
            if ex.code in {401, 403}:
                raise HAAPIError(
                    "Home Assistant token is invalid or lacks permission"
                ) from ex
            raise HAAPIError(
                f"Home Assistant REST request failed (HTTP {ex.code})"
            ) from ex
        except (error.URLError, TimeoutError, socket.timeout, OSError) as ex:
            raise HAAPIError(
                "Home Assistant REST connection failed or timed out"
            ) from ex
        if len(content) > MAX_JSON_BYTES:
            raise HAAPIError("Home Assistant REST response exceeds size limit")
        return _load_json(content, "REST API")

    def config(self) -> dict[str, Any]:
        """Fetch core configuration without retaining private location fields."""
        return _json_object(self.rest("/api/config"), "configuration")

    def entity_state(self, entity_id: str) -> dict[str, Any] | None:
        """Read exactly one entity and discard all unrelated state attributes."""
        if re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity_id) is None:
            raise HAAPIError("Invalid entity identifier returned by Home Assistant")
        try:
            data = self.rest("/api/states/" + entity_id)
        except HAAPIError as ex:
            if "HTTP 404" in str(ex):
                return None
            raise
        return _json_object(data, "entity state")

    def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
        """Read one discovered integration control and return curated state only."""
        domain = _CONTROL_DOMAINS.get(key)
        if (
            domain is None
            or not isinstance(entity_id, str)
            or not entity_id.startswith(domain + ".")
        ):
            raise HAAPIError("Invalid discovered control entity")
        payload = self.entity_state(entity_id)
        if payload is None:
            return {"available": False, "state": None, "options": []}
        state = payload.get("state")
        if domain == "switch":
            available = isinstance(state, str) and state in {"on", "off"}
            return {
                "available": available,
                "state": state if available else None,
                # HA switches have a closed, domain-defined state set. Expose
                # it so guided settings preflight can choose a verified reverse.
                "options": ["off", "on"] if available else [],
            }
        attributes = payload.get("attributes")
        options = attributes.get("options") if isinstance(attributes, dict) else None
        allowed = _CONTROL_OPTIONS[key]
        safe_options = (
            sorted(option for option in options if option in allowed)
            if isinstance(options, list)
            and all(isinstance(option, str) for option in options)
            else []
        )
        available = isinstance(state, str) and state in safe_options
        return {
            "available": available,
            "state": state if available else None,
            "options": safe_options,
        }

    def call_control(self, key: str, entity_id: str, value: str) -> None:
        """Call one allowlisted switch/select service on one registry-resolved ID."""
        domain = _CONTROL_DOMAINS.get(key)
        if (
            domain is None
            or not isinstance(entity_id, str)
            or re.fullmatch(rf"{domain}\.[a-z0-9_]+", entity_id) is None
        ):
            raise HAAPIError("Invalid discovered control entity")
        if not isinstance(value, str):
            raise HAAPIError("Invalid control target value")
        if domain == "switch":
            if value not in {"on", "off"}:
                raise HAAPIError("Invalid switch target state")
            service = "turn_on" if value == "on" else "turn_off"
            command: dict[str, Any] = {
                "type": "call_service",
                "domain": "switch",
                "service": service,
                "target": {"entity_id": entity_id},
            }
        else:
            if value not in _CONTROL_OPTIONS[key]:
                raise HAAPIError("Invalid select target option")
            command = {
                "type": "call_service",
                "domain": "select",
                "service": "select_option",
                "service_data": {"option": value},
                "target": {"entity_id": entity_id},
            }
        result = self.websocket([command])[0]
        if not isinstance(result, dict) or not isinstance(result.get("context"), dict):
            raise HAAPIError("Home Assistant did not acknowledge the service call")

    def request_read_only_refresh(self, button: ReadOnlyRefreshButton) -> None:
        """Press only a registry-verified ALLPOWERS read-only refresh button."""
        if (
            not isinstance(button, ReadOnlyRefreshButton)
            or not isinstance(button.entity_id, str)
            or re.fullmatch(r"button\.[a-z0-9_]+", button.entity_id) is None
            or button.platform != "allpowers_ble"
            or not isinstance(button.unique_id, str)
            or not button.unique_id.endswith("_refresh")
            or not isinstance(button.device_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", button.device_id) is None
            or not isinstance(button.config_entry_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", button.config_entry_id) is None
        ):
            raise HAAPIError("Invalid discovered refresh button")
        result = self.websocket(
            [
                {
                    "type": "call_service",
                    "domain": "button",
                    "service": "press",
                    "target": {"entity_id": button.entity_id},
                }
            ]
        )[0]
        if not isinstance(result, dict) or not isinstance(result.get("context"), dict):
            raise HAAPIError("Home Assistant did not acknowledge the refresh request")

    def hil_capabilities(self, entry_id: str) -> HILCapabilities:
        """Fetch and strictly normalize the entry-scoped HIL capability snapshot."""
        if (
            not isinstance(entry_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", entry_id) is None
        ):
            raise HAAPIError("Invalid selected integration entry")
        result = self.websocket(
            [{"type": "allpowers_ble/hil/capabilities", "entry_id": entry_id}]
        )[0]
        classifications = {
            "verified",
            "experimental_read_only",
            "rejected",
            "identity_conflict",
        }
        required_booleans = (
            "verified",
            "identity_conflicted",
            "connected",
            "status_fresh",
            "settings_fresh",
            "pending_transaction",
        )
        if (
            not isinstance(result, dict)
            or type(result.get("schema_version")) is not int
            or result.get("schema_version") not in {1, 2}
            or result.get("model") is None
            or not isinstance(result.get("profile"), str)
            or re.fullmatch(r"[a-z0-9.-]{1,80}", result["profile"]) is None
            or not isinstance(result.get("classification"), str)
            or result["classification"] not in classifications
            or any(type(result.get(key)) is not bool for key in required_booleans)
        ):
            raise HAAPIError("Malformed HIL capability snapshot")
        model = result["model"]
        canonical_models = {
            "R600",
            "VOLIX P1800",
            "AP R1500 LITE",
            "S500",
            "S700",
            "BLE power station",
        }
        if not isinstance(model, str) or (
            model not in canonical_models
            and re.fullmatch(r"S[0-9]{3,4}", model) is None
        ):
            raise HAAPIError("Malformed HIL model identity")
        capabilities = result.get("capabilities")
        capability_keys = {
            "read_telemetry",
            "write_output_controls",
            "write_settings_controls",
            "write_settings_keepalive",
            "car_charger_enabled",
        }
        if (
            not isinstance(capabilities, dict)
            or set(capabilities) != capability_keys
            or any(type(value) is not bool for value in capabilities.values())
        ):
            raise HAAPIError("Malformed HIL capability flags")
        normalized: dict[str, Any] = {
            key: result[key]
            for key in (
                "schema_version",
                "model",
                "profile",
                "classification",
                "verified",
                "identity_conflicted",
                "connected",
                "status_fresh",
                "settings_fresh",
                "pending_transaction",
            )
        }
        for key in ("hardware_revision", "firmware_revision"):
            value = result.get(key)
            if value is not None and (
                not isinstance(value, str)
                or re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){0,3}", value) is None
            ):
                raise HAAPIError("Malformed HIL version metadata")
            normalized[key] = value
        for key in ("raw_hardware_revision", "raw_firmware_revision"):
            value = result.get(key)
            if value is not None and (type(value) is not int or not 0 <= value <= 255):
                raise HAAPIError("Malformed HIL raw version metadata")
            normalized[key] = value
        generation = result.get("session_generation")
        if generation is not None and (type(generation) is not int or generation < 1):
            raise HAAPIError("Malformed HIL session generation")
        normalized["session_generation"] = generation
        observed_route = result.get("observed_route", "unverified")
        if not isinstance(observed_route, str) or observed_route not in {
            "local_adapter",
            "active_proxy",
            "unverified",
        }:
            raise HAAPIError("Malformed HIL observed route")
        normalized["observed_route"] = observed_route
        status_notification_count = result.get("status_notification_count")
        if status_notification_count is not None and (
            type(status_notification_count) is not int
            or not 0 <= status_notification_count <= 1_000_000_000
            or generation is None
        ):
            raise HAAPIError("Malformed HIL status notification count")
        normalized["status_notification_count"] = status_notification_count
        output_states = result.get("output_states")
        if output_states is not None:
            output_state_keys = {"ac_output", "dc_output", "light_output"}
            if (
                not isinstance(output_states, dict)
                or set(output_states) != output_state_keys
                or any(
                    value is not None and type(value) is not bool
                    for value in output_states.values()
                )
            ):
                raise HAAPIError("Malformed HIL output state snapshot")
            normalized["output_states"] = dict(output_states)
        else:
            normalized["output_states"] = None
        settings_options = result.get("settings_options")
        if settings_options is not None:
            if (
                not isinstance(settings_options, dict)
                or type(settings_options.get("keepalive_enabled")) is not bool
                or any(
                    type(settings_options.get(key)) not in {int, float}
                    or not math.isfinite(settings_options[key])
                    or settings_options[key] <= 0
                    for key in (
                        "keepalive_interval_seconds",
                        "stale_timeout_seconds",
                    )
                )
            ):
                raise HAAPIError("Malformed HIL settings option snapshot")
            normalized["settings_options"] = dict(settings_options)
        else:
            normalized["settings_options"] = None
        normalized["capabilities"] = dict(capabilities)
        if result["schema_version"] == 2:
            features = result.get("features")
            allowed_features = {
                "ac_output",
                "dc_output",
                "light_output",
                "eco_mode",
                "work_mode",
                "eco_timeout",
                "car_charger",
                "telemetry",
            }
            if not isinstance(features, dict) or set(features) != allowed_features:
                raise HAAPIError("Malformed HIL feature snapshot")
            normalized_features = {}
            for name, facts in features.items():
                if (
                    not isinstance(facts, dict)
                    or set(facts)
                    != {
                        "physical_presence",
                        "production_authorized",
                        "candidate_hil_eligible",
                        "runtime_ready",
                    }
                    or facts["physical_presence"]
                    not in {"present", "absent", "unknown"}
                    or any(
                        type(facts[key]) is not bool
                        for key in (
                            "production_authorized",
                            "candidate_hil_eligible",
                            "runtime_ready",
                        )
                    )
                ):
                    raise HAAPIError("Malformed HIL feature facts")
                normalized_features[name] = dict(facts)
            normalized["features"] = normalized_features
        # Every required key and each nested mapping is checked and normalized
        # above before crossing this API boundary.
        return cast(HILCapabilities, normalized)

    def websocket(
        self, commands: list[dict[str, Any]], *, scanner_snapshot: bool = False
    ) -> list[Any]:
        """Send read-only WS commands, optionally capturing one scanner event.

        The scanner subscription is short-lived and admin-restricted by HA.
        Closing the socket unregisters it. Never retain its raw identifiers.
        """
        if scanner_snapshot and commands != [
            {"type": "bluetooth/subscribe_scanner_details"}
        ]:
            raise HAAPIError("Unsupported scanner subscription request")
        try:
            from websockets.sync.client import connect
        except ImportError as ex:
            raise HAAPIError(
                "Missing HIL dependency; install requirements_hil.txt"
            ) from ex

        origin = parse.urlsplit(self.origin)
        scheme = "wss" if origin.scheme == "https" else "ws"
        ws_url = f"{scheme}://{origin.netloc}/api/websocket"
        try:
            with connect(
                ws_url,
                open_timeout=API_TIMEOUT,
                close_timeout=2,
                max_size=MAX_JSON_BYTES,
                proxy=None,
            ) as ws:
                hello = _json_object(
                    _load_json(ws.recv(timeout=API_TIMEOUT), "WebSocket"),
                    "handshake",
                )
                if hello.get("type") != "auth_required":
                    raise HAAPIError("Unexpected Home Assistant WebSocket handshake")
                ws.send(json.dumps({"type": "auth", "access_token": self._token}))
                auth = _json_object(
                    _load_json(ws.recv(timeout=API_TIMEOUT), "WebSocket"),
                    "authentication",
                )
                if auth.get("type") != "auth_ok":
                    raise HAAPIError("Home Assistant WebSocket authentication failed")

                results: list[Any] = []
                for request_id, command in enumerate(commands, start=1):
                    ws.send(json.dumps({"id": request_id, **command}))
                    reply = _json_object(
                        _load_json(ws.recv(timeout=API_TIMEOUT), "WebSocket"), "command"
                    )
                    if reply.get("type") != "result" or reply.get("id") != request_id:
                        raise HAAPIError("Unexpected WebSocket reply order or type")
                    if reply.get("success") is not True:
                        code = (
                            reply["error"].get("code")
                            if isinstance(reply.get("error"), dict)
                            else None
                        )
                        safe_code = (
                            code
                            if isinstance(code, str)
                            and re.fullmatch(r"[a-z_]{1,40}", code)
                            else "unsupported_or_denied"
                        )
                        raise HAAPIError(
                            f"Home Assistant WebSocket command rejected ({safe_code})",
                            code=safe_code,
                        )
                    results.append(reply.get("result"))
                if scanner_snapshot:
                    # HA sends the subscription acknowledgement followed by an
                    # initial scanner-details event, but sends no event when
                    # no scanners exist. Never wait indefinitely for it.
                    try:
                        event = _json_object(
                            _load_json(ws.recv(timeout=1.5), "scanner event"),
                            "scanner event",
                        )
                    except TimeoutError:
                        return [None]
                    if event.get("type") != "event" or event.get("id") != 1:
                        raise HAAPIError("Unexpected Bluetooth scanner event")
                    return [event.get("event")]
                return results
        except HAAPIError:
            raise
        except Exception as ex:
            if not _is_websocket_failure(ex):
                raise
            raise HAAPIError(
                "Home Assistant WebSocket connection failed or timed out"
            ) from ex

    def websocket_session(self) -> "AuthenticatedWebSocketSession":
        """Open one authenticated socket for related HIL grant operations."""
        return AuthenticatedWebSocketSession(self)

    def scanner_candidates(self) -> dict[str, int] | None:
        """Read an optional, privacy-safe scanner inventory (not route proof).

        Home Assistant 2026.10.4 exposes an admin-only scanner subscription.
        Its raw records include BLE addresses and device names; return counts
        only. A remote, connectable scanner is *not* proof of an ESPHome proxy,
        nor evidence of which connection route was used for our device.
        """
        try:
            events = self.websocket(
                [{"type": "bluetooth/subscribe_scanner_details"}],
                scanner_snapshot=True,
            )
        except HAAPIError:
            # Missing integration / permission / unsupported command is not a
            # failure of the ordinary, unprivileged HA preflight.
            return None
        event = events[0] if events else None
        if not isinstance(event, dict) or not isinstance(event.get("add"), list):
            return None
        records = event["add"]
        if len(records) > 128 or any(
            not isinstance(row, dict)
            or not isinstance(row.get("connectable"), bool)
            or not isinstance(row.get("scanner_type"), str)
            for row in records
        ):
            return None
        return {
            "total_scanners": len(records),
            "connectable_scanners": sum(bool(row["connectable"]) for row in records),
            "remote_scanners": sum(row["scanner_type"] == "remote" for row in records),
            "connectable_remote_scanners": sum(
                row["scanner_type"] == "remote" and row["connectable"]
                for row in records
            ),
        }

    def integration_build_fingerprint(self) -> str | None:
        """Read the optional administrator-only integration fingerprint."""
        try:
            result = self.websocket([{"type": "allpowers_ble/hil/build"}])[0]
        except HAAPIError:
            return None
        if (
            not isinstance(result, dict)
            or set(result) != {"schema_version", "fingerprint"}
            or type(result.get("schema_version")) is not int
            or result["schema_version"] != 1
            or not isinstance(result.get("fingerprint"), str)
            or re.fullmatch(r"[a-f0-9]{64}", result["fingerprint"]) is None
        ):
            return None
        return result["fingerprint"]

    def discovery(
        self,
    ) -> tuple[list[Any], list[Any], dict[str, Any] | None, list[Any] | None]:
        """Retrieve registries and optional version/config-entry metadata.

        Optional calls are isolated so permissions or unsupported extensions do
        not discard a successful read of the core registries.
        """
        entities, devices = self.websocket(
            [
                {"type": "config/entity_registry/list"},
                {"type": "config/device_registry/list"},
            ]
        )
        if not isinstance(entities, list) or not isinstance(devices, list):
            raise HAAPIError("Unexpected Home Assistant registry response")
        manifest: dict[str, Any] | None = None
        entries: list[Any] | None = None
        try:
            response = self.websocket(
                [{"type": "manifest/get", "integration": "allpowers_ble"}]
            )[0]
            if isinstance(response, dict):
                manifest = response
        except HAAPIError:
            pass
        try:
            response = self.websocket(
                [{"type": "config_entries/get", "domain": "allpowers_ble"}]
            )[0]
            if isinstance(response, list):
                entries = response
        except HAAPIError:
            pass
        return entities, devices, manifest, entries


class _NoRedirectHandler(request.HTTPRedirectHandler):
    """Never send a bearer token to a redirect destination."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        return None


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
