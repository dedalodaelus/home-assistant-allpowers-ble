"""Bronze evidence acquisition and validation contracts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.hil import api, cli, discovery, storage


def _rewrite_public_json_member(
    archive_path: Path, destination: Path, member_name: str, mutate: Any
) -> Path:
    """Rewrite one public JSON member and reseal the ordinary manifest hashes."""
    with zipfile.ZipFile(archive_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    public_name = f"public/{member_name}"
    value = json.loads(members[public_name])
    mutate(value)
    members[public_name] = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    manifest = json.loads(members["public/manifest.json"])
    for entry in manifest["files"]:
        if entry["name"] == member_name:
            entry["size"] = len(members[public_name])
            entry["sha256"] = hashlib.sha256(members[public_name]).hexdigest()
            break
    else:
        raise AssertionError(f"Missing manifest entry for {member_name}")
    members["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, contents in members.items():
            archive.writestr(name, contents)
    return destination


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_notification_marker",
        "unchanged_notification_count",
        "different_session",
        "unmatched_response_sequence",
        "mismatched_measurement",
        "outside_recency_window",
        "response_outside_capture_window",
        "missing_status_measurement",
    ],
)
def test_bronze_stale_rest_samples_need_bound_status_freshness(
    mutation: str,
) -> None:
    from scripts.hil.evidence import _bronze_samples_fresh

    samples = [
        {
            "sampled_at_utc": "2026-11-19T20:00:00+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 815,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
        {
            "sampled_at_utc": "2026-11-19T20:00:02+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 816,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
    ]
    proof: Any = {
        "capture_id": "capture-0001",
        "session_generation": 4,
        "status_notification_count_before": 7,
        "status_notification_count_after": 8,
        "decoded_response_seq": 12,
        "decoded_response_at_utc": "2026-11-19T20:00:01+00:00",
        "capture_started_seq": 3,
        "capture_stopped_seq": 13,
        "status_measurement": {
            "battery": 50,
            "input_power": 100,
            "output_power": 25,
            "remaining_time": 90,
        },
    }
    event = {
        "capture_id": "capture-0001",
        "event": "status_data_decoded",
        "session_generation": 4,
        "seq": 12,
        "utc": "2026-11-19T20:00:01+00:00",
        "status_measurement": proof["status_measurement"],
    }
    assert _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)

    samples = json.loads(json.dumps(samples))
    proof = json.loads(json.dumps(proof))
    event = json.loads(json.dumps(event))
    if mutation == "missing_notification_marker":
        proof = None
    elif mutation == "unchanged_notification_count":
        proof["status_notification_count_after"] = proof[
            "status_notification_count_before"
        ]
    elif mutation == "different_session":
        event["session_generation"] += 1
    elif mutation == "unmatched_response_sequence":
        event["seq"] += 1
    elif mutation == "mismatched_measurement":
        samples[1]["telemetry"]["battery"]["value"] = 49
    elif mutation == "outside_recency_window":
        samples[1]["sampled_at_utc"] = "2026-11-19T20:01:01+00:00"
    elif mutation == "response_outside_capture_window":
        proof["capture_started_seq"] = proof["decoded_response_seq"]
    elif mutation == "missing_status_measurement":
        event.pop("status_measurement")
        proof.pop("status_measurement")
    assert not _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)


@pytest.mark.parametrize("clock_offset_seconds", [-90, 90])
def test_bronze_freshness_uses_capture_order_across_host_clock_offsets(
    clock_offset_seconds: int,
) -> None:
    from datetime import UTC, datetime, timedelta

    from scripts.hil.evidence import _bronze_samples_fresh

    samples = [
        {
            "sampled_at_utc": "2026-11-19T20:00:00+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 815,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
        {
            "sampled_at_utc": "2026-11-19T20:00:02+00:00",
            "telemetry": {
                "battery": {
                    "value": 50,
                    "verified": True,
                    "source": "ha_rest_entity_state",
                    "sample_age_seconds": 816,
                },
                "telemetry_available": {"value": "on", "verified": True},
            },
        },
    ]
    event_time = (
        datetime(2026, 11, 19, 20, 0, 1, tzinfo=UTC)
        + timedelta(seconds=clock_offset_seconds)
    ).isoformat()
    proof = {
        "capture_id": "capture-0001",
        "session_generation": 4,
        "status_notification_count_before": 7,
        "status_notification_count_after": 8,
        "decoded_response_seq": 12,
        "decoded_response_at_utc": event_time,
        "capture_started_seq": 3,
        "capture_stopped_seq": 13,
        "status_measurement": {
            "battery": 50,
            "input_power": 100,
            "output_power": 25,
            "remaining_time": 90,
        },
    }
    event = {
        "capture_id": "capture-0001",
        "event": "status_data_decoded",
        "session_generation": 4,
        "seq": 12,
        "utc": event_time,
        "status_measurement": proof["status_measurement"],
    }
    assert _bronze_samples_fresh(samples, status_evidence=proof, status_event=event)


def _bronze_probe_fake_api(
    run_id: str,
    status_request: bytes,
    notification_builder: Any,
    packet_types: list[str],
    write_completion: str,
    notification_mode: str,
    use_production_client: bool,
    real_status_client: Any,
    fake_ble: Any,
    real_write: Any,
) -> tuple[Any, Any, list[float]]:
    from custom_components.allpowers_ble.hil.client import HilClientTracer
    from custom_components.allpowers_ble.hil.trace import Capture
    from custom_components.allpowers_ble.route_attribution import ConnectedRoute

    elapsed_sleep = [0.0]

    def advance_sleep(seconds: float) -> None:
        elapsed_sleep[0] += seconds

    def deliver_status_notification() -> None:
        packet = notification_builder(0x01, bytes((0x11, 50, 0, 100, 0, 25, 0, 90)))
        from tests._client_logic.support import fake_notification_characteristic

        real_status_client._notification_handler(
            fake_notification_characteristic(), bytearray(packet)
        )

    class BronzeProbeHA:
        origin = "https://ha.example.test"

        def __init__(self) -> None:
            self.capture: Any = None
            self.observer: Any = None
            self.notification_delivered = False
            self.fetch_count = 0
            self.refresh_service_calls: list[dict[str, Any]] = []
            self.synthetic_status_count = 0

        def hil_capabilities(self, _entry_id: str) -> dict[str, Any]:
            count = (
                real_status_client.session_status_notification_count
                if use_production_client
                else self.synthetic_status_count
            )
            return {
                "connected": True,
                "status_fresh": count is not None and count > 0,
                "session_generation": 3,
                "status_notification_count": count,
            }

        def websocket(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            command = commands[0]
            if command["type"].endswith("/start"):
                self.capture = Capture(
                    "private-entry",
                    "private-user",
                    run_id,
                    "read_only_snapshot",
                    "active_proxy",
                )
                self.capture.observe_route(
                    3,
                    ConnectedRoute(
                        "active_proxy",
                        "esphome",
                        "esphome_scanner_binding",
                        proxy_id="private-proxy-id",
                    ),
                )
                if use_production_client:
                    self.capture.record("capture_started", session_generation=3)
                    self.observer = HilClientTracer(self.capture)
                    real_status_client.attach_observer(self.observer)
                else:
                    self.capture.record("capture_started", session_generation=3)
                return [
                    {
                        "schema_version": 2,
                        "capture_id": self.capture.capture_id,
                        "ttl_seconds": 120,
                    }
                ]
            if command["type"].endswith("/fetch"):
                self.fetch_count += 1
                if (
                    use_production_client
                    and notification_mode == "delayed_after_write"
                    and not self.notification_delivered
                    and elapsed_sleep[0] >= 1.5
                ):
                    deliver_status_notification()
                    self.notification_delivered = True
                return [self.capture.snapshot()]
            assert command["type"].endswith("/stop")
            if self.observer is not None:
                real_status_client.detach_observer(self.observer)
            self.capture.record("capture_stopped", session_generation=3)
            self.capture.stop()
            return [self.capture.snapshot()]

        def request_read_only_refresh(self, button: Any) -> None:
            assert button.entity_id == "button.r600_actualizar_estado"
            refresh_client = api.HAClient("http://127.0.0.1:8123", "token")

            def refresh_websocket(
                commands: list[dict[str, Any]],
            ) -> list[dict[str, Any]]:
                self.refresh_service_calls.extend(commands)
                return [{"context": {}}]

            cast(Any, refresh_client).websocket = refresh_websocket
            refresh_client.request_read_only_refresh(button)
            if notification_mode == "refresh_rejected":
                raise api.HAAPIError("safe internal failure")
            if use_production_client:

                async def write_and_notify(
                    characteristic: Any, frame: bytes, *, response: bool
                ) -> None:
                    await real_write(characteristic, frame, response=response)
                    assert frame == status_request
                    if notification_mode == "during_write":
                        deliver_status_notification()
                        self.notification_delivered = True

                cast(Any, fake_ble).write_gatt_char = write_and_notify
                asyncio.run(real_status_client.async_request_status())
                return
            self.capture.record(
                "write_attempt",
                session_generation=3,
                frame=status_request,
                direction="tx",
                transaction_id="bronze-tx-1",
            )
            if write_completion == "write_ok":
                self.capture.record(
                    "write_ok",
                    session_generation=3,
                    transaction_id="bronze-tx-1",
                )
            elif write_completion == "write_error":
                self.capture.record(
                    "write_error",
                    session_generation=3,
                    transaction_id="bronze-tx-1",
                    error_type="FakeTransportError",
                    reason_category="transport_failure",
                )
            if notification_mode == "no_response":
                return
            self.capture.record(
                "notification_received",
                session_generation=3,
                frame=b"\xaa\x55",
                direction="rx",
            )
            self.capture.record(
                "notification_decoded",
                session_generation=3,
                decoded_packets=len(packet_types),
                decoded_packet_types=packet_types,
                characteristic_uuid="0000fff1-0000-1000-8000-00805f9b34fb",
                inferred_model_profile="r600",
                session_hardware_revision="0.3",
                discarded_frames=0,
                discarded_bytes=0,
                **(
                    {
                        "status_measurement": {
                            "battery": 50,
                            "input_power": 100,
                            "output_power": 25,
                            "remaining_time": 90,
                        }
                    }
                    if "StatusData" in packet_types
                    else {}
                ),
            )
            if "StatusData" in packet_types:
                self.synthetic_status_count += 1

    return BronzeProbeHA(), advance_sleep, elapsed_sleep


def _assert_bronze_probe_publication(
    run_dir: Path,
    tmp_path: Path,
    api_fake: Any,
    result: int,
    expected_probe: str,
    notification_mode: str,
    rest_sample_age: int,
    expected_public_event: str | None,
    use_production_client: bool,
    elapsed_sleep: list[float],
    sample_times: list[float],
) -> None:
    from scripts.hil.evidence import export_archive, verify_public_archive

    assert result == (0 if expected_probe == "pass" else 2)
    private_bronze = json.loads((run_dir / "tier-bronze-read-only.json").read_text())
    assert private_bronze["protocol_probe"]["outcome"] == expected_probe
    if notification_mode == "refresh_unavailable":
        assert api_fake.refresh_service_calls == []
        category = "refresh_unavailable"
    else:
        assert api_fake.refresh_service_calls == [
            {
                "type": "call_service",
                "domain": "button",
                "service": "press",
                "target": {"entity_id": "button.r600_actualizar_estado"},
            }
        ]
        category = "refresh_failed"
    if notification_mode in {"refresh_rejected", "refresh_unavailable"}:
        assert private_bronze["protocol_probe"] == {
            "outcome": "inconclusive",
            "stage": "refresh",
            "reason": category,
        }
        execution = json.loads((run_dir / "tier-execution.json").read_text())
        assert "Refresh status button" in execution["steps"][0]["reason"]
        assert execution["steps"][0]["failure_category"] == category
        from scripts.hil.onboard import assess_run_gate

        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=cli._bronze_status_exchange,
        )
        assert any(blocker["outcome"] == category for blocker in blockers)
    if use_production_client and expected_probe == "pass":
        from scripts.hil.onboard import assess_run_gate

        assert (
            private_bronze["protocol_probe"]["capture_id"]
            == api_fake.capture.capture_id
        )
        status_exchange = cli._bronze_status_exchange
        assert (
            assess_run_gate(
                run_dir,
                run_result=result,
                requested_tier="bronze",
                status_exchange=status_exchange,
            )
            == []
        )

        # Keep the bronze artifact digest valid so this isolates the capture
        # correlation check rather than failing artifact-integrity validation.
        private_bronze["protocol_probe"]["capture_id"] = "cross-capture-id"
        bronze_path = run_dir / "tier-bronze-read-only.json"
        bronze_path.write_text(json.dumps(private_bronze), encoding="utf-8")
        execution_path = run_dir / "tier-execution.json"
        execution = json.loads(execution_path.read_text(encoding="utf-8"))
        digest = hashlib.sha256(bronze_path.read_bytes()).hexdigest()
        for row in execution["steps"]:
            for reference in row.get("machine_evidence", []):
                if reference.get("path") == bronze_path.name:
                    reference["sha256"] = digest
        execution_path.write_text(json.dumps(execution), encoding="utf-8")
        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=status_exchange,
        )
        assert any(
            blocker["outcome"] == "incomplete_protocol_proof" for blocker in blockers
        )
    if rest_sample_age > 60 and expected_probe != "pass":
        from scripts.hil.onboard import assess_run_gate

        blockers = assess_run_gate(
            run_dir,
            run_result=result,
            requested_tier="bronze",
            status_exchange=cli._bronze_status_exchange,
        )
        assert any(
            blocker["outcome"] == "missing_new_status_notification"
            for blocker in blockers
        )
    archive = export_archive(run_dir.parent, confirmed=True)
    archive_result = verify_public_archive(archive, include_contents=True)
    assert isinstance(archive_result, tuple)
    _, public, _ = archive_result
    public_bronze = json.loads(public["tier-bronze-read-only.json"])
    public_events = [
        json.loads(line) for line in public.get("events.jsonl", "").splitlines()
    ]
    decoded = next(
        (
            row
            for row in public_events
            if row["event"] in {"status_data_decoded", "notification_decoded"}
        ),
        None,
    )
    assert public_bronze["protocol_probe"] == (
        "verified" if expected_probe == "pass" else "inconclusive"
    )
    if rest_sample_age > 60 and expected_probe == "pass":
        assert decoded is not None
        assert public_bronze["fresh_verified_samples"] is True
        assert (
            public_bronze["status_freshness"]["status_notification_count_after"]
            > (public_bronze["status_freshness"]["status_notification_count_before"])
        )
        assert decoded["status_measurement"]["battery"] == 50
        cross_session_archive = _rewrite_public_json_member(
            archive,
            tmp_path / "cross-session-bronze.zip",
            "tier-bronze-read-only.json",
            lambda bronze: bronze["status_freshness"].__setitem__(
                "session_generation",
                bronze["status_freshness"]["session_generation"] + 1,
            ),
        )
        with pytest.raises(api.HAAPIError, match="freshness is not capture-bound"):
            verify_public_archive(cross_session_archive)
        forged_claim_archive = _rewrite_public_json_member(
            archive,
            tmp_path / "forged-bronze-freshness.zip",
            "tier-bronze-read-only.json",
            lambda bronze: bronze.__setitem__("fresh_verified_samples", False),
        )
        with pytest.raises(api.HAAPIError, match="claim does not match"):
            verify_public_archive(forged_claim_archive)
    if expected_public_event is None:
        assert decoded is None
    else:
        assert decoded is not None
        assert decoded["event"] == expected_public_event
        assert "decoded_packet_types" not in decoded
    if use_production_client:
        private_events = [
            json.loads(line)
            for line in (run_dir / "traces/bronze_read_only/events.jsonl")
            .read_text()
            .splitlines()
        ]
        lifecycle = [
            row["event"]
            for row in private_events
            if row["event"]
            in {
                "write_attempt",
                "notification_received",
                "notification_decoded",
                "write_ok",
            }
        ]
        assert lifecycle == (
            [
                "write_attempt",
                "notification_received",
                "notification_decoded",
                "write_ok",
            ]
            if notification_mode == "during_write"
            else [
                "write_attempt",
                "write_ok",
                "notification_received",
                "notification_decoded",
            ]
        )
        if notification_mode == "delayed_after_write":
            assert elapsed_sleep[0] >= 1.5
            assert sample_times[1] >= 1.5
        write_attempt = next(
            row for row in private_events if row["event"] == "write_attempt"
        )
        write_ok = next(row for row in private_events if row["event"] == "write_ok")
        assert write_attempt["transaction_id"]
        assert write_ok["transaction_id"] == write_attempt["transaction_id"]
    if notification_mode == "no_response":
        assert api_fake.fetch_count <= 25
        assert elapsed_sleep[0] <= 12.0


@pytest.mark.parametrize(
    (
        "packet_types",
        "write_completion",
        "notification_mode",
        "rest_sample_age",
        "expected_probe",
        "expected_public_event",
    ),
    [
        (
            ["SettingsData"],
            "write_ok",
            "synthetic",
            2,
            "inconclusive",
            "notification_decoded",
        ),
        ([], "write_ok", "synthetic", 2, "inconclusive", "notification_decoded"),
        ([], "write_ok", "no_response", 815, "inconclusive", None),
        ([], "write_ok", "refresh_rejected", 2, "inconclusive", None),
        ([], "write_ok", "refresh_unavailable", 2, "inconclusive", None),
        (
            ["StatusData"],
            "write_ok",
            "during_write",
            2,
            "pass",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "missing",
            "synthetic",
            2,
            "inconclusive",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_error",
            "synthetic",
            2,
            "inconclusive",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_ok",
            "delayed_after_write",
            2,
            "pass",
            "status_data_decoded",
        ),
        (
            ["StatusData"],
            "write_ok",
            "during_write",
            815,
            "pass",
            "status_data_decoded",
        ),
    ],
)
def test_bronze_protocol_probe_requires_status_data_through_public_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    notification_builder: Any,
    packet_types: list[str],
    write_completion: str,
    notification_mode: str,
    rest_sample_age: int,
    expected_probe: str,
    expected_public_event: str | None,
) -> None:
    from argparse import Namespace
    from datetime import UTC, datetime

    from tests._client_logic.support import _connected_client

    run_id = "0123456789abcdef"
    status_request = bytes.fromhex("a565b1000106010000000000")
    sample = {
        "battery": {
            "value": 50,
            "verified": True,
            "source": "ha_rest_entity_state",
            "sample_age_seconds": rest_sample_age,
        },
        "telemetry_available": {
            "value": "on",
            "verified": True,
            "source": "ha_rest_entity_state",
        },
    }
    real_status_client, fake_ble = _connected_client()
    real_status_client._active_session_generation = 3
    real_status_client._session_hardware_revision = ("0.3", 3)
    real_write = fake_ble.write_gatt_char
    use_production_client = (
        packet_types == ["StatusData"] and write_completion == "write_ok"
    )
    api_fake, advance_sleep, elapsed_sleep = _bronze_probe_fake_api(
        run_id,
        status_request,
        notification_builder,
        packet_types,
        write_completion,
        notification_mode,
        use_production_client,
        real_status_client,
        fake_ble,
        real_write,
    )
    (device,) = discovery.find_devices(
        [
            {
                "device_id": "private-device-id",
                "platform": "allpowers_ble",
                "entity_id": "button.r600_actualizar_estado",
                "unique_id": "registry_refresh",
                "config_entry_id": "private-entry",
                "disabled_by": None,
            }
        ],
        [
            {
                "id": "private-device-id",
                "config_entry_id": "private-entry",
                "identifiers": [["allpowers_ble", "private-registry-id"]],
                "model": "R600",
                "hw_version": "0.3",
                "sw_version": "0.2",
            }
        ],
        [
            {
                "entry_id": "private-entry",
                "domain": "allpowers_ble",
                "state": "loaded",
            }
        ],
    )
    if notification_mode == "refresh_unavailable":
        device.refresh_button = None
    environment_data = {
        "schema_version": 1,
        "home_assistant": {},
        "runner_host": {},
        "integration": {"build_match": "verified"},
    }
    plan = {
        "requested_tier": "bronze",
        "steps": [
            {
                "id": "read_only_probe",
                "feature": "telemetry",
                "action": "read_only",
                "eligibility": "eligible",
                "required_evidence": ["fresh telemetry", "physical plausibility"],
            },
            {
                "id": "physical_plausibility_observation",
                "feature": "telemetry",
                "action": "manual",
                "eligibility": "eligible",
                "required_evidence": [
                    "separate operator observation",
                    "fresh telemetry context",
                ],
            },
        ],
        "device": {
            "model": "R600",
            "hardware_revision": "0.3",
            "firmware_revision": "0.2",
            "build_provenance": {"build_match": "verified"},
        },
    }
    session = {
        "schema_version": 1,
        "run_id": run_id,
        "qualification_status": "inconclusive",
        "mode": "read_only_preflight",
        "scenario_id": "read_only_snapshot",
        "started_at": datetime.now(UTC).isoformat(),
        "route": {"requested": "active_proxy"},
        "integration_build": {"build_match": "verified"},
        "test_plan": plan,
        "device": {
            "model": {"value": "R600", "verified": True},
            "hardware_version": {"value": "0.3", "verified": True},
            "firmware_version": {"value": "0.2", "verified": True},
        },
    }
    run_dir = storage.write_run(
        tmp_path / "bronze-runs", "runner", environment_data, session
    )

    sample_times = []

    def read_sample(*_args: Any) -> dict[str, Any]:
        sample_times.append(elapsed_sleep[0])
        return sample

    monkeypatch.setattr(cli, "read_only_sample", read_sample)
    monkeypatch.setattr(cli, "_has_verified_telemetry", lambda _sample: True)
    monkeypatch.setattr(cli, "sleep", advance_sleep)
    monkeypatch.setattr("builtins.input", lambda _prompt: "1")

    result = cli._execute_tier_suite(
        cast(Any, api_fake),
        Namespace(route="active_proxy", non_interactive=False),
        device,
        environment_data,
        run_dir,
        run_id,
        plan,
        None,
    )

    _assert_bronze_probe_publication(
        run_dir,
        tmp_path,
        api_fake,
        result,
        expected_probe,
        notification_mode,
        rest_sample_age,
        expected_public_event,
        use_production_client,
        elapsed_sleep,
        sample_times,
    )
