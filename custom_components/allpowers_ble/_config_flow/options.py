"""Options flow and validation for the ALLPOWERS BLE integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast

import voluptuous as vol
from homeassistant import data_entry_flow
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow

from ..const import (
    CONF_DEVICE_IDENTITY,
    CONF_ENABLE_CAR_CHARGER,
    CONF_EXPERIMENTAL_AC_OUTPUT_SCOPE,
    CONF_EXPERIMENTAL_DC_OUTPUT_SCOPE,
    CONF_RECONNECT_MAX_DELAY,
    CONF_SETTINGS_KEEPALIVE,
    CONF_SETTINGS_KEEPALIVE_INTERVAL,
    CONF_SETTINGS_STALE_TIMEOUT,
    CONF_STALE_TIMEOUT,
    CONF_STATUS_INTERVAL,
    CONF_WATCHDOG_TIMEOUT,
)
from ..device_client.options import TIMING_BOUNDS, ConnectionOptions
from ..device_client.model_support import (
    FallbackProfile,
    ModelFeature,
    ModelSupport,
    experimental_control_scope,
    identify_model,
)
from ..entity import runtime_model_support, status_supports_experimental_control

_LOGGER = logging.getLogger(__name__)

SECTION_CONNECTION_HEALTH = "connection_health"
SECTION_ADVANCED_TIMING = "advanced_timing"
SECTION_EXPERIMENTAL_CONTROLS = "experimental_controls"
ENABLE_EXPERIMENTAL_AC_OUTPUT = "enable_experimental_ac_output"
ENABLE_EXPERIMENTAL_DC_OUTPUT = "enable_experimental_dc_output"
ACKNOWLEDGE_EXPERIMENTAL_RISK = "acknowledge_experimental_risk"
_EXPERIMENTAL_CONTROLS = (
    (
        ENABLE_EXPERIMENTAL_AC_OUTPUT,
        CONF_EXPERIMENTAL_AC_OUTPUT_SCOPE,
        "experimental_ac_output_scope",
        ModelFeature.AC_OUTPUT,
    ),
    (
        ENABLE_EXPERIMENTAL_DC_OUTPUT,
        CONF_EXPERIMENTAL_DC_OUTPUT_SCOPE,
        "experimental_dc_output_scope",
        ModelFeature.DC_OUTPUT,
    ),
)


class AllpowersOptionsFlow(OptionsFlow):
    """Manage connection health and experimental settings."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Show and validate runtime options."""
        errors: dict[str, str] = {}
        submitted_values: Mapping[str, Any] = {}
        current = ConnectionOptions.from_mapping(self.config_entry.options)
        support = identify_model(self.config_entry.data.get(CONF_DEVICE_IDENTITY))
        runtime = getattr(self.config_entry, "runtime_data", None)
        coordinator = getattr(runtime, "coordinator", None)
        live_scopes: dict[str, str | None] = {
            ENABLE_EXPERIMENTAL_AC_OUTPUT: None,
            ENABLE_EXPERIMENTAL_DC_OUTPUT: None,
        }
        if coordinator is not None:
            session_settings = (
                coordinator.data.settings if coordinator.settings_are_fresh else None
            )
            support = runtime_model_support(coordinator)
            live_scopes = {
                field: experimental_control_scope(
                    support,
                    feature,
                    session_settings,
                    status_compatible=status_supports_experimental_control(
                        coordinator, support.profile
                    ),
                )
                for field, _, _, feature in _EXPERIMENTAL_CONTROLS
            }
        if user_input is not None:
            flat_input = _flatten_options_input(user_input)
            if not _car_charger_is_offered(support, current):
                flat_input[CONF_ENABLE_CAR_CHARGER] = False
            if not _settings_keepalive_is_offered(support, current):
                flat_input[CONF_SETTINGS_KEEPALIVE] = False
            if support.profile == FallbackProfile.AP_S_EXPERIMENTAL.value:
                flat_input[CONF_SETTINGS_KEEPALIVE_INTERVAL] = (
                    current.settings_keepalive_interval
                )
            else:
                flat_input.setdefault(
                    CONF_SETTINGS_KEEPALIVE_INTERVAL,
                    current.settings_keepalive_interval,
                )
            submitted_values = flat_input
            options, errors = _validate_options_input(flat_input)
            if options is not None:
                options, errors = _apply_experimental_consents(
                    options, flat_input, current, live_scopes
                )
            if errors:
                _LOGGER.debug("Invalid ALLPOWERS options input: %s", errors)
                errors = _visible_errors(errors)
            else:
                assert options is not None
                return self.async_create_entry(title="", data=options.as_dict())

        section = cast(Any, data_entry_flow.section)
        return cast(Any, self.async_show_form)(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(SECTION_CONNECTION_HEALTH): section(
                        vol.Schema(
                            {
                                vol.Required(
                                    CONF_STATUS_INTERVAL,
                                    default=current.status_interval,
                                ): _timing_validator(CONF_STATUS_INTERVAL),
                                vol.Required(
                                    CONF_STALE_TIMEOUT,
                                    default=current.stale_timeout,
                                ): _timing_validator(CONF_STALE_TIMEOUT),
                                vol.Required(
                                    CONF_WATCHDOG_TIMEOUT,
                                    default=current.watchdog_timeout,
                                ): _timing_validator(CONF_WATCHDOG_TIMEOUT),
                            }
                        ),
                    ),
                    vol.Required(SECTION_ADVANCED_TIMING): section(
                        vol.Schema(
                            _advanced_timing_fields(
                                support,
                                current,
                            )
                        ),
                        {"collapsed": True},
                    ),
                }
                | _experimental_section(
                    _car_charger_is_offered(support, current),
                    current,
                    live_scopes,
                    submitted_values,
                )
            ),
            errors=errors,
        )


def _flatten_options_input(values: dict[str, Any]) -> dict[str, Any]:
    """Normalize both flat and sectioned options-flow payloads."""
    flat: dict[str, Any] = dict(values)
    for section in (
        SECTION_CONNECTION_HEALTH,
        SECTION_ADVANCED_TIMING,
        SECTION_EXPERIMENTAL_CONTROLS,
    ):
        section_values = values.get(section)
        if isinstance(section_values, dict):
            flat.update(section_values)
    return flat


def _visible_errors(errors: Mapping[str, str]) -> dict[str, str]:
    """Place consent failures at the form level so section fields can render them."""
    for reason in (
        "experimental_risk_not_acknowledged",
        "experimental_control_not_eligible",
    ):
        if reason in errors.values():
            return {"base": reason}
    return dict(errors)


def _validate_options_input(
    values: dict[str, Any],
) -> tuple[ConnectionOptions, dict[str, str]] | tuple[None, dict[str, str]]:
    """Validate and attribute options errors to specific fields."""
    errors: dict[str, str] = {}

    status_interval = _parse_float(values, CONF_STATUS_INTERVAL, errors)
    stale_timeout = _parse_float(values, CONF_STALE_TIMEOUT, errors)
    watchdog_timeout = _parse_float(values, CONF_WATCHDOG_TIMEOUT, errors)
    reconnect_max_delay = _parse_float(values, CONF_RECONNECT_MAX_DELAY, errors)
    settings_stale_timeout = _parse_float(values, CONF_SETTINGS_STALE_TIMEOUT, errors)
    settings_keepalive_interval = _parse_float(
        values,
        CONF_SETTINGS_KEEPALIVE_INTERVAL,
        errors,
    )
    settings_keepalive = _parse_bool(values, CONF_SETTINGS_KEEPALIVE, errors)
    enable_car_charger = _parse_bool(values, CONF_ENABLE_CAR_CHARGER, errors)

    if errors:
        return None, errors

    assert status_interval is not None
    assert stale_timeout is not None
    assert watchdog_timeout is not None
    assert reconnect_max_delay is not None
    assert settings_stale_timeout is not None
    assert settings_keepalive_interval is not None
    assert settings_keepalive is not None
    assert enable_car_charger is not None

    options = ConnectionOptions(
        status_interval=status_interval,
        stale_timeout=stale_timeout,
        watchdog_timeout=watchdog_timeout,
        reconnect_max_delay=reconnect_max_delay,
        settings_stale_timeout=settings_stale_timeout,
        settings_keepalive=settings_keepalive,
        settings_keepalive_interval=settings_keepalive_interval,
        enable_car_charger=enable_car_charger,
    )
    errors = {issue.field: issue.reason for issue in options.validation_issues()}
    if errors:
        return None, errors
    return options, errors


def _experimental_fields(
    current: ConnectionOptions,
    live_scopes: Mapping[str, str | None],
    submitted_values: Mapping[str, Any],
) -> dict[Any, Any]:
    fields: dict[Any, Any] = {}
    for field, _, option_attribute, _ in _EXPERIMENTAL_CONTROLS:
        stored = getattr(current, option_attribute)
        if (
            live_scopes[field] is not None
            or stored is not None
            or field in submitted_values
        ):
            default = submitted_values.get(field, stored is not None)
            fields[vol.Optional(field, default=default)] = bool
    if fields:
        fields[vol.Optional(ACKNOWLEDGE_EXPERIMENTAL_RISK, default=False)] = bool
    return fields


def _car_charger_is_offered(support: ModelSupport, current: ConnectionOptions) -> bool:
    """Hide the opt-in for telemetry-only AP S devices unless it must be withdrawn."""
    return (
        current.enable_car_charger
        or support.profile != FallbackProfile.AP_S_EXPERIMENTAL.value
    )


def _settings_keepalive_is_offered(
    support: ModelSupport, current: ConnectionOptions
) -> bool:
    """Hide settings keepalive for telemetry-only AP S devices unless withdrawing it."""
    return (
        current.settings_keepalive
        or support.profile != FallbackProfile.AP_S_EXPERIMENTAL.value
    )


def _advanced_timing_fields(
    support: ModelSupport, current: ConnectionOptions
) -> dict[Any, Any]:
    fields: dict[Any, Any] = {
        vol.Required(
            CONF_RECONNECT_MAX_DELAY,
            default=current.reconnect_max_delay,
        ): _timing_validator(CONF_RECONNECT_MAX_DELAY),
        vol.Required(
            CONF_SETTINGS_STALE_TIMEOUT,
            default=current.settings_stale_timeout,
        ): _timing_validator(CONF_SETTINGS_STALE_TIMEOUT),
    }
    if _settings_keepalive_is_offered(support, current):
        fields[
            vol.Required(CONF_SETTINGS_KEEPALIVE, default=current.settings_keepalive)
        ] = bool
    if support.profile != FallbackProfile.AP_S_EXPERIMENTAL.value:
        fields[
            vol.Required(
                CONF_SETTINGS_KEEPALIVE_INTERVAL,
                default=current.settings_keepalive_interval,
            )
        ] = _timing_validator(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    return fields


def _experimental_section(
    offer_car_charger: bool,
    current: ConnectionOptions,
    live_scopes: Mapping[str, str | None],
    submitted_values: Mapping[str, Any],
) -> dict[Any, Any]:
    """Omit the whole section when the device has nothing to opt into or withdraw."""
    fields = _experimental_fields(current, live_scopes, submitted_values)
    if offer_car_charger:
        fields = {
            vol.Required(
                CONF_ENABLE_CAR_CHARGER, default=current.enable_car_charger
            ): bool
        } | fields
    if not fields:
        return {}
    section = cast(Any, data_entry_flow.section)
    return {
        vol.Required(SECTION_EXPERIMENTAL_CONTROLS): section(
            vol.Schema(fields), {"collapsed": True}
        )
    }


def _apply_experimental_consents(
    options: ConnectionOptions,
    values: Mapping[str, Any],
    current: ConnectionOptions,
    live_scopes: Mapping[str, str | None],
) -> tuple[ConnectionOptions | None, dict[str, str]]:
    errors: dict[str, str] = {}
    acknowledged = values.get(ACKNOWLEDGE_EXPERIMENTAL_RISK, False)
    if not isinstance(acknowledged, bool):
        return None, {ACKNOWLEDGE_EXPERIMENTAL_RISK: "invalid_boolean"}
    selected: dict[str, str | None] = {}
    for field, key, option_attribute, _ in _EXPERIMENTAL_CONTROLS:
        current_scope = getattr(current, option_attribute)
        if field not in values:
            selected[key] = current_scope
            continue
        enabled = values[field]
        if not isinstance(enabled, bool):
            errors[field] = "invalid_boolean"
            continue
        scope = live_scopes[field]
        if enabled and scope is None and current_scope is None:
            errors[field] = "experimental_control_not_eligible"
        elif enabled and scope is None:
            selected[key] = current_scope
        elif enabled and scope != current_scope and not acknowledged:
            errors[field] = "experimental_risk_not_acknowledged"
        else:
            selected[key] = scope if enabled else None
    if errors:
        return None, errors
    return replace(
        options,
        experimental_ac_output_scope=selected[CONF_EXPERIMENTAL_AC_OUTPUT_SCOPE],
        experimental_dc_output_scope=selected[CONF_EXPERIMENTAL_DC_OUTPUT_SCOPE],
    ), {}


def _timing_validator(key: str) -> vol.All:
    minimum, maximum = TIMING_BOUNDS[key]
    return vol.All(vol.Coerce(float), vol.Range(min=minimum, max=maximum))


def _parse_float(
    values: dict[str, Any],
    key: str,
    errors: dict[str, str],
) -> float | None:
    raw = values.get(key)
    if raw is None:
        errors[key] = "invalid_number"
        return None
    try:
        return float(raw)
    except TypeError, ValueError:
        errors[key] = "invalid_number"
        return None


def _parse_bool(
    values: dict[str, Any],
    key: str,
    errors: dict[str, str],
) -> bool | None:
    raw = values.get(key)
    if isinstance(raw, bool):
        return raw
    errors[key] = "invalid_boolean"
    return None
