"""Authorization and privacy checks for the authenticated HIL capability endpoint."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble.hil.capabilities import ws_capabilities
from custom_components.allpowers_ble import coordinator as coordinator_module
from custom_components.allpowers_ble.coordinator import AllpowersCoordinator
from custom_components.allpowers_ble.device_client.models import ConnectedRoute
from custom_components.allpowers_ble.device_client.decisions.transactions import (
    PendingOutputTransaction,
    PendingSettingsTransaction,
    TransactionPhase,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol import StateUnavailableError
from tests._client_runtime.support import (
    _emit_fake_callback,
    connect_client_with_fake_transport,
    make_client,
)
from tests._support.capabilities import capability_summary
from tests.ha_stubs import FakeClient
from tests.helpers import FakeHass


def _invoke_capability_handler(
    hass: Any, connection: Any, message: dict[str, Any]
) -> Awaitable[None]:
    handler = cast(
        Callable[[HomeAssistant, Any, dict[str, Any]], Awaitable[None]],
        ws_capabilities,
    )
    return handler(cast(HomeAssistant, hass), connection, message)


class _Connection:
    def __init__(self, *, is_admin: bool = True) -> None:
        self.user = SimpleNamespace(is_admin=is_admin)
        self.errors: list[tuple[Any, ...]] = []
        self.results: list[tuple[Any, ...]] = []

    def send_error(self, *args: Any) -> None:
        self.errors.append(args)

    def send_result(self, *args: Any) -> None:
        self.results.append(args)


class _Entries:
    def __init__(self, *entries: Any) -> None:
        self.entries = {entry.entry_id: entry for entry in entries}

    def async_get_entry(self, entry_id: str) -> Any:
        return self.entries.get(entry_id)


def _entry(
    *,
    domain: str = "allpowers_ble",
    state: ConfigEntryState = ConfigEntryState.LOADED,
    runtime_data: Any = None,
) -> Any:
    return SimpleNamespace(
        entry_id="private-entry",
        domain=domain,
        state=state,
        runtime_data=runtime_data,
    )


@pytest.mark.asyncio
async def test_capability_endpoint_denies_non_admin_unknown_and_unready_entries() -> (
    None
):
    loaded = _entry()
    wrong_domain = _entry(domain="other")
    unloaded = _entry(state=ConfigEntryState.NOT_LOADED, runtime_data=object())
    hass = SimpleNamespace(config_entries=_Entries(loaded, wrong_domain, unloaded))
    msg = {"id": 9, "entry_id": "private-entry"}

    cases = (
        (_Connection(is_admin=False), msg, "unauthorized"),
        (_Connection(), {"id": 9, "entry_id": "missing"}, "not_found"),
        (_Connection(), {"id": 9, "entry_id": "private-entry"}, "not_ready"),
        (_Connection(), {"id": 9, "entry_id": "other-entry"}, "not_found"),
    )
    hass.config_entries.entries["other-entry"] = wrong_domain
    for connection, request, expected_code in cases:
        await _invoke_capability_handler(hass, connection, request)
        assert connection.errors[0][1:] == (
            expected_code,
            "HIL capability request rejected",
        )
        assert connection.results == []


@pytest.mark.asyncio
async def test_capability_endpoint_returns_only_bounded_fresh_runtime_facts() -> None:
    settings = SimpleNamespace(
        hardware_version="0.3",
        raw_hardware_version=3,
        firmware_version="2.1",
        raw_firmware_version=0x21,
    )
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            model_identity="R600",
            identity_conflicted=False,
            session_hardware_version=None,
            session_raw_hardware_version=None,
            settings=settings,
            status=SimpleNamespace(
                ac_enabled=True, dc_enabled=False, light_enabled=True
            ),
        ),
        settings_are_fresh=True,
        status_is_fresh=True,
        connected=True,
    )
    client = SimpleNamespace(
        options=SimpleNamespace(
            enable_car_charger=True,
            settings_keepalive=False,
            settings_keepalive_interval=540,
            settings_stale_timeout=600,
        ),
        active_session_generation=7,
        observed_route="active_proxy",
        session_status_notification_count=12,
        has_pending_transaction=True,
        write_authority_revoked=False,
        snapshot=lambda: coordinator.data,
        diagnostic_summary=lambda: capability_summary(
            generation=7,
            logical_connected=True,
            transport_connected=True,
            status_fresh=True,
            settings_fresh=True,
            route="active_proxy",
            status_notifications=12,
            pending=True,
        ),
    )
    entry = _entry(runtime_data=SimpleNamespace(coordinator=coordinator, client=client))
    hass = SimpleNamespace(config_entries=_Entries(entry))
    connection = _Connection()

    await _invoke_capability_handler(
        hass, connection, {"id": 12, "entry_id": "private-entry"}
    )

    assert connection.errors == []
    assert connection.results[0][0] == 12
    result = connection.results[0][1]
    assert result["schema_version"] == 2
    assert result["features"]["ac_output"] == {
        "physical_presence": "unknown",
        "production_authorized": True,
        "candidate_hil_eligible": False,
        "runtime_ready": False,
    }
    assert result["hardware_revision"] == "0.3"
    assert result["raw_hardware_revision"] == 3
    assert result["firmware_revision"] == "2.1"
    assert result["raw_firmware_revision"] == 0x21
    assert result["session_generation"] == 7
    assert result["observed_route"] == "active_proxy"
    assert result["status_notification_count"] == 12
    assert result["output_states"] == {
        "ac_output": True,
        "dc_output": False,
        "light_output": True,
    }
    assert result["settings_options"] == {
        "keepalive_enabled": False,
        "keepalive_interval_seconds": 540,
        "stale_timeout_seconds": 600,
    }
    assert result["pending_transaction"] is True
    assert result["capabilities"]["car_charger_enabled"] is True
    assert entry.entry_id not in str(result)

    await _invoke_capability_handler(
        hass, connection, {"id": 14, "entry_id": "private-entry"}
    )
    assert connection.results[-1][1]["status_notification_count"] == 12


@pytest.mark.asyncio
async def test_capability_endpoint_does_not_expose_notification_count_without_session() -> (
    None
):
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            model_identity="R600",
            identity_conflicted=False,
            session_hardware_version=None,
            session_raw_hardware_version=None,
            settings=None,
            status=None,
        ),
        settings_are_fresh=False,
        status_is_fresh=False,
        connected=False,
    )
    client = SimpleNamespace(
        options=SimpleNamespace(
            enable_car_charger=False,
            settings_keepalive=False,
            settings_keepalive_interval=540,
            settings_stale_timeout=600,
        ),
        active_session_generation=None,
        observed_route="unverified",
        session_status_notification_count=0,
        has_pending_transaction=False,
        write_authority_revoked=False,
        snapshot=lambda: coordinator.data,
        diagnostic_summary=lambda: capability_summary(
            generation=None,
            logical_connected=False,
            transport_connected=False,
            status_fresh=False,
            settings_fresh=False,
            route=None,
            status_notifications=None,
        ),
    )
    entry = _entry(runtime_data=SimpleNamespace(coordinator=coordinator, client=client))
    connection = _Connection()
    await _invoke_capability_handler(
        SimpleNamespace(config_entries=_Entries(entry)),
        connection,
        {"id": 15, "entry_id": "private-entry"},
    )
    assert connection.results[0][1]["session_generation"] is None
    assert connection.results[0][1]["status_notification_count"] is None


@pytest.mark.asyncio
async def test_capability_endpoint_filters_invalid_or_stale_revisions() -> None:
    settings = SimpleNamespace(
        hardware_version="private-hardware-string",
        raw_hardware_version=999,
        firmware_version="3.4.5.6.7",
        raw_firmware_version=-1,
    )
    coordinator = SimpleNamespace(
        data=SimpleNamespace(
            model_identity="Unknown model",
            identity_conflicted=True,
            session_hardware_version="1." + "2" * 500,
            session_raw_hardware_version=True,
            settings=settings,
            status=None,
        ),
        settings_are_fresh=False,
        status_is_fresh=False,
        connected=False,
    )
    client = SimpleNamespace(
        options=SimpleNamespace(
            enable_car_charger=False,
            settings_keepalive=False,
            settings_keepalive_interval=540,
            settings_stale_timeout=600,
        ),
        active_session_generation=True,
        has_pending_transaction=False,
        write_authority_revoked=False,
        snapshot=lambda: coordinator.data,
        diagnostic_summary=lambda: capability_summary(
            generation=True,
            logical_connected=False,
            transport_connected=False,
            status_fresh=False,
            settings_fresh=False,
            route=None,
            status_notifications=0,
        ),
    )
    entry = _entry(runtime_data=SimpleNamespace(coordinator=coordinator, client=client))
    hass = SimpleNamespace(config_entries=_Entries(entry))
    connection = _Connection()

    await _invoke_capability_handler(
        hass, connection, {"id": 13, "entry_id": "private-entry"}
    )

    result = connection.results[0][1]
    assert result["hardware_revision"] is None
    assert result["raw_hardware_revision"] is None
    assert result["firmware_revision"] is None
    assert result["raw_firmware_revision"] is None
    assert result["session_generation"] is None
    assert result["settings_fresh"] is False
    assert result["output_states"] == {
        "ac_output": None,
        "dc_output": None,
        "light_output": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("clock_values", "expected_fresh"),
    (
        ((100.0,), True),
        ((110.0,), True),
        ((111.0,), False),
        ((100.0, 100.0, 111.0), True),
    ),
)
async def test_capability_endpoint_samples_client_clock_once(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    clock_values: tuple[float, ...],
    expected_fresh: bool,
) -> None:
    """Both telemetry projections use one client/coordinator time sample."""
    clock = [100.0]
    client = make_client(ConnectionOptions(stale_timeout=10, settings_stale_timeout=10))
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    _emit_fake_callback(transport, status_frame)
    _emit_fake_callback(transport, settings_frame)

    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    hass = FakeHass()
    coordinator = AllpowersCoordinator(hass, entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    clock_reads = 0

    def controlled_clock() -> float:
        nonlocal clock_reads
        clock_reads += 1
        return clock_values[min(clock_reads - 1, len(clock_values) - 1)]

    monkeypatch.setattr(coordinator_module, "monotonic", controlled_clock)
    monkeypatch.setattr(client, "_loop_time", controlled_clock)
    connection = _Connection()
    await _invoke_capability_handler(
        SimpleNamespace(config_entries=_Entries(entry)),
        connection,
        {"id": 17, "entry_id": entry.entry_id},
    )

    result = connection.results[0][1]
    if result["status_fresh"]:
        status = client.snapshot().status
        assert status is not None
        assert result["output_states"] == {
            "ac_output": status.ac_enabled,
            "dc_output": status.dc_enabled,
            "light_output": status.light_enabled,
        }
    else:
        assert result["output_states"] == {
            "ac_output": None,
            "dc_output": None,
            "light_output": None,
        }
    assert result["status_fresh"] is expected_fresh
    assert result["settings_fresh"] is expected_fresh
    assert clock_reads == 1


@pytest.mark.asyncio
async def test_capability_endpoint_readiness_uses_live_session_authority(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Pending, revoked, missing-generation and dropped-transport states gate readiness."""
    clock = [100.0]
    client = make_client()
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    _emit_fake_callback(transport, status_frame)
    _emit_fake_callback(transport, settings_frame)
    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    coordinator = AllpowersCoordinator(FakeHass(), entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    hass = SimpleNamespace(config_entries=_Entries(entry))
    connection = _Connection()

    async def request() -> dict[str, Any]:
        await _invoke_capability_handler(
            hass, connection, {"id": 18, "entry_id": entry.entry_id}
        )
        return connection.results[-1][1]

    fresh = await request()
    assert fresh["status_fresh"] is True
    client._connected_route = (
        0,
        ConnectedRoute("active_proxy", "esphome", "esphome_scanner_binding"),
    )
    old_route = await request()
    assert old_route["observed_route"] == "unverified"
    client._connected_route = (
        1,
        ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
    )
    current_route = await request()
    assert current_route["observed_route"] == "local_adapter"
    client._pending_output_transaction = PendingOutputTransaction(
        session_generation=1,
        source_version=client._status_version,
        target_dc=True,
        target_ac=True,
        target_light=True,
        sent_monotonic=clock[0],
        confirm_deadline_monotonic=clock[0] + 10,
        phase=TransactionPhase.AWAITING_CONFIRMATION,
    )
    pending = await request()
    assert pending["pending_transaction"] is True
    assert pending["status_fresh"] is True
    assert all(not feature["runtime_ready"] for feature in pending["features"].values())
    assert pending["output_states"]["ac_output"] is not None

    client._pending_output_transaction = None
    assert client._settings is not None
    client._pending_settings_transaction = PendingSettingsTransaction(
        session_generation=1,
        source_version=client._settings_version,
        target=client._settings,
        sent_monotonic=clock[0],
        confirm_deadline_monotonic=clock[0] + 10,
        phase=TransactionPhase.AWAITING_CONFIRMATION,
    )
    settings_pending = await request()
    assert settings_pending["pending_transaction"] is True
    assert settings_pending["status_fresh"] is True
    assert all(
        not feature["runtime_ready"]
        for feature in settings_pending["features"].values()
    )

    client._pending_settings_transaction = None
    client._identity_conflicted = True
    conflict = await request()
    assert conflict["identity_conflicted"] is True
    assert all(
        not feature["runtime_ready"] for feature in conflict["features"].values()
    )

    client._identity_conflicted = False
    client.revoke_write_authority()
    revoked = await request()
    assert revoked["status_fresh"] is True
    assert revoked["features"]["ac_output"]["runtime_ready"] is False
    assert revoked["features"]["telemetry"]["runtime_ready"] is True

    client._active_session_generation = None
    generationless = await request()
    assert generationless["connected"] is False
    assert generationless["session_generation"] is None
    assert generationless["status_notification_count"] is None
    assert all(value is None for value in generationless["output_states"].values())
    assert all(
        not feature["runtime_ready"] for feature in generationless["features"].values()
    )

    client._active_session_generation = 1
    transport.is_connected = False
    dropped = await request()
    assert dropped["connected"] is False
    assert dropped["observed_route"] == "unverified"
    assert dropped["output_states"]["ac_output"] is None
    assert all(not feature["runtime_ready"] for feature in dropped["features"].values())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_timeout", "settings_timeout", "now", "status_fresh", "settings_fresh"),
    (
        (10, 20, 110.0, True, True),
        (10, 20, 111.0, False, True),
        (10, 20, 121.0, False, False),
        (20, 10, 110.0, True, True),
        (20, 10, 111.0, True, False),
        (20, 10, 121.0, False, False),
    ),
)
async def test_capability_endpoint_projects_independent_freshness_domains(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
    status_timeout: int,
    settings_timeout: int,
    now: float,
    status_fresh: bool,
    settings_fresh: bool,
) -> None:
    """Status and settings expiry independently gate their response fields."""
    clock = [100.0]
    client = make_client(
        ConnectionOptions(
            stale_timeout=status_timeout,
            settings_stale_timeout=settings_timeout,
        )
    )
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    _emit_fake_callback(transport, status_frame)
    _emit_fake_callback(transport, settings_frame)
    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    coordinator = AllpowersCoordinator(FakeHass(), entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    clock_reads = 0

    def controlled_clock() -> float:
        nonlocal clock_reads
        clock_reads += 1
        return now

    monkeypatch.setattr(coordinator_module, "monotonic", controlled_clock)
    monkeypatch.setattr(client, "_loop_time", controlled_clock)
    connection = _Connection()
    await _invoke_capability_handler(
        SimpleNamespace(config_entries=_Entries(entry)),
        connection,
        {"id": 19, "entry_id": entry.entry_id},
    )

    result = connection.results[0][1]
    assert result["status_fresh"] is status_fresh
    assert result["settings_fresh"] is settings_fresh
    assert result["firmware_revision"] == ("0xAF" if settings_fresh else None)
    assert result["raw_firmware_revision"] == (0xAF if settings_fresh else None)
    status = client.snapshot().status
    expected_ac_output = None
    if status_fresh:
        assert status is not None
        expected_ac_output = status.ac_enabled
    assert result["output_states"]["ac_output"] is expected_ac_output
    assert result["features"]["telemetry"]["runtime_ready"] is status_fresh
    assert result["features"]["ac_output"]["runtime_ready"] is status_fresh
    assert result["features"]["eco_mode"]["runtime_ready"] is settings_fresh
    assert clock_reads == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("group", ["output", "settings"])
async def test_capability_endpoint_keeps_silent_expiry_blocked_until_new_telemetry(
    group: str,
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """Expired ambiguity remains visible to guided HIL until a fresh packet."""
    from custom_components.allpowers_ble.device_client import transactions

    clock = [100.0]
    client = make_client(ConnectionOptions())
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    monkeypatch.setattr(client, "_schedule_status_refresh", lambda: None)
    _emit_fake_callback(transport, status_frame)
    _emit_fake_callback(transport, settings_frame)
    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    coordinator = AllpowersCoordinator(FakeHass(), entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    hass = SimpleNamespace(config_entries=_Entries(entry))
    connection = _Connection()

    async def request() -> dict[str, Any]:
        await _invoke_capability_handler(
            hass, connection, {"id": 20, "entry_id": entry.entry_id}
        )
        return connection.results[-1][1]

    pending_deadline: float
    if group == "output":
        status = client.snapshot().status
        assert status is not None
        await client.async_set_ac(not status.ac_enabled)
        output_pending = client._pending_output_transaction
        assert output_pending is not None
        pending_deadline = output_pending.confirm_deadline_monotonic
    else:
        settings = client.snapshot().settings
        assert settings is not None
        await client.async_set_eco(not settings.eco_enabled)
        settings_pending = client._pending_settings_transaction
        assert settings_pending is not None
        pending_deadline = settings_pending.confirm_deadline_monotonic
    transactions._expire_confirmation_deadlines(client, pending_deadline + 0.001)
    expired = await request()
    assert expired["pending_transaction"] is True
    assert all(not facts["runtime_ready"] for facts in expired["features"].values())

    _emit_fake_callback(
        transport,
        status_frame if group == "output" else settings_frame,
    )
    recovered = await request()
    assert recovered["pending_transaction"] is False
    assert recovered["features"]["telemetry"]["runtime_ready"] is True


@pytest.mark.asyncio
async def test_capability_response_does_not_authorize_later_output_write(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """A ready response is observational; client write preflight remains live."""
    clock = [100.0]
    client = make_client(ConnectionOptions(stale_timeout=10))
    transport = FakeClient()
    await connect_client_with_fake_transport(client, transport, monkeypatch, clock)
    _emit_fake_callback(transport, status_frame)
    _emit_fake_callback(transport, settings_frame)
    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    coordinator = AllpowersCoordinator(FakeHass(), entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    connection = _Connection()
    await _invoke_capability_handler(
        SimpleNamespace(config_entries=_Entries(entry)),
        connection,
        {"id": 20, "entry_id": entry.entry_id},
    )
    assert connection.results[0][1]["features"]["ac_output"]["runtime_ready"] is True

    writes_before = list(transport.writes)
    clock[0] = 111.0
    with pytest.raises(StateUnavailableError, match="fresh status"):
        await client.async_set_ac(True)
    assert transport.writes == writes_before


@pytest.mark.asyncio
async def test_capability_endpoint_tracks_route_after_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    """A new session reports only its own route and telemetry generation."""
    client = make_client()
    routes = iter(
        (
            ConnectedRoute("local_adapter", "bluez", "bluez_device_path"),
            ConnectedRoute("active_proxy", "esphome", "esphome_scanner_binding"),
        )
    )
    client._route_provider = lambda _: next(routes)
    clock = [100.0]
    first_transport = FakeClient()
    await connect_client_with_fake_transport(
        client, first_transport, monkeypatch, clock
    )
    _emit_fake_callback(first_transport, status_frame)
    _emit_fake_callback(first_transport, settings_frame)
    entry = SimpleNamespace(
        domain="allpowers_ble",
        entry_id="entry-id",
        title="ALLPOWERS R600",
        data={"address": "AA:BB:CC:DD:EE:FF"},
        state=ConfigEntryState.LOADED,
        runtime_data=None,
    )
    coordinator = AllpowersCoordinator(FakeHass(), entry, client)  # type: ignore[arg-type]
    entry.runtime_data = SimpleNamespace(client=client, coordinator=coordinator)
    hass = SimpleNamespace(config_entries=_Entries(entry))
    connection = _Connection()

    async def request() -> dict[str, Any]:
        await _invoke_capability_handler(
            hass, connection, {"id": 21, "entry_id": entry.entry_id}
        )
        return connection.results[-1][1]

    first = await request()
    assert first["session_generation"] == 1
    assert first["observed_route"] == "local_adapter"
    await client._disconnect_client()
    second_transport = FakeClient()
    await connect_client_with_fake_transport(
        client, second_transport, monkeypatch, clock
    )

    before_telemetry = await request()
    assert before_telemetry["session_generation"] == 2
    assert before_telemetry["observed_route"] == "active_proxy"
    assert before_telemetry["output_states"] == {
        "ac_output": None,
        "dc_output": None,
        "light_output": None,
    }
    _emit_fake_callback(second_transport, status_frame)
    _emit_fake_callback(second_transport, settings_frame)
    after_telemetry = await request()
    assert after_telemetry["session_generation"] == 2
    assert after_telemetry["observed_route"] == "active_proxy"
    assert after_telemetry["output_states"]["ac_output"] is not None
