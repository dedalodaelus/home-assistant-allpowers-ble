"""Pure Reconfigure policy for known passive station addresses."""

from __future__ import annotations

import pytest
from homeassistant.const import CONF_ADDRESS

from custom_components.allpowers_ble._config_flow.discovery import _candidate_probe_name
from custom_components.allpowers_ble._config_flow.reconfigure import (
    build_reconfigure_entry_updates,
    candidate_is_known_passive,
    updated_passive_address,
)
from custom_components.allpowers_ble.const import (
    CONF_DEVICE_CHANGE,
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_NAME,
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_PASSIVE_ADDRESS,
    CONF_REGISTRY_ID,
)

from tests._config_flow.support import _config_entry
from tests.helpers import FakeHass


@pytest.mark.parametrize(
    (
        "address",
        "current_address",
        "name",
        "discovered",
        "identity",
        "hint",
        "same_device",
        "rollback",
        "expected",
    ),
    [
        ("AA", "AA", "AP S700 V2.0", True, "", None, False, False, True),
        ("AA", "AA", "ALLPOWERS R600", True, "AP S700 V2.0", None, False, False, True),
        ("AA", "AA", "ALLPOWERS R600", True, "", None, False, False, False),
        ("AA", "AA", "", False, "", "AA", False, False, True),
        ("BB", "AA", "", False, "AP S700 V2.0", "", True, False, True),
        ("BB", "AA", "ALLPOWERS R600", True, "AP S700 V2.0", "", True, False, False),
        ("AA", "BB", "", False, "", "BB", True, True, False),
        ("AA", "BB", "", False, "", "AA", True, True, True),
    ],
)
def test_candidate_is_known_passive_uses_ordered_evidence(
    address: str,
    current_address: str,
    name: str,
    discovered: bool,
    identity: str,
    hint: str | None,
    same_device: bool,
    rollback: bool,
    expected: bool,
) -> None:
    assert (
        candidate_is_known_passive(
            address=address,
            current_address=current_address,
            discovery_name=name,
            was_discovered=discovered,
            stored_identity=identity,
            passive_address=hint,
            same_device=same_device,
            rollback=rollback,
        )
        is expected
    )


@pytest.mark.parametrize(
    (
        "current",
        "candidate",
        "existing",
        "candidate_passive",
        "current_passive",
        "same_address",
        "expected",
    ),
    [
        ("AA", "BB", None, True, False, False, "BB"),
        ("AA", "BB", None, False, True, False, "AA"),
        ("AA", "AA", "AA", False, False, True, None),
        ("AA", "AA", "aa", False, False, True, None),
        ("AA", "AA", None, True, False, True, None),
        ("AA", "AA", "AA", True, False, True, "AA"),
        ("AA", "BB", "OLD", False, False, False, "OLD"),
        ("AA", "BB", "BB", False, False, False, None),
        ("AA", "BB", "BB", False, True, False, "AA"),
    ],
)
def test_updated_passive_address_tracks_only_confirmed_acquisition(
    current: str,
    candidate: str,
    existing: str | None,
    candidate_passive: bool,
    current_passive: bool,
    same_address: bool,
    expected: str | None,
) -> None:
    result = updated_passive_address(
        existing=existing,
        current_address=current,
        candidate_address=candidate,
        candidate_passive=candidate_passive,
        current_passive=current_passive,
        same_address=same_address,
    )
    assert result == expected


@pytest.mark.parametrize(
    (
        "name",
        "address",
        "current_address",
        "choice",
        "current_name",
        "identity",
        "expected",
        "rollback",
    ),
    [
        ("AP S700 V2.0", "AA", "AA", None, "Home", "", "AP S700 V2.0", False),
        (None, "AA", "AA", None, "Home", "AP S700 V2.0", "AP S700 V2.0", False),
        (
            None,
            "BB",
            "AA",
            "same_device",
            "Home",
            "AP S700 V2.0",
            "AP S700 V2.0",
            False,
        ),
        (
            None,
            "BB",
            "AA",
            "replacement",
            "AP S700 V2.0",
            "AP S700 V2.0",
            "ALLPOWERS",
            False,
        ),
        (None, "BB", "AA", None, "AP S700", "", "ALLPOWERS", False),
        (None, "BB", "AA", None, "ALLPOWERS R600", "", "ALLPOWERS R600", False),
        (None, "AA", "BB", "same_device", "Home", "AP S700 V2.0", "ALLPOWERS", True),
    ],
)
def test_candidate_probe_name_uses_only_valid_candidate_evidence(
    name: str | None,
    address: str,
    current_address: str,
    choice: str | None,
    current_name: str,
    identity: str,
    expected: str,
    rollback: bool,
) -> None:
    user_input = {} if choice is None else {CONF_DEVICE_CHANGE: choice}
    assert (
        _candidate_probe_name(
            name,
            address=address,
            current_address=current_address,
            user_input=user_input,
            current_name=current_name,
            stored_identity=identity,
            rollback=rollback,
        )
        == expected
    )


def test_updated_passive_address_preserves_source_during_replacement() -> None:
    assert (
        updated_passive_address(
            existing="AA",
            current_address="AA",
            candidate_address="BB",
            candidate_passive=True,
            current_passive=True,
            same_address=False,
            preserve_current=True,
        )
        == "AA"
    )


def test_reconfigure_persists_candidate_passive_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _config_entry(
        title="ALLPOWERS R600 EEFF",
        data={
            CONF_ADDRESS: "AA",
            CONF_DEVICE_NAME: "ALLPOWERS R600",
            CONF_DEVICE_IDENTITY: "ALLPOWERS R600",
            CONF_REGISTRY_ID: "registry-id",
        },
        unique_id="AA",
    )
    monkeypatch.setattr(
        "custom_components.allpowers_ble._config_flow.reconfigure.async_registry_transition_conflicts",
        lambda *args: False,
    )

    _, updates, error = build_reconfigure_entry_updates(
        FakeHass(),
        entry,
        address="BB",
        current_address="AA",
        device_name="AP S700 V2.0",
        discovery_name="AP S700 V2.0",
        was_discovered=True,
        pending_transition=False,
        user_input={CONF_DEVICE_CHANGE: "same_device"},
        candidate_passive=True,
    )

    assert error is None
    assert updates[CONF_PASSIVE_ADDRESS] == "BB"
    assert updates[CONF_DEVICE_IDENTITY] == "AP S700 V2.0"
    assert updates[CONF_DEVICE_IDENTITY_CONFLICT] is False
