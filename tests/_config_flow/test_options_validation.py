"""Shared semantic option validation through both public entry points."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any, cast

import pytest

from custom_components.allpowers_ble._config_flow import options as flow_options
from custom_components.allpowers_ble._config_flow.options import (
    ACKNOWLEDGE_EXPERIMENTAL_RISK,
    ENABLE_EXPERIMENTAL_AC_OUTPUT,
    ENABLE_EXPERIMENTAL_DC_OUTPUT,
    _apply_experimental_consents,
    _experimental_fields,
    _visible_errors,
)
from custom_components.allpowers_ble.const import (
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
from custom_components.allpowers_ble.device_client.models import AllpowersSnapshot
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from tests._config_flow.support import _config_entry
from tests.helpers import configured_entry, settings, snapshot


def _flow() -> flow_options.AllpowersOptionsFlow:
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = _config_entry(options=ConnectionOptions().as_dict())
    return flow


def test_experimental_consent_requires_ack_and_preserves_independent_choices() -> None:
    scope = "ap-r1500-lite/hw-0.1/fw-0.6/v1"
    options = ConnectionOptions()
    live = {
        ENABLE_EXPERIMENTAL_AC_OUTPUT: scope,
        ENABLE_EXPERIMENTAL_DC_OUTPUT: scope,
    }
    selected, errors = _apply_experimental_consents(
        options, {ENABLE_EXPERIMENTAL_AC_OUTPUT: True}, options, live
    )
    assert selected is None
    assert errors == {
        ENABLE_EXPERIMENTAL_AC_OUTPUT: "experimental_risk_not_acknowledged"
    }

    selected, errors = _apply_experimental_consents(
        options,
        {
            ENABLE_EXPERIMENTAL_AC_OUTPUT: True,
            ENABLE_EXPERIMENTAL_DC_OUTPUT: False,
            ACKNOWLEDGE_EXPERIMENTAL_RISK: True,
        },
        options,
        live,
    )
    assert errors == {}
    assert selected is not None
    assert selected.experimental_ac_output_scope == scope
    assert selected.experimental_dc_output_scope is None

    stored = ConnectionOptions(experimental_ac_output_scope=scope)
    selected, errors = _apply_experimental_consents(
        options,
        {},
        stored,
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: None, ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
    )
    assert errors == {}
    assert selected is not None
    assert selected.as_dict()[CONF_EXPERIMENTAL_AC_OUTPUT_SCOPE] == scope
    assert selected.as_dict()[CONF_EXPERIMENTAL_DC_OUTPUT_SCOPE] is None
    selected, errors = _apply_experimental_consents(
        options,
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: True},
        stored,
        {
            ENABLE_EXPERIMENTAL_AC_OUTPUT: None,
            ENABLE_EXPERIMENTAL_DC_OUTPUT: None,
        },
    )
    assert errors == {}
    assert selected is not None
    assert selected.experimental_ac_output_scope == scope


def test_experimental_consent_cannot_be_enabled_without_live_scope() -> None:
    options, errors = _apply_experimental_consents(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_DC_OUTPUT: True, ACKNOWLEDGE_EXPERIMENTAL_RISK: True},
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: None, ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
    )
    assert options is None
    assert errors == {
        ENABLE_EXPERIMENTAL_DC_OUTPUT: "experimental_control_not_eligible"
    }
    options, errors = _apply_experimental_consents(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: True, ACKNOWLEDGE_EXPERIMENTAL_RISK: "true"},
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: "scope", ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
    )
    assert options is None
    assert errors == {ACKNOWLEDGE_EXPERIMENTAL_RISK: "invalid_boolean"}
    options, errors = _apply_experimental_consents(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: "true", ACKNOWLEDGE_EXPERIMENTAL_RISK: True},
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: "scope", ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
    )
    assert options is None
    assert errors == {ENABLE_EXPERIMENTAL_AC_OUTPUT: "invalid_boolean"}


def test_experimental_fields_appear_only_for_live_or_stored_scopes() -> None:
    assert (
        _experimental_fields(
            ConnectionOptions(),
            {ENABLE_EXPERIMENTAL_AC_OUTPUT: None, ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
            {},
        )
        == {}
    )
    live_fields = _experimental_fields(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: "scope", ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
        {},
    )
    assert len(live_fields) == 2
    stored_fields = _experimental_fields(
        ConnectionOptions(experimental_dc_output_scope="old-scope"),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: None, ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
        {},
    )
    assert len(stored_fields) == 2


def test_experimental_fields_keep_submitted_choices_after_flow_error() -> None:
    fields = _experimental_fields(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: "scope", ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: True},
    )
    ac_field = next(iter(fields))
    assert ac_field.default is True

    ineligible_fields = _experimental_fields(
        ConnectionOptions(),
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: None, ENABLE_EXPERIMENTAL_DC_OUTPUT: None},
        {ENABLE_EXPERIMENTAL_AC_OUTPUT: True},
    )
    assert next(iter(ineligible_fields)).default is True


@pytest.mark.parametrize(
    "reason",
    [
        "experimental_risk_not_acknowledged",
        "experimental_control_not_eligible",
    ],
)
def test_experimental_consent_errors_are_visible_at_form_level(reason: str) -> None:
    assert _visible_errors({ENABLE_EXPERIMENTAL_AC_OUTPUT: reason}) == {"base": reason}


def test_unrelated_options_errors_keep_their_field_attribution() -> None:
    errors = {CONF_STATUS_INTERVAL: "invalid_number"}
    assert _visible_errors(errors) == errors


def test_experimental_controls_have_section_translations_in_english_and_spanish() -> (
    None
):
    fields = {
        "enable_car_charger",
        "enable_experimental_ac_output",
        "enable_experimental_dc_output",
        "acknowledge_experimental_risk",
    }
    for language in ("en", "es"):
        path = (
            Path(__file__).parents[2]
            / "custom_components"
            / "allpowers_ble"
            / "translations"
            / f"{language}.json"
        )
        translation = json.loads(path.read_text(encoding="utf-8"))
        section = translation["options"]["step"]["init"]["sections"][
            "experimental_controls"
        ]
        assert section["name"]
        assert section["description"]
        assert fields <= set(section["data"])
        assert fields <= set(section["data_description"])


def test_community_car_charger_text_stays_in_the_experimental_section() -> None:
    translations_dir = (
        Path(__file__).parents[2]
        / "custom_components"
        / "allpowers_ble"
        / "translations"
    )
    english = json.loads((translations_dir / "en.json").read_text(encoding="utf-8"))
    english_section = english["options"]["step"]["init"]["sections"][
        "experimental_controls"
    ]
    english_label = english_section["data"]["enable_car_charger"]
    english_description = english_section["data_description"]["enable_car_charger"]

    community_files = sorted(
        path
        for path in translations_dir.glob("*.json")
        if path.stem not in {"en", "es"}
    )
    assert community_files
    for path in community_files:
        translation = json.loads(path.read_text(encoding="utf-8"))
        section = translation["options"]["step"]["init"]["sections"][
            "experimental_controls"
        ]
        assert section["data"]["enable_car_charger"]
        description = section["data_description"]["enable_car_charger"]
        assert section["data"]["enable_car_charger"] != english_label
        assert description != english_description


def test_experimental_section_description_applies_to_all_profiles() -> None:
    translations_dir = (
        Path(__file__).parents[2]
        / "custom_components"
        / "allpowers_ble"
        / "translations"
    )
    for language in ("en", "es"):
        translation = json.loads(
            (translations_dir / f"{language}.json").read_text(encoding="utf-8")
        )
        description = translation["options"]["step"]["init"]["sections"][
            "experimental_controls"
        ]["description"]
        assert "R1500" not in description
        assert "LITE" not in description


def _eligible_r1500_state() -> AllpowersSnapshot:
    fresh_settings = settings(
        hardware_version="0.1",
        raw_hardware_version=1,
        firmware_version="0.6",
        raw_firmware_version=6,
    )
    return replace(
        snapshot(settings_data=fresh_settings),
        model_identity="AP R1500 LITE",
        advertised_name="AP R1500 LITE",
        session_hardware_version="0.1",
        session_raw_hardware_version=1,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "es"])
async def test_every_options_section_and_field_has_a_label_where_ha_reads_it(
    language: str,
) -> None:
    """Home Assistant shows the raw key unless the label is under its section."""
    entry, _, _, _ = configured_entry(state=_eligible_r1500_state())
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry
    form = cast(Any, await flow.async_step_init())
    rendered = {
        section_key.key: {field.key for field in form_section.schema.schema}
        for section_key, form_section in form["data_schema"].schema.items()
    }
    assert set(rendered) == {
        "connection_health",
        "advanced_timing",
        "experimental_controls",
    }
    assert {
        ENABLE_EXPERIMENTAL_AC_OUTPUT,
        ENABLE_EXPERIMENTAL_DC_OUTPUT,
        ACKNOWLEDGE_EXPERIMENTAL_RISK,
    } <= rendered["experimental_controls"]

    path = (
        Path(__file__).parents[2]
        / "custom_components"
        / "allpowers_ble"
        / "translations"
        / f"{language}.json"
    )
    translation = json.loads(path.read_text(encoding="utf-8"))
    sections = translation["options"]["step"]["init"]["sections"]
    missing = {
        f"{section}.name"
        for section in rendered
        if not sections.get(section, {}).get("name")
    } | {
        f"{section}.data.{field}"
        for section, fields in rendered.items()
        for field in fields
        if not sections.get(section, {}).get("data", {}).get(field)
    }
    assert missing == set()


@pytest.mark.asyncio
async def test_options_form_resolves_scope_from_fresh_current_session_settings() -> (
    None
):
    entry, _, _, _ = configured_entry(state=_eligible_r1500_state())
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry
    assert (await flow.async_step_init())["type"] == "form"

    stale_entry, _, _, _ = configured_entry(state=snapshot(settings_age=700))
    stale_flow = flow_options.AllpowersOptionsFlow()
    cast(Any, stale_flow).config_entry = stale_entry
    assert (await stale_flow.async_step_init())["type"] == "form"


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime_data", [None, object()])
async def test_s300_options_hide_and_force_disable_car_charger(
    runtime_data: Any,
) -> None:
    entry = _config_entry(
        data={CONF_DEVICE_IDENTITY: "AP S300 V2.0"},
        options=ConnectionOptions().as_dict(),
    )
    if runtime_data is not None:
        entry.runtime_data = runtime_data
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry

    result = await flow.async_step_init()
    assert result["type"] == "form"
    schema = result["data_schema"]
    assert schema is not None
    assert len(schema.schema) == 2
    advanced_timing = next(
        value
        for key, value in schema.schema.items()
        if getattr(key, "key", None) == flow_options.SECTION_ADVANCED_TIMING
    )
    assert {key.key for key in advanced_timing.schema.schema} == {
        CONF_RECONNECT_MAX_DELAY,
        CONF_SETTINGS_STALE_TIMEOUT,
    }
    updated = await flow.async_step_init(
        {
            **ConnectionOptions().as_dict(),
            CONF_ENABLE_CAR_CHARGER: True,
            CONF_SETTINGS_KEEPALIVE: True,
        }
    )
    assert updated["type"] == "create_entry"
    assert updated["data"][CONF_ENABLE_CAR_CHARGER] is False
    assert updated["data"][CONF_SETTINGS_KEEPALIVE] is False


@pytest.mark.asyncio
async def test_s300_existing_car_charger_is_offered_only_for_withdrawal() -> None:
    entry = _config_entry(
        data={CONF_DEVICE_IDENTITY: "AP S300"},
        options=replace(ConnectionOptions(), enable_car_charger=True).as_dict(),
    )
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry
    result = await flow.async_step_init()
    assert result["data_schema"] is not None
    assert len(result["data_schema"].schema) == 3


@pytest.mark.asyncio
async def test_s300_existing_settings_keepalive_is_offered_only_for_withdrawal() -> (
    None
):
    entry = _config_entry(
        data={CONF_DEVICE_IDENTITY: "AP S300"},
        options=replace(
            ConnectionOptions(),
            settings_keepalive=True,
            settings_keepalive_interval=420,
        ).as_dict(),
    )
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry
    result = await flow.async_step_init()
    schema = result["data_schema"]
    assert schema is not None
    advanced_timing = next(
        value
        for key, value in schema.schema.items()
        if getattr(key, "key", None) == flow_options.SECTION_ADVANCED_TIMING
    )
    assert {key.key for key in advanced_timing.schema.schema} == {
        CONF_RECONNECT_MAX_DELAY,
        CONF_SETTINGS_STALE_TIMEOUT,
        CONF_SETTINGS_KEEPALIVE,
    }

    submitted = ConnectionOptions(
        settings_keepalive=False,
        settings_keepalive_interval=420,
    ).as_dict()
    submitted.pop(CONF_SETTINGS_KEEPALIVE_INTERVAL)
    updated = await flow.async_step_init(submitted)
    assert updated["type"] == "create_entry"
    assert updated["data"][CONF_SETTINGS_KEEPALIVE] is False
    assert updated["data"][CONF_SETTINGS_KEEPALIVE_INTERVAL] == 420


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["ALLPOWERS R600", "AP R1500 LITE", None])
async def test_non_s300_options_keep_car_charger(identity: str | None) -> None:
    entry = _config_entry(
        data={CONF_DEVICE_IDENTITY: identity}, options=ConnectionOptions().as_dict()
    )
    flow = flow_options.AllpowersOptionsFlow()
    cast(Any, flow).config_entry = entry
    result = await flow.async_step_init()
    assert result["data_schema"] is not None
    assert len(result["data_schema"].schema) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "minimum", "maximum"),
    [
        (CONF_STATUS_INTERVAL, 10, 120),
        (CONF_STALE_TIMEOUT, 15, 300),
        (CONF_WATCHDOG_TIMEOUT, 25, 600),
        (CONF_RECONNECT_MAX_DELAY, 5, 300),
        (CONF_SETTINGS_STALE_TIMEOUT, 60, 3600),
        (CONF_SETTINGS_KEEPALIVE_INTERVAL, 60, 540),
    ],
)
async def test_flow_and_runtime_accept_timing_boundaries(
    field: str, minimum: float, maximum: float
) -> None:
    for boundary in (minimum, maximum):
        values = ConnectionOptions().as_dict()
        values.update(
            {
                CONF_STATUS_INTERVAL: 20,
                CONF_STALE_TIMEOUT: 30,
                CONF_WATCHDOG_TIMEOUT: 45,
                CONF_SETTINGS_STALE_TIMEOUT: 600,
                CONF_SETTINGS_KEEPALIVE_INTERVAL: 540,
                CONF_SETTINGS_KEEPALIVE: False,
            }
        )
        values[field] = boundary
        if field == CONF_STATUS_INTERVAL:
            values[CONF_STALE_TIMEOUT] = max(30, boundary + 1)
            values[CONF_WATCHDOG_TIMEOUT] = max(45, values[CONF_STALE_TIMEOUT] + 1)
        elif field == CONF_STALE_TIMEOUT:
            values[CONF_STATUS_INTERVAL] = min(20, boundary - 1)
            values[CONF_WATCHDOG_TIMEOUT] = max(45, boundary + 1)
        elif field == CONF_WATCHDOG_TIMEOUT:
            values[CONF_STATUS_INTERVAL] = 10
            values[CONF_STALE_TIMEOUT] = 15
        options = ConnectionOptions.from_mapping(values)
        result = await _flow().async_step_init(values)
        assert result["type"] == "create_entry"
        assert result["data"] == options.as_dict()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("values", "errors", "message"),
    [
        (
            {CONF_STATUS_INTERVAL: 30, CONF_STALE_TIMEOUT: 30},
            {CONF_STALE_TIMEOUT: "stale_timeout_must_exceed_status_interval"},
            "stale_timeout must be greater than status_interval",
        ),
        (
            {CONF_STALE_TIMEOUT: 50, CONF_WATCHDOG_TIMEOUT: 50},
            {CONF_WATCHDOG_TIMEOUT: "watchdog_timeout_must_exceed_stale_timeout"},
            "watchdog_timeout must be greater than stale_timeout",
        ),
        (
            {
                CONF_SETTINGS_KEEPALIVE: True,
                CONF_SETTINGS_STALE_TIMEOUT: 540,
                CONF_SETTINGS_KEEPALIVE_INTERVAL: 540,
            },
            {
                CONF_SETTINGS_STALE_TIMEOUT: "settings_stale_timeout_must_exceed_keepalive_interval"
            },
            "settings_stale_timeout must be greater than settings_keepalive_interval when keepalive is enabled",
        ),
    ],
)
async def test_ordering_errors_match_runtime_and_flow(
    values: dict[str, Any], errors: dict[str, str], message: str
) -> None:
    submitted = ConnectionOptions().as_dict() | values
    result = await _flow().async_step_init(submitted)
    assert result["type"] == "form"
    assert result["errors"] == errors
    with pytest.raises(ValueError, match=".") as raised:
        ConnectionOptions.from_mapping(submitted)
    assert str(raised.value) == message


@pytest.mark.asyncio
@pytest.mark.parametrize("settings_stale", [540, 300])
async def test_keepalive_disabled_skips_only_its_ordering_rule(
    settings_stale: float,
) -> None:
    submitted = ConnectionOptions().as_dict() | {
        CONF_SETTINGS_KEEPALIVE: False,
        CONF_SETTINGS_KEEPALIVE_INTERVAL: 540,
        CONF_SETTINGS_STALE_TIMEOUT: settings_stale,
    }
    assert (
        ConnectionOptions.from_mapping(submitted).settings_stale_timeout
        == settings_stale
    )
    result = await _flow().async_step_init(submitted)
    assert result["type"] == "create_entry"


@pytest.mark.asyncio
async def test_multiple_errors_and_range_ordering_precedence() -> None:
    submitted = ConnectionOptions().as_dict() | {
        CONF_STATUS_INTERVAL: 9,
        CONF_STALE_TIMEOUT: 10,
        CONF_WATCHDOG_TIMEOUT: 10,
        CONF_SETTINGS_KEEPALIVE: True,
        CONF_SETTINGS_STALE_TIMEOUT: 60,
        CONF_SETTINGS_KEEPALIVE_INTERVAL: 60,
    }
    result = await _flow().async_step_init(submitted)
    assert result["errors"] == {
        CONF_STATUS_INTERVAL: "out_of_range",
        CONF_STALE_TIMEOUT: "out_of_range",
        CONF_WATCHDOG_TIMEOUT: "watchdog_timeout_must_exceed_stale_timeout",
        CONF_SETTINGS_STALE_TIMEOUT: "settings_stale_timeout_must_exceed_keepalive_interval",
    }
    with pytest.raises(ValueError, match=".") as raised:
        ConnectionOptions.from_mapping(submitted)
    assert str(raised.value) == "status_interval must be between 10 and 120"

    precedence = ConnectionOptions().as_dict() | {
        CONF_STATUS_INTERVAL: 10,
        CONF_STALE_TIMEOUT: 10,
    }
    result = await _flow().async_step_init(precedence)
    assert result["errors"] == {
        CONF_STALE_TIMEOUT: "stale_timeout_must_exceed_status_interval"
    }
    with pytest.raises(ValueError, match=".") as raised:
        ConnectionOptions.from_mapping(precedence)
    assert str(raised.value) == "stale_timeout must be between 15 and 300"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
async def test_nonfinite_is_semantic_range_error(value: float) -> None:
    submitted = ConnectionOptions().as_dict() | {
        CONF_STATUS_INTERVAL: value,
        CONF_STALE_TIMEOUT: 120,
        CONF_WATCHDOG_TIMEOUT: 150,
    }
    result = await _flow().async_step_init(submitted)
    assert result["type"] == "form"
    expected = {CONF_STATUS_INTERVAL: "out_of_range"}
    if value == float("inf"):
        expected[CONF_STALE_TIMEOUT] = "stale_timeout_must_exceed_status_interval"
    assert result["errors"] == expected
    with pytest.raises(ValueError, match="status_interval must be between 10 and 120"):
        ConnectionOptions.from_mapping(submitted)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        (CONF_STATUS_INTERVAL, 9),
        (CONF_STATUS_INTERVAL, 121),
        (CONF_STALE_TIMEOUT, 14),
        (CONF_STALE_TIMEOUT, 301),
        (CONF_WATCHDOG_TIMEOUT, 24),
        (CONF_WATCHDOG_TIMEOUT, 601),
        (CONF_RECONNECT_MAX_DELAY, 4),
        (CONF_RECONNECT_MAX_DELAY, 301),
        (CONF_SETTINGS_STALE_TIMEOUT, 59),
        (CONF_SETTINGS_STALE_TIMEOUT, 3601),
        (CONF_SETTINGS_KEEPALIVE_INTERVAL, 59),
        (CONF_SETTINGS_KEEPALIVE_INTERVAL, 541),
    ],
)
async def test_out_of_range_is_rejected_by_both_entry_points(
    field: str, value: float
) -> None:
    submitted = ConnectionOptions().as_dict() | {field: value}
    if field == CONF_STATUS_INTERVAL:
        submitted[CONF_STALE_TIMEOUT] = 150
        submitted[CONF_WATCHDOG_TIMEOUT] = 200
    elif field == CONF_STALE_TIMEOUT:
        submitted[CONF_STATUS_INTERVAL] = 10
        submitted[CONF_WATCHDOG_TIMEOUT] = 400 if value > 300 else 45
    elif field == CONF_WATCHDOG_TIMEOUT:
        submitted[CONF_STATUS_INTERVAL] = 10
        submitted[CONF_STALE_TIMEOUT] = 15
    result = await _flow().async_step_init(submitted)
    assert result["type"] == "form"
    assert result["errors"] == {field: "out_of_range"}
    with pytest.raises(ValueError, match="."):
        ConnectionOptions.from_mapping(submitted)


@pytest.mark.asyncio
async def test_changed_shared_bounds_reach_flow_and_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        cast(Any, flow_options.TIMING_BOUNDS),
        CONF_STATUS_INTERVAL,
        (22, 120),
    )
    flow = _flow()
    cast(Any, flow.config_entry).options = ConnectionOptions(
        status_interval=22
    ).as_dict()
    submitted = ConnectionOptions(status_interval=21).as_dict()
    result = await flow.async_step_init(submitted)
    assert result["errors"] == {CONF_STATUS_INTERVAL: "out_of_range"}
    with pytest.raises(ValueError, match="."):
        ConnectionOptions.from_mapping(submitted)


@pytest.mark.asyncio
async def test_parse_errors_precede_semantic_errors_and_runtime_is_strict() -> None:
    submitted = ConnectionOptions().as_dict() | {
        CONF_STATUS_INTERVAL: "broken",
        CONF_STALE_TIMEOUT: 1,
    }
    result = await _flow().async_step_init(submitted)
    assert result["errors"] == {CONF_STATUS_INTERVAL: "invalid_number"}
    with pytest.raises(ValueError, match="could not convert string to float"):
        ConnectionOptions.from_mapping(submitted)
