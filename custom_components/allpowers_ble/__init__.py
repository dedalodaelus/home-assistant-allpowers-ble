"""The ALLPOWERS BLE Home Assistant integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.helpers import config_validation as cv

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import AllpowersConfigEntry

from .const import (
    CONFIG_ENTRY_MINOR_VERSION,
    CONFIG_ENTRY_VERSION,
    CONF_DEVICE_IDENTITY,
    CONF_DEVICE_IDENTITY_CONFLICT,
    CONF_DEVICE_NAME,
    CONF_ENTITY_ID_PREFIX,
    CONF_PASSIVE_ADDRESS,
    CONF_PREVIOUS_REGISTRY_ID,
    CONF_REGISTRY_ID,
    CONF_REPLACE_DEVICE,
    DOMAIN,
)
from .device_client.model_support import (
    canonical_model_identity,
    has_specific_model_identity,
    identify_model,
)
from .device_client.options import ConnectionOptions
from .repairs import (
    ISSUE_INVALID_MIGRATION,
    AllpowersRepairsManager,
    async_create_unload_failed_issue,
    async_delete_unload_failed_issue,
    async_delete_runtime_task_issue,
    async_mark_setup_cleanup_failed,
    async_observe_unload_result,
    async_unload_block_reason,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Register integration actions and authenticated opt-in HIL commands."""
    del config
    from .actions import async_register as async_register_actions
    from .hil.probe import async_register as async_register_probe
    from .hil.capabilities import async_register as async_register_capabilities
    from .hil.write import async_register as async_register_write
    from .hil.trace import async_register

    async_register_actions(hass)
    await async_register(hass)
    await async_register_probe(hass)
    await async_register_capabilities(hass)
    await async_register_write(hass)
    return True


PLATFORMS: tuple[Platform, ...] = (
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.BUTTON,
    Platform.NUMBER,
)


def _migrated_identity_from_display_name(name: str) -> str:
    """Trust only specific legacy names from protocol families not rejected here."""
    if has_specific_model_identity(name) and identify_model(name).supported:
        return name.strip()
    return ""


async def async_migrate_entry(hass: HomeAssistant, entry: AllpowersConfigEntry) -> bool:
    """Migrate old config entries to the latest supported schema."""
    if entry.version > CONFIG_ENTRY_VERSION or (
        entry.version == CONFIG_ENTRY_VERSION
        and entry.minor_version > CONFIG_ENTRY_MINOR_VERSION
    ):
        _LOGGER.error(
            "Cannot migrate config entry %s: unsupported future version %s.%s",
            entry.entry_id,
            entry.version,
            entry.minor_version,
        )
        return False

    if (
        entry.version == CONFIG_ENTRY_VERSION
        and entry.minor_version == CONFIG_ENTRY_MINOR_VERSION
    ):
        _delete_migration_issue(hass, entry)
        return True

    if entry.version == CONFIG_ENTRY_VERSION and entry.minor_version == 1:
        migrated_data = dict(entry.data)
        stored_name_value = migrated_data.get(CONF_DEVICE_NAME)
        stored_name = stored_name_value if isinstance(stored_name_value, str) else ""
        migrated_data[CONF_DEVICE_IDENTITY] = _migrated_identity_from_display_name(
            stored_name
        )
        hass.config_entries.async_update_entry(
            entry,
            data=migrated_data,
            version=CONFIG_ENTRY_VERSION,
            minor_version=CONFIG_ENTRY_MINOR_VERSION,
        )
        _LOGGER.info(
            "Migrated config entry %s from version 1.1 to %s.%s",
            entry.entry_id,
            CONFIG_ENTRY_VERSION,
            CONFIG_ENTRY_MINOR_VERSION,
        )
        _delete_migration_issue(hass, entry)
        return True

    if entry.version == 1 and entry.minor_version == 0:
        try:
            migrated_options = ConnectionOptions.from_mapping(entry.options).as_dict()
        except (TypeError, ValueError) as ex:
            _LOGGER.error(
                "Cannot migrate config entry %s from version 1.0: invalid options (%s)",
                entry.entry_id,
                ex,
            )
            _create_migration_issue(hass, entry)
            return False

        migrated_data = dict(entry.data)
        if CONF_ADDRESS in migrated_data:
            migrated_data[CONF_ADDRESS] = str(migrated_data[CONF_ADDRESS]).upper()
        if CONF_DEVICE_NAME in migrated_data:
            migrated_data[CONF_DEVICE_NAME] = (
                str(migrated_data[CONF_DEVICE_NAME])
                if isinstance(migrated_data[CONF_DEVICE_NAME], str)
                else ""
            )
        stored_name_value = migrated_data.get(CONF_DEVICE_NAME)
        stored_name = stored_name_value if isinstance(stored_name_value, str) else ""
        migrated_data[CONF_DEVICE_IDENTITY] = _migrated_identity_from_display_name(
            stored_name
        )

        hass.config_entries.async_update_entry(
            entry,
            data=migrated_data,
            options=migrated_options,
            version=CONFIG_ENTRY_VERSION,
            minor_version=CONFIG_ENTRY_MINOR_VERSION,
        )
        _LOGGER.info(
            "Migrated config entry %s from version 1.0 to %s.%s",
            entry.entry_id,
            CONFIG_ENTRY_VERSION,
            CONFIG_ENTRY_MINOR_VERSION,
        )
        _delete_migration_issue(hass, entry)
        return True

    _LOGGER.error(
        "Cannot migrate config entry %s: unsupported version %s.%s",
        entry.entry_id,
        entry.version,
        entry.minor_version,
    )
    return False


def _identity_persistence_callbacks(
    hass: Any,
    entry: Any,
    config_data: dict[str, Any],
    config_title: str,
) -> tuple[Callable[[str], None], Callable[[bool], None]]:
    def callback_is_current() -> bool:
        runtime_data = getattr(entry, "runtime_data", None)
        return runtime_data is None or runtime_data.config_data is config_data

    def persist_model_identity(identity: str) -> None:
        if (
            not callback_is_current()
            or entry.data != config_data
            or entry.title != config_title
        ):
            return
        if entry.data.get(CONF_DEVICE_IDENTITY) == identity:
            return
        config_data[CONF_DEVICE_IDENTITY] = identity
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_DEVICE_IDENTITY: identity},
        )

    def persist_identity_conflict(conflicted: bool) -> None:
        if (
            not callback_is_current()
            or entry.data != config_data
            or entry.title != config_title
        ):
            return
        if entry.data.get(CONF_DEVICE_IDENTITY_CONFLICT, False) == conflicted:
            return
        config_data[CONF_DEVICE_IDENTITY_CONFLICT] = conflicted
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_DEVICE_IDENTITY_CONFLICT: conflicted},
        )

    return persist_model_identity, persist_identity_conflict


def _passive_hint_persistence_callback(
    hass: Any,
    entry: Any,
    config_data: dict[str, Any],
    config_title: str,
    address: str,
) -> Callable[[bool], None]:
    """Persist only this entry's address-scoped acquisition hint."""
    normalized_address = address.upper()

    def persist_passive_hint(active: bool) -> None:
        if entry.data != config_data or entry.title != config_title:
            return
        current_hint = entry.data.get(CONF_PASSIVE_ADDRESS)
        if active:
            if current_hint == normalized_address:
                return
            config_data[CONF_PASSIVE_ADDRESS] = normalized_address
            updated_data = {**entry.data, CONF_PASSIVE_ADDRESS: normalized_address}
        else:
            if (
                not isinstance(current_hint, str)
                or current_hint.upper() != normalized_address
            ):
                return
            config_data.pop(CONF_PASSIVE_ADDRESS, None)
            updated_data = dict(entry.data)
            updated_data.pop(CONF_PASSIVE_ADDRESS, None)
        hass.config_entries.async_update_entry(entry, data=updated_data)

    return persist_passive_hint


def _create_setup_client(
    hass: HomeAssistant,
    entry: AllpowersConfigEntry,
    *,
    address: str,
    advertised_name: str,
    stored_identity: str,
    identity_conflicted: bool,
    options: ConnectionOptions,
    persist_identity: Callable[[str], None],
    persist_conflict: Callable[[bool], None],
    persist_passive_hint: Callable[[bool], None],
) -> Any:
    from .client import AllpowersBLEClient

    passive_address = entry.data.get(CONF_PASSIVE_ADDRESS)
    passive_hint = (
        isinstance(passive_address, str) and passive_address.upper() == address.upper()
    )
    return AllpowersBLEClient(
        hass=hass,
        address=address,
        advertised_name=advertised_name,
        device_identity=stored_identity,
        identity_conflicted=identity_conflicted,
        passive_hint=passive_hint,
        passive_hint_callback=persist_passive_hint,
        model_identity_callback=persist_identity,
        identity_conflict_callback=persist_conflict,
        options=options,
        config_entry_id=entry.entry_id,
    )


def _create_setup_repairs(
    hass: HomeAssistant, entry: AllpowersConfigEntry, client: Any, coordinator: Any
) -> None:
    initial_snapshot = client.snapshot()
    repairs = AllpowersRepairsManager(
        hass,
        entry_id=entry.entry_id,
        entry_title=entry.title,
        initial_snapshot=initial_snapshot,
    )
    coordinator.set_repairs_manager(repairs)
    repairs.evaluate(initial_snapshot, status_is_fresh=initial_snapshot.connected)


def _make_advertisement_callback(client: Any) -> Callable[[Any, Any], None]:
    def advertisement_callback(service_info: Any, change: Any) -> None:
        del change
        client.update_advertisement(service_info)

    return advertisement_callback


async def _cleanup_failed_setup(
    hass: HomeAssistant,
    entry: AllpowersConfigEntry,
    coordinator: Any,
    *,
    forwarding_started: bool,
    unsubscribe_advertisement: Callable[[], None],
) -> None:
    try:
        coordinator.revoke_write_authority()
        if forwarding_started and not await hass.config_entries.async_unload_platforms(
            entry, PLATFORMS
        ):
            _LOGGER.error(
                "Failed to unload partially initialized platforms for "
                "config entry %s; restart Home Assistant",
                entry.entry_id,
            )
            async_mark_setup_cleanup_failed(hass, entry)
    except Exception:
        async_mark_setup_cleanup_failed(hass, entry)
        raise
    finally:
        try:
            await coordinator.async_shutdown()
        except Exception, asyncio.CancelledError:
            async_mark_setup_cleanup_failed(hass, entry)
            raise
        finally:
            unsubscribe_advertisement()
            if forwarding_started:
                del entry.runtime_data


async def async_setup_entry(hass: HomeAssistant, entry: AllpowersConfigEntry) -> bool:
    """Set up an ALLPOWERS BLE device from a config entry."""
    from homeassistant.components import bluetooth
    from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError

    from .const import CONF_DEVICE_NAME, INITIAL_DATA_TIMEOUT
    from .coordinator import AllpowersCoordinator, AllpowersRuntimeData
    from .device_client.options import ConnectionOptions

    if async_unload_block_reason(hass, entry):
        raise HomeAssistantError(
            "Restart Home Assistant before setting up this entry: "
            "previous platform cleanup did not complete"
        )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    advertisement_unsubscribe: Callable[[], None] | None = None

    def _unsubscribe_advertisement() -> None:
        nonlocal advertisement_unsubscribe
        if advertisement_unsubscribe is not None:
            advertisement_unsubscribe()
            advertisement_unsubscribe = None

    entry.async_on_unload(_unsubscribe_advertisement)

    while True:
        address = str(entry.data[CONF_ADDRESS]).upper()
        config_data = dict(entry.data)
        config_title = entry.title
        config_options = dict(entry.options)
        options = ConnectionOptions.from_mapping(config_options)
        stored_name = entry.data.get(CONF_DEVICE_NAME)
        stored_identity = entry.data.get(CONF_DEVICE_IDENTITY)
        stored_identity = stored_identity if isinstance(stored_identity, str) else ""
        stored_model_identity = canonical_model_identity(stored_identity)
        rejected_stored_identity = bool(
            stored_model_identity
            and not identify_model(stored_model_identity).supported
        )
        persist_identity, persist_conflict = _identity_persistence_callbacks(
            hass, entry, config_data, config_title
        )
        persist_passive_hint = _passive_hint_persistence_callback(
            hass, entry, config_data, config_title, address
        )

        if rejected_stored_identity:
            persist_conflict(True)

        initial_device = bluetooth.async_ble_device_from_address(
            hass, address, connectable=True
        )
        if initial_device is None:
            raise ConfigEntryNotReady(
                f"No connectable Bluetooth path found for {address}"
            )

        client = _create_setup_client(
            hass,
            entry,
            address=address,
            advertised_name=str(stored_name or entry.title),
            stored_identity=stored_identity,
            identity_conflicted=bool(
                entry.data.get(CONF_DEVICE_IDENTITY_CONFLICT, False)
                or rejected_stored_identity
            ),
            options=options,
            persist_identity=persist_identity,
            persist_conflict=persist_conflict,
            persist_passive_hint=persist_passive_hint,
        )
        coordinator = AllpowersCoordinator(hass, entry, client)
        _create_setup_repairs(hass, entry, client, coordinator)

        advertisement_unsubscribe = bluetooth.async_register_callback(
            hass,
            _make_advertisement_callback(client),
            BluetoothCallbackMatcher(address=address),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )

        setup_complete = False
        forwarding_started = False
        try:
            await coordinator.async_start()
            try:
                await coordinator.async_wait_ready(INITIAL_DATA_TIMEOUT)
            except TimeoutError as ex:
                if entry.data != config_data or entry.title != config_title:
                    continue
                raise ConfigEntryNotReady(
                    "Current-session readiness was not established within the "
                    f"setup timeout for {address}"
                ) from ex

            while entry.options != config_options:
                config_options = dict(entry.options)
                await coordinator.async_apply_options(
                    ConnectionOptions.from_mapping(config_options)
                )

            if entry.data != config_data or entry.title != config_title:
                continue

            if CONF_PREVIOUS_REGISTRY_ID in entry.data:
                from .registry import async_apply_registry_transition

                async_apply_registry_transition(hass, entry)
                if config_data[CONF_REPLACE_DEVICE]:
                    config_data[CONF_ENTITY_ID_PREFIX] = config_data[CONF_REGISTRY_ID]
                config_data.pop(CONF_PREVIOUS_REGISTRY_ID)
                config_data.pop(CONF_REPLACE_DEVICE)
                hass.config_entries.async_update_entry(entry, data=dict(config_data))

            entry.runtime_data = AllpowersRuntimeData(
                client=client,
                coordinator=coordinator,
                config_data=config_data,
                config_title=config_title,
            )

            async def _async_stop(
                _event: Any, *, active_coordinator: AllpowersCoordinator = coordinator
            ) -> None:
                await active_coordinator.async_shutdown()

            entry.async_on_unload(
                hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
            )
            forwarding_started = True
            await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
            async_delete_unload_failed_issue(hass, entry)
            setup_complete = True
            return True
        finally:
            if not setup_complete:
                await _cleanup_failed_setup(
                    hass,
                    entry,
                    coordinator,
                    forwarding_started=forwarding_started,
                    unsubscribe_advertisement=_unsubscribe_advertisement,
                )


async def _async_update_listener(
    hass: HomeAssistant, entry: AllpowersConfigEntry
) -> None:
    """Apply options live, or schedule one reload for changed runtime config."""
    from homeassistant.config_entries import ConfigEntryState

    from .device_client.options import ConnectionOptions

    if async_unload_block_reason(hass, entry):
        return
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        if entry.state is not ConfigEntryState.SETUP_IN_PROGRESS:
            hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    if runtime.reload_pending:
        return
    if entry.data != runtime.config_data or entry.title != runtime.config_title:
        runtime.reload_pending = True
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    await runtime.coordinator.async_apply_options(
        ConnectionOptions.from_mapping(entry.options)
    )


async def async_unload_entry(hass: HomeAssistant, entry: AllpowersConfigEntry) -> bool:
    """Unload an ALLPOWERS BLE config entry and release its connection slot."""
    async_observe_unload_result(hass, entry)
    try:
        entry.runtime_data.coordinator.revoke_write_authority()
        unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        if unloaded:
            await entry.runtime_data.coordinator.async_shutdown()
    except Exception:
        async_create_unload_failed_issue(hass, entry)
        raise
    finally:
        from .hil.trace import clear_entry_capture
        from .hil.write import store as hil_write_store

        clear_entry_capture(hass, entry.entry_id)
        hil_write_store(hass).revoke_entry(entry.entry_id)
    if not unloaded:
        _LOGGER.error(
            "Platform unload failed for config entry %s; restart Home Assistant "
            "before reloading or reconfiguring this entry",
            entry.entry_id,
        )
        async_create_unload_failed_issue(hass, entry)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: AllpowersConfigEntry) -> None:
    """Delete persistent setup and runtime Repairs when the entry is removed."""
    _delete_migration_issue(hass, entry)
    async_delete_unload_failed_issue(hass, entry)
    async_delete_runtime_task_issue(hass, entry)


def _migration_issue_id(entry: AllpowersConfigEntry) -> str:
    return f"{entry.entry_id}_{ISSUE_INVALID_MIGRATION}"


def _create_migration_issue(hass: HomeAssistant, entry: AllpowersConfigEntry) -> None:
    try:
        from homeassistant.helpers import issue_registry as ir
    except ModuleNotFoundError:
        return

    ir.async_create_issue(
        hass,
        DOMAIN,
        _migration_issue_id(entry),
        issue_domain=DOMAIN,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_INVALID_MIGRATION,
        translation_placeholders={"entry_title": entry.title},
        learn_more_url=(
            "https://github.com/dedalodaelus/home-assistant-allpowers-ble"
            "/blob/main/docs/troubleshooting.md#home-assistant-repairs"
        ),
    )


def _delete_migration_issue(hass: HomeAssistant, entry: AllpowersConfigEntry) -> None:
    try:
        from homeassistant.helpers import issue_registry as ir
    except ModuleNotFoundError:
        return

    ir.async_delete_issue(hass, DOMAIN, _migration_issue_id(entry))
