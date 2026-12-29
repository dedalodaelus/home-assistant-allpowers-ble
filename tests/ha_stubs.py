"""Minimal dependency stubs for fast unit tests without Home Assistant installed."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
import datetime as dt
from enum import Enum
import json
from types import ModuleType
import sys
import time
from typing import Any, Generic, Protocol, TypeVar, TypedDict


class FakeBleakError(Exception):
    """Synthetic bleak error used by transport tests."""


class FakeCharacteristic:
    """Synthetic GATT characteristic with configurable properties."""

    def __init__(
        self, properties: tuple[str, ...] = ("write-without-response",)
    ) -> None:
        self.properties = list(properties)


class FakeDevice:
    """Synthetic BLE device."""


class FakeClient:
    """Small BleakClient replacement recording writes."""

    def __init__(self) -> None:
        self.is_connected = True
        self.writes: list[bytes] = []
        self.write_responses: list[bool] = []
        self.disconnect_calls = 0
        self.raise_on_write: Exception | None = None
        self.services: Any = None
        self.notification_callback: Callable[..., None] | None = None

    async def write_gatt_char(
        self,
        characteristic: object,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        del characteristic
        if self.raise_on_write is not None:
            raise self.raise_on_write
        self.writes.append(bytes(data))
        self.write_responses.append(response)

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.is_connected = False

    async def start_notify(
        self,
        characteristic: object,
        callback: Callable[..., None],
    ) -> None:
        del characteristic
        self.notification_callback = callback


class _StrEnum(str, Enum):
    """Small string enum base for Home Assistant constants."""


class Platform(_StrEnum):
    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    SWITCH = "switch"
    SELECT = "select"
    BUTTON = "button"
    NUMBER = "number"


class EntityCategory(_StrEnum):
    CONFIG = "config"
    DIAGNOSTIC = "diagnostic"


class UnitOfTime(_StrEnum):
    MINUTES = "min"
    SECONDS = "s"


class UnitOfPower(_StrEnum):
    WATT = "W"


class SensorDeviceClass(_StrEnum):
    BATTERY = "battery"
    DURATION = "duration"
    POWER = "power"
    SIGNAL_STRENGTH = "signal_strength"


class SensorStateClass(_StrEnum):
    MEASUREMENT = "measurement"
    TOTAL_INCREASING = "total_increasing"


class BinarySensorDeviceClass(_StrEnum):
    BATTERY_CHARGING = "battery_charging"
    CONNECTIVITY = "connectivity"
    POWER = "power"


class ButtonDeviceClass(_StrEnum):
    RESTART = "restart"


class NumberMode(_StrEnum):
    BOX = "box"


class IssueSeverity(_StrEnum):
    CRITICAL = "critical"
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, kw_only=True)
class _EntityDescription:
    key: str
    translation_key: str | None = None
    icon: str | None = None
    device_class: Any = None
    entity_category: Any = None
    entity_registry_enabled_default: bool = True


@dataclass(frozen=True, kw_only=True)
class SensorEntityDescription(_EntityDescription):
    """Sensor description stub."""

    native_unit_of_measurement: Any = None
    state_class: Any = None
    suggested_display_precision: int | None = None


class BinarySensorEntityDescription(_EntityDescription):
    """Binary sensor description stub."""


class SwitchEntityDescription(_EntityDescription):
    """Switch description stub."""


class _Entity:
    """Entity base with the few attributes exercised by unit tests."""

    hass: Any

    @property
    def suggested_object_id(self) -> str | None:
        return getattr(self, "_attr_name", None)


class SensorEntity(_Entity):
    pass


class BinarySensorEntity(_Entity):
    pass


class SwitchEntity(_Entity):
    pass


class ButtonEntity(_Entity):
    pass


class SelectEntity(_Entity):
    pass


class NumberEntity(_Entity):
    pass


T = TypeVar("T")


class ConfigEntryState(Enum):
    NOT_LOADED = "not_loaded"
    SETUP_IN_PROGRESS = "setup_in_progress"
    LOADED = "loaded"
    SETUP_RETRY = "setup_retry"
    SETUP_ERROR = "setup_error"
    FAILED_UNLOAD = "failed_unload"
    UNLOAD_IN_PROGRESS = "unload_in_progress"


class ConfigEntry(Generic[T]):
    """Config entry stub with runtime data and unload callbacks."""

    def __init__(
        self,
        *,
        title: str = "ALLPOWERS R600",
        data: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
        entry_id: str = "entry-id",
        version: int = 1,
        minor_version: int = 1,
        unique_id: str | None = None,
    ) -> None:
        self.title = title
        self.data = dict(data or {})
        self.options = dict(options or {})
        self.entry_id = entry_id
        self.version = version
        self.minor_version = minor_version
        self.unique_id = unique_id
        self.state = ConfigEntryState.NOT_LOADED
        self.runtime_data: T
        self.update_listeners: list[Callable[..., Any]] = []
        self._unload_callbacks: list[Callable[..., Any]] = []
        self._state_callbacks: list[Callable[..., Any]] = []

    def async_on_state_change(self, func: Callable[..., Any]) -> Callable[[], None]:
        self._state_callbacks.append(func)
        return lambda: self._state_callbacks.remove(func)

    def async_on_unload(self, func: Callable[..., Any]) -> None:
        self._unload_callbacks.append(func)

    def add_update_listener(self, listener: Callable[..., Any]) -> Callable[[], None]:
        self.update_listeners.append(listener)
        return lambda: self.update_listeners.remove(listener)


class _FlowBase:
    """Config-flow helpers returning Home Assistant-like result dictionaries."""

    hass: HomeAssistant

    def __init_subclass__(cls, *, domain: str | None = None, **kwargs: Any) -> None:
        del domain
        super().__init_subclass__(**kwargs)

    async def async_set_unique_id(
        self,
        unique_id: str,
        *,
        raise_on_progress: bool = True,
    ) -> None:
        del raise_on_progress
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self, *, reload_on_update: bool = True) -> None:
        del reload_on_update
        return None

    def _abort_if_unique_id_mismatch(self) -> None:
        return None

    def _async_current_ids(self, *, include_ignore: bool) -> set[str]:
        del include_ignore
        return set()

    def _get_reconfigure_entry(self) -> ConfigEntry[Any]:
        entry = getattr(self, "_reconfigure_entry", None)
        if entry is None:
            raise RuntimeError("Reconfigure entry is not set")
        return entry

    def _set_confirm_only(self) -> None:
        self.confirm_only = True

    def async_abort(self, *, reason: str) -> dict[str, Any]:
        return {"type": "abort", "reason": reason}

    def async_show_form(
        self,
        *,
        step_id: str,
        data_schema: Any,
        errors: Mapping[str, str] | None = None,
        description_placeholders: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        return {
            "type": "form",
            "step_id": step_id,
            "data_schema": data_schema,
            "errors": dict(errors or {}),
            "description_placeholders": dict(description_placeholders or {}),
        }

    def async_create_entry(
        self,
        *,
        title: str | None = None,
        data: Mapping[str, Any],
        description: str | None = None,
        description_placeholders: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        return {"type": "create_entry", "title": title, "data": dict(data)}

    def async_update_and_abort(
        self,
        entry: ConfigEntry[Any],
        *,
        data_updates: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
        unique_id: str | None = None,
        title: str | None = None,
        reason: str = "reconfigure_successful",
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if unique_id is not None:
            updates["unique_id"] = unique_id
        if title is not None:
            updates["title"] = title
        if data is not None or data_updates is not None:
            updates["data"] = dict(
                data if data is not None else entry.data | dict(data_updates or {})
            )
        self.hass.config_entries.async_update_entry(entry, **updates)
        return self.async_abort(reason=reason)


class ConfigFlow(_FlowBase):
    def async_create_entry(  # type: ignore[override]
        self, *, title: str, options: Any = None, **kw: Any
    ) -> dict[str, Any]:
        result = super().async_create_entry(title=title, **kw)
        return result if options is None else {**result, "options": dict(options)}


class OptionsFlow(_FlowBase):
    config_entry: ConfigEntry[Any]


ConfigFlowResult = dict[str, Any]


class section:
    """Minimal data-entry section wrapper used by config/option forms."""

    def __init__(self, schema: Any, options: Mapping[str, Any] | None = None) -> None:
        self.schema = schema
        self.options = dict(options or {})


class HomeAssistantError(RuntimeError):
    def __init__(
        self,
        *args: object,
        translation_domain: str | None = None,
        translation_key: str | None = None,
        translation_placeholders: Mapping[str, str] | None = None,
    ) -> None:
        args = args or ((translation_key,) if translation_key is not None else ())
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = (
            dict(translation_placeholders) if translation_placeholders else None
        )


class ConfigEntryNotReady(RuntimeError):
    pass


class _ConfigEntriesManager(Protocol):
    def async_update_entry(self, entry: ConfigEntry[Any], **updates: Any) -> None: ...


class HomeAssistant:
    config_entries: _ConfigEntriesManager


def callback(func: T) -> T:
    return func


class DataUpdateCoordinator(Generic[T]):
    """Push coordinator stub."""

    def __init__(
        self,
        hass: Any,
        logger: Any,
        *,
        config_entry: ConfigEntry[Any],
        name: str,
        update_interval: Any,
        always_update: bool,
    ) -> None:
        del logger, name, update_interval, always_update
        self.hass = hass
        self.config_entry = config_entry
        self.data: T
        self.update_count = 0

    def async_set_updated_data(self, data: T) -> None:
        self.data = data
        self.update_count += 1

    async def async_shutdown(self) -> None:
        self._shutdown_requested = True


C = TypeVar("C")


class CoordinatorEntity(Generic[C], _Entity):
    def __init__(self, coordinator: C) -> None:
        self.coordinator = coordinator
        self.hass = getattr(coordinator, "hass", None)


class DeviceInfo(TypedDict, total=False):
    identifiers: set[tuple[str, str]]
    connections: set[tuple[str, str]]
    manufacturer: str
    model: str
    name: str
    hw_version: str
    sw_version: str


@dataclass
class DeviceEntry:
    name: str | None = None
    model: str | None = None
    manufacturer: str | None = None


class EmptyRegistry:
    """Empty registry for adapter tests not exercising registry records."""

    entities: dict[str, Any] = {}

    def async_get_device_by_identifier(
        self, identifier: tuple[str, str], config_entry_id: str
    ) -> None:
        del identifier, config_entry_id

    def async_get_device_by_connection(
        self, connection: tuple[str, str], config_entry_id: str
    ) -> None:
        del connection, config_entry_id

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> None:
        del domain, platform, unique_id


def _empty_registry(hass: Any) -> EmptyRegistry:
    del hass
    return EmptyRegistry()


def _empty_registry_entries(registry: Any, config_entry_id: str) -> list[Any]:
    del registry, config_entry_id
    return []


def _select_selector(config: dict[str, Any]) -> Any:
    import voluptuous as vol

    return vol.In(config["options"])


@dataclass
class BluetoothServiceInfoBleak:
    name: str | None
    address: str
    rssi: int | None = None
    service_uuids: list[str] | tuple[str, ...] = ()
    connectable: bool = True
    manufacturer_data: dict[int, bytes] | None = None
    service_data: dict[str, bytes] | None = None
    source: str = "local"
    device: Any = None
    advertisement: Any = None
    time: float = 0
    tx_power: int | None = None


class BluetoothScanningMode(_StrEnum):
    PASSIVE = "passive"


class BluetoothCallbackMatcher(dict[str, Any]):
    pass


class _Required:
    def __init__(self, key: str, default: Any = None) -> None:
        self.key = key
        self.default = default

    def __hash__(self) -> int:
        return hash((self.key, self.default))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Required) and (self.key, self.default) == (
            other.key,
            other.default,
        )


class _Schema:
    def __init__(self, schema: Mapping[Any, Any]) -> None:
        self.schema = dict(schema)

    def __call__(self, value: Any) -> Any:
        return value


class _Range:
    def __init__(self, *, min: float | None = None, max: float | None = None) -> None:
        self.min = min
        self.max = max


class _In:
    def __init__(self, container: Any) -> None:
        self.container = container


async def _async_request_active_scan(hass: Any) -> None: ...


def _async_ble_device_from_address(
    hass: Any, address: str, connectable: bool = True
) -> FakeDevice:
    return FakeDevice()


def _async_discovered_service_info(hass: Any, connectable: bool = True) -> list[Any]:
    return []


def _async_register_callback(
    hass: Any, callback: Callable[..., Any], match_dict: Any, mode: Any
) -> Callable[[], None]:
    return lambda: None


async def _establish_connection(*args: Any, **kwargs: Any) -> FakeClient:
    del args, kwargs
    return FakeClient()


def _async_redact_data(data: Any, to_redact: set[str]) -> Any:
    if isinstance(data, dict):
        return {
            key: "**REDACTED**"
            if key in to_redact
            else _async_redact_data(item, to_redact)
            for key, item in data.items()
        }
    if isinstance(data, list):
        return [_async_redact_data(item, to_redact) for item in data]
    return data


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _as_utc(dattim: dt.datetime) -> dt.datetime:
    if dattim.tzinfo is None:
        return dattim.replace(tzinfo=dt.UTC)
    return dattim.astimezone(dt.UTC)


def _utc_from_timestamp(value: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(value, tz=dt.UTC)


def _config_entry_only_config_schema(domain: str) -> _Schema:
    return _Schema({domain: _Schema({})})


def _get_default_time_zone() -> dt.tzinfo:
    return dt.UTC


def _set_default_time_zone(time_zone: dt.tzinfo) -> None:
    del time_zone


def _create_eager_task(coro: Any) -> asyncio.Task[Any]:
    return asyncio.create_task(coro)


def _get_scheduled_timer_handles(loop: asyncio.AbstractEventLoop) -> list[Any]:
    del loop
    return []


def _json_loads(obj: str | bytes) -> Any:
    return json.loads(obj)


def _json_loads_object(obj: str | bytes) -> dict[str, Any]:
    result = json.loads(obj)
    return result if isinstance(result, dict) else {}


def _load_yaml_dict(fname: str) -> dict[str, Any]:
    del fname
    return {}


def _log_exception(format_err: Any, *args: Any) -> None:
    del format_err, args


def _time_tracker_timestamp() -> float:
    return _utcnow().timestamp()


@dataclass
class _IssueRecord:
    issue_id: str
    translation_key: str
    is_fixable: bool


class _IssueRegistry:
    def __init__(self) -> None:
        self.issues: dict[tuple[str, str], _IssueRecord] = {}

    def async_get_issue(self, domain: str, issue_id: str) -> _IssueRecord | None:
        return self.issues.get((domain, issue_id))


_ISSUES = _IssueRegistry()


def _issue_async_get(hass: Any) -> _IssueRegistry:
    return _ISSUES


def _issue_async_create_issue(
    hass: Any,
    domain: str,
    issue_id: str,
    *,
    is_fixable: bool,
    severity: IssueSeverity,
    translation_key: str,
    is_persistent: bool = False,
    issue_domain: str | None = None,
    translation_placeholders: Mapping[str, str] | None = None,
    learn_more_url: str | None = None,
) -> None:
    _ISSUES.issues[(domain, issue_id)] = _IssueRecord(
        issue_id, translation_key, is_fixable
    )


def _issue_async_delete_issue(hass: Any, domain: str, issue_id: str) -> None:
    del hass
    _ISSUES.issues.pop((domain, issue_id), None)


def _set_module_attributes(module: ModuleType, **attributes: Any) -> None:
    """Install the dynamic attributes exposed by a synthetic dependency module."""
    for name, value in attributes.items():
        setattr(module, name, value)


def _create_util_stubs() -> tuple[ModuleType, dict[str, ModuleType]]:
    util = ModuleType("homeassistant.util")
    _set_module_attributes(util, utcnow=_utcnow)

    util_dt = ModuleType("homeassistant.util.dt")
    _set_module_attributes(
        util_dt,
        UTC=dt.UTC,
        DEFAULT_TIME_ZONE=dt.UTC,
        utcnow=_utcnow,
        as_utc=_as_utc,
        utc_from_timestamp=_utc_from_timestamp,
        get_default_time_zone=_get_default_time_zone,
        set_default_time_zone=_set_default_time_zone,
    )

    util_location = ModuleType("homeassistant.util.location")
    util_async = ModuleType("homeassistant.util.async_")
    _set_module_attributes(
        util_async,
        create_eager_task=_create_eager_task,
        get_scheduled_timer_handles=_get_scheduled_timer_handles,
    )
    util_json = ModuleType("homeassistant.util.json")
    _set_module_attributes(
        util_json,
        json_loads=_json_loads,
        json_loads_object=_json_loads_object,
        JsonObjectType=dict[str, Any],
    )
    util_yaml = ModuleType("homeassistant.util.yaml")
    _set_module_attributes(util_yaml, load_yaml_dict=_load_yaml_dict)
    util_logging = ModuleType("homeassistant.util.logging")
    _set_module_attributes(util_logging, log_exception=_log_exception)
    util_ulid = ModuleType("homeassistant.util.ulid")
    util_uuid = ModuleType("homeassistant.util.uuid")
    util_event_type = ModuleType("homeassistant.util.event_type")
    _set_module_attributes(util_event_type, EventType=str)
    util_signal_type = ModuleType("homeassistant.util.signal_type")
    _set_module_attributes(util_signal_type, SignalType=str)
    util_unit_system = ModuleType("homeassistant.util.unit_system")
    _set_module_attributes(util_unit_system, METRIC_SYSTEM=object())
    _set_module_attributes(
        util,
        dt=util_dt,
        location=util_location,
        async_=util_async,
        json=util_json,
        yaml=util_yaml,
        logging=util_logging,
        ulid=util_ulid,
        uuid=util_uuid,
        event_type=util_event_type,
        signal_type=util_signal_type,
        unit_system=util_unit_system,
    )
    return util, {
        "homeassistant.util": util,
        "homeassistant.util.dt": util_dt,
        "homeassistant.util.location": util_location,
        "homeassistant.util.async_": util_async,
        "homeassistant.util.json": util_json,
        "homeassistant.util.yaml": util_yaml,
        "homeassistant.util.logging": util_logging,
        "homeassistant.util.ulid": util_ulid,
        "homeassistant.util.uuid": util_uuid,
        "homeassistant.util.event_type": util_event_type,
        "homeassistant.util.signal_type": util_signal_type,
        "homeassistant.util.unit_system": util_unit_system,
    }


def install(target: MutableMapping[str, ModuleType] | None = None) -> None:
    """Install all dependency stubs into ``sys.modules`` or ``target``."""
    modules = sys.modules if target is None else target
    bleak = ModuleType("bleak")
    _set_module_attributes(bleak, BleakClient=FakeClient)
    bleak_exc = ModuleType("bleak.exc")
    _set_module_attributes(bleak_exc, BleakError=FakeBleakError)
    backends = ModuleType("bleak.backends")
    characteristic = ModuleType("bleak.backends.characteristic")
    _set_module_attributes(characteristic, BleakGATTCharacteristic=FakeCharacteristic)
    device = ModuleType("bleak.backends.device")
    _set_module_attributes(device, BLEDevice=FakeDevice)

    connector = ModuleType("bleak_retry_connector")
    _set_module_attributes(
        connector,
        BLEAK_RETRY_EXCEPTIONS=(FakeBleakError,),
        BleakClientWithServiceCache=FakeClient,
        establish_connection=_establish_connection,
    )

    homeassistant = ModuleType("homeassistant")
    components = ModuleType("homeassistant.components")

    bluetooth = ModuleType("homeassistant.components.bluetooth")
    _set_module_attributes(
        bluetooth,
        BluetoothServiceInfoBleak=BluetoothServiceInfoBleak,
        BluetoothScanningMode=BluetoothScanningMode,
        async_ble_device_from_address=_async_ble_device_from_address,
        async_discovered_service_info=_async_discovered_service_info,
        async_register_callback=_async_register_callback,
        async_request_active_scan=_async_request_active_scan,
    )
    _set_module_attributes(components, bluetooth=bluetooth)

    websocket_api = ModuleType("homeassistant.components.websocket_api")
    _set_module_attributes(
        websocket_api,
        websocket_command=lambda schema: lambda fn: fn,
        async_response=lambda func: func,
        async_register_command=lambda hass, command_or_handler: None,
    )
    _set_module_attributes(components, websocket_api=websocket_api)

    bluetooth_match = ModuleType("homeassistant.components.bluetooth.match")
    _set_module_attributes(
        bluetooth_match,
        ADDRESS="address",
        BluetoothCallbackMatcher=BluetoothCallbackMatcher,
    )

    diagnostics = ModuleType("homeassistant.components.diagnostics")
    _set_module_attributes(diagnostics, async_redact_data=_async_redact_data)

    sensor = ModuleType("homeassistant.components.sensor")
    _set_module_attributes(
        sensor,
        SensorDeviceClass=SensorDeviceClass,
        SensorEntity=SensorEntity,
        SensorEntityDescription=SensorEntityDescription,
        SensorStateClass=SensorStateClass,
    )

    binary_sensor = ModuleType("homeassistant.components.binary_sensor")
    _set_module_attributes(
        binary_sensor,
        BinarySensorDeviceClass=BinarySensorDeviceClass,
        BinarySensorEntity=BinarySensorEntity,
        BinarySensorEntityDescription=BinarySensorEntityDescription,
    )

    switch = ModuleType("homeassistant.components.switch")
    _set_module_attributes(
        switch,
        SwitchEntity=SwitchEntity,
        SwitchEntityDescription=SwitchEntityDescription,
    )

    button = ModuleType("homeassistant.components.button")
    _set_module_attributes(
        button,
        ButtonDeviceClass=ButtonDeviceClass,
        ButtonEntity=ButtonEntity,
    )

    select = ModuleType("homeassistant.components.select")
    _set_module_attributes(select, SelectEntity=SelectEntity)

    number = ModuleType("homeassistant.components.number")
    _set_module_attributes(number, NumberEntity=NumberEntity, NumberMode=NumberMode)

    config_entries = ModuleType("homeassistant.config_entries")
    _set_module_attributes(
        config_entries,
        ConfigEntry=ConfigEntry,
        ConfigEntryState=ConfigEntryState,
        ConfigFlow=ConfigFlow,
        ConfigFlowResult=ConfigFlowResult,
        OptionsFlow=OptionsFlow,
    )

    data_entry_flow = ModuleType("homeassistant.data_entry_flow")
    _set_module_attributes(data_entry_flow, section=section)

    const = ModuleType("homeassistant.const")
    _set_module_attributes(
        const,
        CONF_ADDRESS="address",
        EVENT_HOMEASSISTANT_STOP="homeassistant_stop",
        PERCENTAGE="%",
        SIGNAL_STRENGTH_DECIBELS_MILLIWATT="dBm",
        EntityCategory=EntityCategory,
        Platform=Platform,
        UnitOfPower=UnitOfPower,
        UnitOfTime=UnitOfTime,
    )
    core = ModuleType("homeassistant.core")
    _set_module_attributes(core, HomeAssistant=HomeAssistant, callback=callback)

    exceptions = ModuleType("homeassistant.exceptions")
    _set_module_attributes(
        exceptions,
        ConfigEntryNotReady=ConfigEntryNotReady,
        HomeAssistantError=HomeAssistantError,
    )

    helpers = ModuleType("homeassistant.helpers")
    config_validation = ModuleType("homeassistant.helpers.config_validation")
    _set_module_attributes(
        config_validation,
        config_entry_only_config_schema=_config_entry_only_config_schema,
    )
    entity_platform = ModuleType("homeassistant.helpers.entity_platform")
    _set_module_attributes(
        entity_platform, AddConfigEntryEntitiesCallback=Callable[..., None]
    )

    device_registry = ModuleType("homeassistant.helpers.device_registry")
    _set_module_attributes(
        device_registry,
        CONNECTION_BLUETOOTH="bluetooth",
        DeviceEntry=DeviceEntry,
        DeviceInfo=DeviceInfo,
        async_get=_empty_registry,
        async_entries_for_config_entry=_empty_registry_entries,
    )

    entity_registry = ModuleType("homeassistant.helpers.entity_registry")
    _set_module_attributes(
        entity_registry,
        async_get=_empty_registry,
        async_entries_for_config_entry=_empty_registry_entries,
    )

    selector = ModuleType("homeassistant.helpers.selector")
    _set_module_attributes(
        selector, SelectSelector=_select_selector, SelectSelectorConfig=dict
    )

    update_coordinator = ModuleType("homeassistant.helpers.update_coordinator")
    _set_module_attributes(
        update_coordinator,
        CoordinatorEntity=CoordinatorEntity,
        DataUpdateCoordinator=DataUpdateCoordinator,
    )

    issue_registry = ModuleType("homeassistant.helpers.issue_registry")
    _set_module_attributes(
        issue_registry,
        IssueSeverity=IssueSeverity,
        async_get=_issue_async_get,
        async_create_issue=_issue_async_create_issue,
        async_delete_issue=_issue_async_delete_issue,
    )

    event = ModuleType("homeassistant.helpers.event")
    _set_module_attributes(
        event,
        time_tracker_utcnow=_utcnow,
        time_tracker_timestamp=_time_tracker_timestamp,
    )

    util, util_modules = _create_util_stubs()

    runner = ModuleType("homeassistant.runner")
    _set_module_attributes(runner, monotonic=time.monotonic)

    _set_module_attributes(
        homeassistant,
        components=components,
        util=util,
        helpers=helpers,
        runner=runner,
    )
    _set_module_attributes(helpers, config_validation=config_validation)

    voluptuous = ModuleType("voluptuous")
    _set_module_attributes(
        voluptuous,
        Schema=_Schema,
        Required=_Required,
        Optional=_Required,
        All=lambda *validators: validators,
        Coerce=lambda target: target,
        Range=_Range,
        In=_In,
    )

    modules.update(
        {
            "bleak": bleak,
            "bleak.exc": bleak_exc,
            "bleak.backends": backends,
            "bleak.backends.characteristic": characteristic,
            "bleak.backends.device": device,
            "bleak_retry_connector": connector,
            "homeassistant": homeassistant,
            "homeassistant.components": components,
            "homeassistant.components.bluetooth": bluetooth,
            "homeassistant.components.websocket_api": websocket_api,
            "homeassistant.components.bluetooth.match": bluetooth_match,
            "homeassistant.components.diagnostics": diagnostics,
            "homeassistant.components.sensor": sensor,
            "homeassistant.components.binary_sensor": binary_sensor,
            "homeassistant.components.switch": switch,
            "homeassistant.components.button": button,
            "homeassistant.components.select": select,
            "homeassistant.components.number": number,
            "homeassistant.config_entries": config_entries,
            "homeassistant.data_entry_flow": data_entry_flow,
            "homeassistant.const": const,
            "homeassistant.core": core,
            "homeassistant.exceptions": exceptions,
            "homeassistant.helpers": helpers,
            "homeassistant.helpers.config_validation": config_validation,
            "homeassistant.helpers.entity_platform": entity_platform,
            "homeassistant.helpers.device_registry": device_registry,
            "homeassistant.helpers.entity_registry": entity_registry,
            "homeassistant.helpers.selector": selector,
            "homeassistant.helpers.update_coordinator": update_coordinator,
            "homeassistant.helpers.issue_registry": issue_registry,
            "homeassistant.helpers.event": event,
            **util_modules,
            "homeassistant.runner": runner,
            "voluptuous": voluptuous,
        }
    )
