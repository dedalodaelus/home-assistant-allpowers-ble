"""Entity availability and command-error boundary regressions."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble import entity, select, switch
from custom_components.allpowers_ble.device_client.confirmation import ConfirmedOutcome
from custom_components.allpowers_ble.device_client.model_support import ModelFeature
from custom_components.allpowers_ble.protocol import StateUnavailableError
from custom_components.allpowers_ble.device_client.models import CommandUnconfirmedError
from tests.helpers import configured_entry


@pytest.mark.asyncio
async def test_base_entity_availability_and_eco_error_wrapping() -> None:
    entry, client, _, _ = configured_entry()
    dynamic_entry = cast(Any, entry)
    assert entity.AllpowersStatusEntity(dynamic_entry, "status").available
    assert entity.AllpowersSettingsEntity(dynamic_entry, "settings").available
    assert entity.AllpowersOutputControlEntity(dynamic_entry, "ac_output").available
    assert entity.AllpowersSettingsControlEntity(dynamic_entry, "eco_mode").available
    assert entity.feature_is_production_authorized(
        entry.runtime_data.coordinator, "settings_keepalive"
    )
    assert not entity.feature_is_production_authorized(
        entry.runtime_data.coordinator, "unrecognized_feature"
    )

    eco = select.AllpowersEcoTimeoutSelect(cast(Any, entry))
    client.errors["set_eco_timeout"] = StateUnavailableError(
        "stale settings", reason="stale_telemetry"
    )
    with pytest.raises(HomeAssistantError) as error_info:
        await eco.async_select_option("one_hour")
    assert getattr(error_info.value, "translation_key", None) == "command_stale_state"
    assert isinstance(error_info.value.__cause__, StateUnavailableError)


@pytest.mark.asyncio
async def test_entity_command_error_boundary_preserves_cancellation() -> None:
    entry, client, _, _ = configured_entry()
    work_mode = select.AllpowersWorkModeSelect(cast(Any, entry))
    cast(Any, client.errors)["set_work_mode"] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await work_mode.async_select_option("fast")


@pytest.mark.asyncio
async def test_switch_without_confirmed_feature_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, _, _, _ = configured_entry()
    output = switch.AllpowersOutputSwitch(
        cast(Any, entry), switch.SWITCH_DESCRIPTIONS[0]
    )
    monkeypatch.setattr(switch, "model_feature_for_entity_key", lambda key: None)

    with pytest.raises(ValueError, match="does not expose a confirmed control"):
        await output.async_set_and_confirm(True)


@pytest.mark.asyncio
async def test_switch_confirmed_action_returns_outcome_for_its_feature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, _, _ = configured_entry()
    output = switch.AllpowersOutputSwitch(
        cast(Any, entry), switch.SWITCH_DESCRIPTIONS[0]
    )
    calls: list[tuple[ModelFeature, bool]] = []

    async def execute(feature: ModelFeature, enabled: bool) -> ConfirmedOutcome:
        calls.append((feature, enabled))
        return ConfirmedOutcome.CONFIRMED

    monkeypatch.setattr(client, "async_execute_confirmed", execute, raising=False)

    result = await output.async_set_and_confirm(True)

    assert result == {"outcome": "confirmed"}
    assert calls == [(ModelFeature.AC_OUTPUT, True)]


@pytest.mark.asyncio
async def test_confirmed_selectors_map_options_and_return_outcomes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, _, _ = configured_entry()
    work_mode = select.AllpowersWorkModeSelect(cast(Any, entry))
    eco_timeout = select.AllpowersEcoTimeoutSelect(cast(Any, entry))
    calls: list[tuple[ModelFeature, Any]] = []

    async def execute(feature: ModelFeature, value: Any) -> ConfirmedOutcome:
        calls.append((feature, value))
        return ConfirmedOutcome.CONFIRMED

    monkeypatch.setattr(client, "async_execute_confirmed", execute, raising=False)

    work_result = await work_mode.async_select_and_confirm("fast")
    timeout_result = await eco_timeout.async_select_and_confirm("two_hours")

    assert work_result == {"outcome": "confirmed"}
    assert timeout_result == {"outcome": "confirmed"}
    assert calls == [
        (ModelFeature.WORK_MODE, select.WORK_MODE_FROM_OPTION["fast"]),
        (ModelFeature.ECO_TIMEOUT, 2),
    ]


@pytest.mark.asyncio
async def test_confirmed_selectors_translate_unknown_options_without_writes() -> None:
    entry, _, _, _ = configured_entry()
    selectors = (
        select.AllpowersWorkModeSelect(cast(Any, entry)),
        select.AllpowersEcoTimeoutSelect(cast(Any, entry)),
    )

    for selector in selectors:
        with pytest.raises(HomeAssistantError) as error_info:
            await selector.async_select_and_confirm("unknown")
        assert getattr(error_info.value, "translation_key", None) == (
            "command_unsupported"
        )


@pytest.mark.asyncio
async def test_switch_confirmed_action_translates_uncertain_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry, client, _, _ = configured_entry()
    output = switch.AllpowersOutputSwitch(
        cast(Any, entry), switch.SWITCH_DESCRIPTIONS[0]
    )

    async def execute(feature: ModelFeature, enabled: bool) -> ConfirmedOutcome:
        del feature, enabled
        raise CommandUnconfirmedError("timeout")

    monkeypatch.setattr(client, "async_execute_confirmed", execute, raising=False)

    with pytest.raises(HomeAssistantError) as error_info:
        await output.async_set_and_confirm(True)
    assert getattr(error_info.value, "translation_key", None) == (
        "confirmation_timeout"
    )


def test_translated_command_error_legacy_runtime_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class LegacyHomeAssistantError(RuntimeError):
        def __init__(self, *args: object, **kwargs: object) -> None:
            if kwargs:
                raise TypeError("legacy")
            super().__init__(*args)

    monkeypatch.setattr(entity, "HomeAssistantError", LegacyHomeAssistantError)
    error = entity._translated_command_error("command_transport")
    assert isinstance(error, LegacyHomeAssistantError)
    assert str(error) == "command_transport"


def test_raise_command_error_branches_for_cancelled_and_transport_base() -> None:
    with pytest.raises(asyncio.CancelledError):
        entity.raise_command_error(cast(Any, asyncio.CancelledError()))

    with pytest.raises(HomeAssistantError) as error_info:
        entity.raise_command_error(client_module.AllpowersClientError("ble failure"))
    assert getattr(error_info.value, "translation_key", None) == "command_transport"
    assert isinstance(error_info.value.__cause__, client_module.AllpowersClientError)

    with pytest.raises(HomeAssistantError) as error_info:
        entity.raise_command_error(
            StateUnavailableError(
                "Write authority was revoked for this runtime", reason="revoked"
            )
        )
    assert getattr(error_info.value, "translation_key", None) == (
        "command_runtime_revoked"
    )
    assert isinstance(error_info.value.__cause__, StateUnavailableError)


def test_identical_state_error_text_maps_by_typed_reason() -> None:
    for reason, expected in (
        ("confirmation_pending", "command_unconfirmed"),
        ("stale_telemetry", "command_stale_state"),
        ("disconnected", "command_disconnected"),
    ):
        with pytest.raises(HomeAssistantError) as error_info:
            entity.raise_command_error(
                StateUnavailableError("same diagnostic", reason=cast(Any, reason))
            )
        assert getattr(error_info.value, "translation_key", None) == expected


def test_state_error_reason_fallback_is_conservative() -> None:
    from typing import cast

    for error in (
        StateUnavailableError("reworded wording"),
        StateUnavailableError("reworded wording", reason=cast(Any, "unknown")),
    ):
        with pytest.raises(HomeAssistantError) as error_info:
            entity.raise_command_error(error)
        assert getattr(error_info.value, "translation_key", None) == (
            "command_stale_state"
        )
        assert error_info.value.__cause__ is error


@pytest.mark.parametrize(
    ("reason", "translation_key"),
    [
        ("timeout", "confirmation_timeout"),
        ("contradictory", "confirmation_contradicted"),
        ("disconnected", "confirmation_disconnected"),
        ("send_failed", "confirmation_send_failed"),
    ],
)
def test_uncertain_confirmation_errors_have_distinct_translation_keys(
    reason: str, translation_key: str
) -> None:
    with pytest.raises(HomeAssistantError) as error_info:
        entity.raise_command_error(CommandUnconfirmedError(reason))
    assert getattr(error_info.value, "translation_key", None) == translation_key
    assert isinstance(error_info.value.__cause__, CommandUnconfirmedError)


def test_command_unconfirmed_error_rejects_unknown_reason() -> None:
    with pytest.raises(ValueError, match="Unsupported command outcome: unknown"):
        CommandUnconfirmedError("unknown")
