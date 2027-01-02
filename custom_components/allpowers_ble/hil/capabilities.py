"""Admin-only, read-only capability snapshot for guided HIL tooling."""

from __future__ import annotations

from typing import Any

import probatio as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from ..device_client.model_support import (
    ModelFeature,
    model_feature_capability,
    resolve_session_model_support,
)
from ..protocol.codec import observed_version

_SCHEMA: dict[Any, Any] = {
    vol.Required("type"): DOMAIN + "/hil/capabilities",
    vol.Required("entry_id"): str,
}


def _deny(connection: Any, msg: dict[str, Any], code: str) -> None:
    connection.send_error(msg["id"], code, "HIL capability request rejected")


@websocket_api.websocket_command(_SCHEMA)
@websocket_api.async_response
async def ws_capabilities(
    hass: HomeAssistant, connection: Any, msg: dict[str, Any]
) -> None:
    """Return allowlisted runtime facts for one loaded integration entry."""
    if not getattr(connection.user, "is_admin", False):
        _deny(connection, msg, "unauthorized")
        return
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN:
        _deny(connection, msg, "not_found")
        return
    runtime = getattr(entry, "runtime_data", None)
    if entry.state is not ConfigEntryState.LOADED or runtime is None:
        _deny(connection, msg, "not_ready")
        return

    client = runtime.client
    summary = client.diagnostic_summary()
    data = client.snapshot()
    options = client.options
    write_authority_revoked = client.write_authority_revoked

    generation = summary.session.generation
    if type(generation) is not int or generation < 1:
        generation = None
    connected = bool(
        summary.session.logical_connected
        and summary.session.transport_connected
        and generation is not None
    )
    status_fresh = bool(
        connected and summary.telemetry.status.state == "current_session_fresh"
    )
    settings_fresh = bool(
        connected and summary.telemetry.settings.state == "current_session_fresh"
    )
    hardware = data.session_hardware_version
    raw_hardware = data.session_raw_hardware_version
    if hardware is None and raw_hardware is None and settings_fresh and data.settings:
        hardware = data.settings.hardware_version
        raw_hardware = data.settings.raw_hardware_version
    firmware = (
        data.settings.firmware_version
        if data.settings is not None and settings_fresh
        else None
    )
    raw_firmware = (
        data.settings.raw_firmware_version
        if data.settings is not None and settings_fresh
        else None
    )
    support = resolve_session_model_support(
        data.model_identity,
        session_revision=(
            (data.session_hardware_version, data.session_raw_hardware_version)
            if data.session_hardware_version is not None
            or data.session_raw_hardware_version is not None
            else None
        ),
        settings=data.settings,
        settings_fresh=settings_fresh,
        identity_conflicted=data.identity_conflicted,
    )
    if connected:
        hardware = observed_version(hardware, raw_hardware)
        firmware = observed_version(firmware, raw_firmware)
    else:
        hardware = firmware = None
    status_notification_count = summary.session.status_notifications_in_session
    if (
        generation is None
        or type(status_notification_count) is not int
        or not 0 <= status_notification_count <= 1_000_000_000
    ):
        status_notification_count = None

    capability_flags = support.capabilities
    status = data.status
    output_states = {
        "ac_output": status.ac_enabled if status is not None else None,
        "dc_output": status.dc_enabled if status is not None else None,
        "light_output": status.light_enabled if status is not None else None,
    }
    if not status_fresh:
        output_states = dict.fromkeys(output_states)
    feature_snapshots = {}
    for feature in ModelFeature:
        fact = model_feature_capability(support, feature)
        feature_snapshots[feature.value] = {
            "physical_presence": fact.physical_presence.value,
            "production_authorized": bool(fact.production_authorized),
            "candidate_hil_eligible": bool(fact.hil_candidate_eligible),
            "runtime_ready": bool(
                connected
                and not data.identity_conflicted
                and not summary.pending_operation
                and (
                    status_fresh
                    if feature
                    in {
                        ModelFeature.AC_OUTPUT,
                        ModelFeature.DC_OUTPUT,
                        ModelFeature.LIGHT_OUTPUT,
                        ModelFeature.TELEMETRY,
                    }
                    else settings_fresh
                )
                and (feature is ModelFeature.TELEMETRY or not write_authority_revoked)
            ),
        }
    result = {
        "schema_version": 2,
        "model": support.model,
        "profile": support.profile,
        "classification": support.classification,
        "verified": support.verified,
        "identity_conflicted": data.identity_conflicted,
        "hardware_revision": hardware,
        "raw_hardware_revision": raw_hardware if hardware is not None else None,
        "firmware_revision": firmware,
        "raw_firmware_revision": raw_firmware if firmware is not None else None,
        "settings_options": {
            "keepalive_enabled": bool(options.settings_keepalive),
            "keepalive_interval_seconds": options.settings_keepalive_interval,
            "stale_timeout_seconds": options.settings_stale_timeout,
        },
        "capabilities": {
            "read_telemetry": bool(capability_flags.read_telemetry),
            "write_output_controls": bool(capability_flags.write_output_controls),
            "write_settings_controls": bool(capability_flags.write_settings_controls),
            "write_settings_keepalive": bool(capability_flags.write_settings_keepalive),
            "car_charger_enabled": bool(options.enable_car_charger),
        },
        "features": feature_snapshots,
        "connected": connected,
        "status_fresh": status_fresh,
        "settings_fresh": bool(settings_fresh),
        "session_generation": generation,
        "observed_route": summary.route.observed_route or "unverified",
        "status_notification_count": status_notification_count,
        "pending_transaction": bool(summary.pending_operation),
        # Candidate HIL controls may intentionally have no production switch
        # entity. Expose only the current, fresh protocol booleans needed for
        # guarded preflight/readback; stale values remain explicitly unknown.
        "output_states": output_states,
    }
    connection.send_result(msg["id"], result)


async def async_register(hass: HomeAssistant) -> None:
    """Register the read-only runtime metadata command."""
    websocket_api.async_register_command(hass, ws_capabilities)
