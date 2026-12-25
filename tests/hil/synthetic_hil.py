"""Stateful HA boundary fixture shared by synthetic tier onboarding tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from scripts.hil.qualification_validation import STATUS_REQUEST
from scripts.hil.ha_version import minimum_ha_version

from custom_components.allpowers_ble.device_client.model_support import (
    ModelFeature,
    identify_model,
    model_feature_capability,
)


class SyntheticHILHA:
    """Simulate the external HA boundary while retaining production HIL flow."""

    origin = "https://ha.example.test"

    def __init__(
        self,
        *,
        correlated_status: bool = True,
        silver: bool = False,
        gold: bool = False,
        omit_setting_restoration: str | None = None,
    ) -> None:
        self.correlated_status = correlated_status
        self.silver = silver or gold
        self.gold = gold
        self.omit_setting_restoration = omit_setting_restoration
        self.model_support = identify_model(
            "R600", hardware_version="0.3", raw_hardware_version=3
        )
        self.profile_features = {
            feature.value: model_feature_capability(self.model_support, feature)
            for feature in ModelFeature
        }
        self.calls: list[tuple[Any, ...]] = []
        self.interaction_events: list[Any] = []
        self.state_changing_calls: list[tuple[Any, ...]] = []
        self.capture_id = "synthetic-capture"
        self.entry_id = "synthetic-entry"
        self.capture_active = False
        self.refresh_seen = False
        self.capture_refresh_seen = False
        self.capture_output_calls: list[tuple[str, str]] = []
        self.capture_setting_write: tuple[str, str] | None = None
        self.fetch_count = 0
        self.fetch_snapshots: list[dict[str, Any]] = []
        self.stop_count = 0
        self.stop_snapshot: dict[str, Any] | None = None
        self.status_count = 8
        self.trace_utc = datetime.now(UTC).isoformat()
        self.scenario_id = "read_only_snapshot"
        self.active_output: tuple[str, str] | None = None
        self.output_states = {
            "ac_output": "off",
            "dc_output": "off",
            "light": "off",
        }
        self.setting_states = {
            "eco_mode": "off",
            "work_mode": "mute",
            "eco_timeout": "four_hours",
        }
        self.setting_writes: list[tuple[str, str, int, str]] = []
        self.setting_consents: list[tuple[str, str]] = []
        self.consumed_setting_consents: list[tuple[str, str]] = []
        self.inventory_inspections: list[str] = []
        self.tier_plans: list[dict[str, Any]] = []
        self.recovery_requested = False
        self.restore_requested = False
        self.capability_snapshots: list[tuple[bool, bool]] = []
        self.settings_fresh_snapshots: list[bool] = []
        self.disconnected_before_restoration = False

    @staticmethod
    def _registry_entity_id(key: str) -> str:
        if key == "read_only_refresh":
            return "button.synthetic_refresh"
        target = "light" if key == "light_output" else key
        if target in {"work_mode", "eco_timeout"}:
            return f"select.synthetic_{target}"
        return f"switch.synthetic_{target}"

    def config(self) -> dict[str, str]:
        self.calls.append(("read", "config"))
        return {"version": minimum_ha_version(), "time_zone": "UTC"}

    def discovery(
        self,
    ) -> tuple[
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, str],
        list[dict[str, str]],
    ]:
        self.calls.append(("read", "registry"))
        device_id = "synthetic-device"
        entry_id = "synthetic-entry"
        entities = [
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "sensor.synthetic_battery",
                "unique_id": "synthetic_battery",
                "disabled_by": None,
            },
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "binary_sensor.synthetic_connected",
                "unique_id": "synthetic_connected",
                "disabled_by": None,
            },
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "binary_sensor.synthetic_telemetry_available",
                "unique_id": "synthetic_telemetry_available",
                "disabled_by": None,
            },
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "sensor.synthetic_hardware_version",
                "unique_id": "synthetic_hardware_version",
                "disabled_by": None,
            },
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "sensor.synthetic_firmware_version",
                "unique_id": "synthetic_firmware_version",
                "disabled_by": None,
            },
            {
                "device_id": device_id,
                "platform": "allpowers_ble",
                "entity_id": "button.synthetic_refresh",
                "unique_id": "synthetic_refresh",
                "config_entry_id": entry_id,
                "disabled_by": None,
            },
        ]
        if self.silver:
            for key in ("ac_output", "dc_output", "light"):
                entities.append(
                    {
                        "device_id": device_id,
                        "platform": "allpowers_ble",
                        "entity_id": f"switch.synthetic_{key}",
                        "unique_id": f"synthetic_{key}",
                        "disabled_by": None,
                    }
                )
        if self.gold:
            for key in ("eco_mode", "work_mode", "eco_timeout"):
                entity_id = self._registry_entity_id(key)
                entities.append(
                    {
                        "device_id": device_id,
                        "platform": "allpowers_ble",
                        "entity_id": entity_id,
                        "unique_id": f"synthetic_{key}",
                        "disabled_by": None,
                    }
                )
        devices = [
            {
                "id": device_id,
                "config_entry_id": entry_id,
                "identifiers": [["allpowers_ble", "synthetic-identifier"]],
                "model": "R600",
                "hw_version": "0.3",
                "sw_version": "0.2",
            }
        ]
        entries = [{"entry_id": entry_id, "domain": "allpowers_ble", "state": "loaded"}]
        return entities, devices, {"version": "0.3.0"}, entries

    def integration_build_fingerprint(self) -> str:
        from scripts.hil.environment import _local_integration_snapshot

        snapshot = _local_integration_snapshot()
        assert snapshot is not None
        return snapshot[0]

    def scanner_candidates(self) -> dict[str, int]:
        self.calls.append(("read", "scanner_inventory"))
        return {"bluetooth": 1}

    def entity_state(self, entity_id: str) -> dict[str, Any]:
        self.calls.append(("read", "entity", entity_id))
        state = {
            "battery": "76",
            "connected": "on",
            "telemetry_available": "on",
            "hardware_version": "0.3",
            "firmware_version": "0.2",
        }
        key = entity_id.removeprefix("sensor.synthetic_").removeprefix(
            "binary_sensor.synthetic_"
        )
        return {
            "state": state[key],
            "last_updated": datetime.now(UTC).isoformat(),
        }

    def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
        self.calls.append(("read", "hil_capabilities"))
        disconnected = self._disconnected
        self.capability_snapshots.append((self.restore_requested, not disconnected))
        self.settings_fresh_snapshots.append(not disconnected)
        features: dict[str, dict[str, Any]] = {}
        for feature in ModelFeature:
            if feature is ModelFeature.TELEMETRY:
                included = True
            elif feature in {
                ModelFeature.AC_OUTPUT,
                ModelFeature.DC_OUTPUT,
                ModelFeature.LIGHT_OUTPUT,
            }:
                included = self.silver
            else:
                included = self.gold
            if not included:
                continue
            declaration = self.profile_features[feature.value]
            runtime_fresh = not disconnected
            features[feature.value] = {
                "physical_presence": declaration.physical_presence.value,
                "production_authorized": declaration.production_authorized,
                "candidate_hil_eligible": declaration.hil_candidate_eligible,
                "runtime_ready": runtime_fresh,
            }
        flags = {
            "read_telemetry": True,
            "write_output_controls": self.silver,
            "write_settings_controls": self.gold,
            "write_settings_keepalive": False,
            "car_charger_enabled": False,
        }
        return {
            "schema_version": 2,
            "model": "R600",
            "profile": "r600-hw-0.3",
            "classification": "verified",
            "verified": True,
            "identity_conflicted": False,
            "hardware_revision": "0.3",
            "firmware_revision": "0.2",
            "raw_hardware_revision": 3,
            "raw_firmware_revision": 2,
            "capabilities": flags,
            "connected": not disconnected,
            "status_fresh": not disconnected,
            "settings_fresh": not disconnected,
            "status_notification_count": self.status_count,
            "session_generation": 8 if self.restore_requested else 7,
            "observed_route": "active_proxy" if self.silver else "unverified",
            "pending_transaction": False,
            "features": features,
            "output_states": {
                "ac_output": self.output_states["ac_output"] == "on",
                "dc_output": self.output_states["dc_output"] == "on",
                "light_output": self.output_states["light"] == "on",
            },
        }

    def control_state(self, key: str, entity_id: str) -> dict[str, Any]:
        disconnected = self._disconnected
        if self.silver:
            assert entity_id == self._registry_entity_id(key), (
                f"Control state must use the registry entity for {key}"
            )
        if key in self.setting_states:
            assert self.gold and entity_id == self._registry_entity_id(key)
            options = {
                "eco_mode": ["off", "on"],
                "work_mode": ["mute", "standard", "fast"],
                "eco_timeout": ["one_hour", "two_hours", "four_hours", "six_hours"],
            }[key]
            return {
                "available": self.gold and not disconnected,
                "state": self.setting_states[key]
                if self.gold and not disconnected
                else None,
                "options": options if self.gold and not disconnected else [],
            }
        target = "light" if key == "light" else key
        return {
            "available": target in self.output_states and not disconnected,
            "state": self.output_states.get(target) if not disconnected else None,
        }

    @property
    def _disconnected(self) -> bool:
        return self.silver and self.recovery_requested and not self.restore_requested

    def request_read_only_refresh(self, refresh_button: Any) -> None:
        assert self.capture_active, "Status refresh must run during an active capture"
        entity_id = getattr(refresh_button, "entity_id", refresh_button)
        assert entity_id == self._registry_entity_id("read_only_refresh")
        if self.scenario_id == "read_only_snapshot":
            assert not self.refresh_seen, "Bronze should request one status refresh"
        self.calls.append(("read_only_refresh", refresh_button))
        self.refresh_seen = True
        self.capture_refresh_seen = True
        self.status_count += 1

    def call_control(self, *args: Any, **kwargs: Any) -> None:
        if self.silver:
            key, entity_id, value = args
            if key in self.setting_states:
                assert self.gold and entity_id == self._registry_entity_id(key)
                assert self.capture_active and self.scenario_id.startswith("settings_")
                authorization = (key, value)
                assert authorization in self.setting_consents, (
                    f"Settings write {authorization} requires its own consent prompt"
                )
                self.setting_consents.remove(authorization)
                self.consumed_setting_consents.append(authorization)
                self.state_changing_calls.append(("call_control", key, value))
                self.setting_states[key] = value
                self.setting_writes.append(
                    (key, value, self._trace_generation, self.capture_id)
                )
                self.capture_setting_write = (key, value)
                return
            target = "light" if key == "light" else key
            assert entity_id == self._registry_entity_id(target)
            self.state_changing_calls.append(("call_control", key, value))
            assert self.capture_active
            assert target in self.output_states and value in {"on", "off"}
            self.output_states[target] = value
            self.active_output = (target, value)
            self.capture_output_calls.append((target, value))
            return
        self.state_changing_calls.append(("call_control", args, kwargs))
        raise AssertionError("Bronze must not call a state-changing HA control")

    def experimental_output(self, *args: Any, **kwargs: Any) -> None:
        self.state_changing_calls.append(("experimental_output", args, kwargs))
        raise AssertionError("Bronze must not dispatch an output action")

    def experimental_settings(self, *args: Any, **kwargs: Any) -> None:
        self.state_changing_calls.append(("experimental_settings", args, kwargs))
        raise AssertionError("Bronze must not dispatch a settings action")

    def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        command = commands[0]
        kind = command["type"]
        if kind not in {
            "allpowers_ble/hil/start",
            "allpowers_ble/hil/fetch",
            "allpowers_ble/hil/stop",
        }:
            raise AssertionError(
                f"Unexpected HIL command during synthetic acquisition: {kind}"
            )
        self.calls.append(("websocket", kind))
        if kind.endswith("/start"):
            assert not self.capture_active, "Capture is already active"
            assert command["entry_id"] == self.entry_id
            self.scenario_id = command["scenario_id"]
            self.capture_id = f"synthetic-capture-{len(self.calls)}"
            self.started_run_id = command["run_id"]
            self.capture_refresh_seen = False
            self.capture_output_calls = []
            self.capture_setting_write = None
            self.active_output = None
            self.capture_active = True
            return [
                {"schema_version": 2, "capture_id": self.capture_id, "ttl_seconds": 10}
            ]
        assert command["entry_id"] == self.entry_id, "Mismatched entry identifier"
        assert command["capture_id"] == self.capture_id, "Mismatched capture identifier"
        assert self.capture_active, "Fetch/stop requires an active capture"
        if kind.endswith("/fetch"):
            if self.scenario_id == "read_only_snapshot":
                assert self.capture_refresh_seen, (
                    "Capture must include the status refresh"
                )
            self.fetch_count += 1
            snapshot = self._trace_snapshot(sealed=False)
            assert snapshot["closed"] is False
            assert snapshot["complete"] is False
            assert snapshot["termination_reason"] is None
            assert all(
                event["event"] != "capture_stopped" for event in snapshot["events"]
            )
            self.fetch_snapshots.append(snapshot)
            return [snapshot]

        self.stop_count += 1
        self.capture_active = False
        self.stop_snapshot = self._trace_snapshot(sealed=True)
        return [self.stop_snapshot]

    def _trace_snapshot(self, *, sealed: bool) -> dict[str, Any]:
        if self.scenario_id != "read_only_snapshot":
            return self._tier_trace_snapshot(sealed=sealed)
        run_id = self.started_run_id
        events = self._trace_events(run_id, sealed=sealed)
        frames = self._trace_frames(run_id)
        return {
            "schema_version": 2,
            "run_id": run_id,
            "scenario_id": self.scenario_id,
            "capture_id": self.capture_id,
            "requested_route": "auto",
            "observed_route": "active_proxy",
            "route_observations": [
                {
                    "session_generation": self._trace_generation,
                    "seq": 2,
                    "utc": events[1]["utc"],
                    "elapsed_ms": 20,
                    "observed_route": "active_proxy",
                    "backend_kind": "esphome",
                    "evidence": "esphome_scanner_binding",
                    "proxy_id": "synthetic-proxy",
                }
            ],
            "capture_layer": "gatt_api_not_rf",
            "qualification_allowed": False,
            "private_raw_bytes": True,
            "closed": sealed,
            "expired": False,
            "complete": sealed,
            "termination_reason": "requested_stop" if sealed else None,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": len(events),
            "frame_count": len(frames),
            "has_gatt_frames": bool(frames),
            "events": events,
            "frames": frames,
        }

    def _trace_events(self, run_id: str, *, sealed: bool) -> list[dict[str, Any]]:
        now = self.trace_utc
        generation = self._trace_generation
        rows = [
            (1, "capture_started", "unverified"),
            (2, "route_observed", "active_proxy"),
            (3, "write_attempt", "active_proxy"),
            (4, "write_ok", "active_proxy"),
        ]
        if self.correlated_status:
            rows.append((5, "notification_decoded", "active_proxy"))
        if sealed:
            rows.append(
                (6 if self.correlated_status else 5, "capture_stopped", "active_proxy")
            )
        events = []
        for seq, event, route in rows:
            record = {
                "schema_version": 2,
                "seq": seq,
                "utc": now,
                "elapsed_ms": seq * 10,
                "run_id": run_id,
                "scenario_id": self.scenario_id,
                "event": event,
                "session_generation": generation,
                "layer": "gatt_api",
                "observed_route": route,
                "capture_id": self.capture_id,
            }
            if event in {"write_attempt", "write_ok"}:
                record["transaction_id"] = "synthetic-status-transaction"
            if event == "notification_decoded":
                record["decoded_packet_types"] = ["StatusData"]
                record["status_measurement"] = {
                    "battery": 76,
                    "input_power": 100,
                    "output_power": 25,
                    "remaining_time": 90,
                }
            if event == "route_observed":
                record.update(
                    backend_kind="esphome", evidence="esphome_scanner_binding"
                )
            events.append(record)
        return events

    def _trace_frames(self, run_id: str) -> list[dict[str, Any]]:
        common = {
            "schema_version": 2,
            "seq": 3,
            "utc": self._trace_events(run_id, sealed=False)[2]["utc"],
            "elapsed_ms": 30,
            "run_id": run_id,
            "scenario_id": self.scenario_id,
            "event": "write_attempt",
            "session_generation": self._trace_generation,
            "layer": "gatt_api",
            "observed_route": "active_proxy",
            "transaction_id": "synthetic-status-transaction",
        }
        return [
            {
                **common,
                "direction": "tx",
                "command_type": "status_request",
                "frame_validation": "validated_tx",
                "hex": STATUS_REQUEST.hex(),
                "transaction_id": "synthetic-status-transaction",
            }
        ]

    @property
    def _trace_generation(self) -> int:
        return 8 if self.restore_requested else 7

    def _tier_trace_snapshot(self, *, sealed: bool) -> dict[str, Any]:
        from custom_components.allpowers_ble.protocol import (
            SettingsData,
            WorkMode,
            encode_output_control,
            encode_settings_control,
        )

        run_id = self.started_run_id
        now = self.trace_utc
        generation = self._trace_generation
        events: list[dict[str, Any]] = []
        frames: list[dict[str, Any]] = []

        def add(seq: int, event: str, **fields: Any) -> dict[str, Any]:
            row = {
                "schema_version": 2,
                "seq": seq,
                "utc": now,
                "elapsed_ms": seq * 10,
                "run_id": run_id,
                "scenario_id": self.scenario_id,
                "event": event,
                "session_generation": generation,
                "layer": "gatt_api",
                "observed_route": "active_proxy",
                "capture_id": self.capture_id,
                **fields,
            }
            events.append(row)
            return row

        add(1, "capture_started", observed_route="unverified")
        add(
            2,
            "route_observed",
            backend_kind="esphome",
            evidence="esphome_scanner_binding",
        )
        if self.scenario_id == "recovery_reconnect" and self.capture_refresh_seen:
            tx_id = "synthetic-reconnect-status"
            frame = add(3, "write_attempt", transaction_id=tx_id)
            add(4, "write_ok", transaction_id=tx_id)
            add(5, "notification_decoded", decoded_packet_types=["StatusData"])
            frame_record = {
                **frame,
                "direction": "tx",
                "command_type": "status_request",
                "frame_validation": "validated_tx",
                "hex": STATUS_REQUEST.hex(),
            }
            frames.append(frame_record)
        elif self.scenario_id != "recovery_reconnect" and self.capture_output_calls:
            assert len(self.capture_output_calls) == 1
            assert self.active_output is not None
            target, state = self.active_output
            assert self.output_states[target] == state
            tx_id = f"synthetic-output-{self.capture_id}"
            frame = add(3, "write_attempt", transaction_id=tx_id)
            add(4, "write_ok", transaction_id=tx_id)
            add(
                5,
                "transaction_submitted",
                transaction_id=tx_id,
                transaction_kind="output",
            )
            add(
                6,
                "transaction_confirmed",
                transaction_id=tx_id,
                reason="matching_validated_telemetry",
            )
            output = {name: value == "on" for name, value in self.output_states.items()}
            encoded = encode_output_control(
                dc=output["dc_output"],
                ac=output["ac_output"],
                light=output["light"],
            )
            frames.append(
                {
                    **frame,
                    "direction": "tx",
                    "command_type": "output_control",
                    "frame_validation": "validated_tx",
                    "hex": encoded.hex(),
                }
            )
        elif self.scenario_id.startswith("settings_") and self.capture_setting_write:
            key, value = self.capture_setting_write
            tx_id = f"synthetic-settings-{self.capture_id}"
            frame = add(3, "write_attempt", transaction_id=tx_id)
            add(4, "write_ok", transaction_id=tx_id)
            add(
                5,
                "transaction_submitted",
                transaction_id=tx_id,
                transaction_kind="settings",
            )
            add(
                6,
                "transaction_confirmed",
                transaction_id=tx_id,
                reason="matching_validated_telemetry",
            )
            work_modes = {
                "mute": WorkMode.MUTE,
                "standard": WorkMode.STANDARD,
                "fast": WorkMode.FAST,
            }
            timeout_hours = {
                "one_hour": 1,
                "two_hours": 2,
                "four_hours": 4,
                "six_hours": 6,
            }
            setting = SettingsData(
                eco_enabled=self.setting_states["eco_mode"] == "on",
                work_mode=work_modes[self.setting_states["work_mode"]],
                car_charger_enabled=False,
                eco_timeout_hours=timeout_hours[self.setting_states["eco_timeout"]],
                hardware_version="0.3",
                firmware_version="0.2",
                raw_flags=0xA0
                | (1 if self.setting_states["eco_mode"] == "on" else 0)
                | (work_modes[self.setting_states["work_mode"]].value << 1),
                raw_hardware_version=3,
                raw_firmware_version=2,
            )
            missing_restoration_trace = (
                self.omit_setting_restoration == key
                and value
                == {
                    "eco_mode": "off",
                    "work_mode": "mute",
                    "eco_timeout": "four_hours",
                }[key]
            )
            if not missing_restoration_trace:
                frames.append(
                    {
                        **frame,
                        "direction": "tx",
                        "command_type": "settings_control",
                        "frame_validation": "validated_tx",
                        "hex": encode_settings_control(setting).hex(),
                    }
                )
        if sealed:
            add(len(events) + 1, "capture_stopped")
        return {
            "schema_version": 2,
            "run_id": run_id,
            "scenario_id": self.scenario_id,
            "capture_id": self.capture_id,
            "requested_route": "auto",
            "observed_route": "active_proxy",
            "route_observations": [
                {
                    "session_generation": generation,
                    "seq": 2,
                    "utc": now,
                    "elapsed_ms": 20,
                    "observed_route": "active_proxy",
                    "backend_kind": "esphome",
                    "evidence": "esphome_scanner_binding",
                    "proxy_id": "synthetic-proxy",
                }
            ],
            "capture_layer": "gatt_api_not_rf",
            "qualification_allowed": False,
            "private_raw_bytes": True,
            "closed": sealed,
            "expired": False,
            "complete": sealed,
            "termination_reason": "requested_stop" if sealed else None,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": len(events),
            "frame_count": len(frames),
            "has_gatt_frames": bool(frames),
            "events": events,
            "frames": frames,
        }
