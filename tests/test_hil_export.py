"""Archive confirmation and integrity tests for HIL exports."""

import json
import hashlib
from copy import deepcopy
from pathlib import Path
from typing import Any
import zipfile

import pytest

from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.storage import write_run, write_scenario_progress
from scripts.hil.trace import _save_private_trace


def test_public_settings_projection_preserves_encoder_reserved_bits(
    settings_frame: bytes,
) -> None:
    from custom_components.allpowers_ble.protocol.codec import (
        SettingsData,
        decode_notification,
        encode_settings_control,
        updated_settings,
    )
    from scripts.hil.evidence import _public_setting_states

    current = decode_notification(settings_frame)
    assert isinstance(current, SettingsData)
    request = encode_settings_control(updated_settings(current, eco_timeout_hours=6))

    projected = _public_setting_states(request)

    assert projected == {
        "eco_mode": current.eco_enabled,
        "work_mode": int(current.work_mode),
        "car_charger": current.car_charger_enabled,
        "eco_timeout": 6,
    }
    assert request[7] & 0xA0 == 0xA0
    unsupported_mode = bytearray(request)
    unsupported_mode[7] = (unsupported_mode[7] & ~0x06) | 0x06
    checksum = 0
    for value in unsupported_mode[:-1]:
        checksum ^= value
    unsupported_mode[-1] = checksum
    assert _public_setting_states(bytes(unsupported_mode)) is None
    malformed = bytearray(request)
    malformed[-1] ^= 1
    assert _public_setting_states(bytes(malformed)) is None


def _run(path: Path) -> None:
    path.mkdir()
    (path / "environment.json").write_text(
        json.dumps({"schema_version": 1}), encoding="utf-8"
    )
    (path / "session.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "qualification_status": "inconclusive",
            }
        ),
        encoding="utf-8",
    )


def _rewrite_archive_members(
    archive: Path,
    destination: Path,
    updates: dict[str, bytes],
    manifest_updates: dict[str, Any] | None = None,
) -> None:
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    contents.update({f"public/{name}": payload for name, payload in updates.items()})
    manifest = json.loads(contents["public/manifest.json"])
    if manifest_updates:
        manifest.update(manifest_updates)
    manifest["files"] = [
        {
            "name": name.removeprefix("public/"),
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        for name, payload in sorted(contents.items())
        if name != "public/manifest.json"
    ]
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, payload in contents.items():
            target.writestr(name, payload)


def _rewrite_archive_manifest(
    archive: Path, destination: Path, changes: dict[str, Any]
) -> None:
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(contents["public/manifest.json"])
    manifest.update(changes)
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, payload in contents.items():
            target.writestr(name, payload)


def test_export_requires_confirmation_and_archive_verifies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = tmp_path / "run"
    _run(run)
    with pytest.raises(HAAPIError):
        export_archive(run, confirmed=False)
    console_preview = json.loads(capsys.readouterr().out)
    assert "files" in console_preview
    assert not (run / "hil-evidence.zip").exists()

    archive = export_archive(run, confirmed=True)
    manifest = verify_public_archive(archive)
    assert manifest["export_confirmed"] is True
    assert manifest["qualification_status"] == "inconclusive"
    previous = archive.read_bytes()
    with pytest.raises(HAAPIError):
        export_archive(run, confirmed=False)
    assert archive.read_bytes() == previous


@pytest.mark.parametrize("answer", ["no", pytest.param(None, id="cancel")])
def test_export_preview_reaches_interaction_adapter_before_consent_and_no_zip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    answer: str | None,
) -> None:
    from scripts.hil import cli
    from scripts.hil.interaction import InteractionResult
    from tests.hil.support.interactions import CallbackInteractionAdapter

    run = tmp_path / "run"
    _run(run)
    response = InteractionResult(cancelled=True) if answer is None else answer
    interaction = CallbackInteractionAdapter(
        lambda _event: response,
        render_messages=False,
    )

    result = cli.main(["export", str(run)], repo_root=tmp_path, interaction=interaction)

    assert result == 2
    assert capsys.readouterr().out == ""
    messages = [event for event in interaction.events if event.kind == "message"]
    prompts = [event for event in interaction.events if event.kind == "prompt"]
    assert len(prompts) == 1
    preview_event = messages[0]
    preview = json.loads(preview_event.text)
    assert set(preview) >= {
        "files",
        "file_sizes",
        "captures",
        "omissions",
        "limitations",
    }
    assert {"environment.json", "manifest.json", "report.md", "session.json"} <= set(
        preview["files"]
    )
    assert preview["qualification_status"] == "inconclusive"
    assert prompts[0].text == "Type EXPORT to create the local public evidence ZIP: "
    assert prompts[0].choices == ("EXPORT",)
    assert interaction.events.index(preview_event) < interaction.events.index(
        prompts[0]
    )
    if answer is None:
        assert messages[-1].text == "HIL preflight interrupted"
        assert interaction.events.index(prompts[0]) < interaction.events.index(
            messages[-1]
        )
    assert not (run / "hil-evidence.zip").exists()


@pytest.mark.parametrize("invalid_measurement", [False, True])
def test_guided_tier_execution_exports_only_bound_privacy_safe_summary(
    tmp_path: Path, invalid_measurement: bool
) -> None:
    run = tmp_path / "guided"
    private = run
    private.mkdir(parents=True)
    (private / "environment.json").write_text(
        json.dumps({"schema_version": 1}), encoding="utf-8"
    )
    (private / "session.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "qualification_status": "inconclusive",
                "device_id": "PRIVATE_DEVICE_ID",
            }
        ),
        encoding="utf-8",
    )
    artifact = private / "tier-dc_output_cycle.json"
    artifact.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "step_id": "dc_output_cycle",
                "outcome": "pass",
                "initial_state": "off",
                "target_state": "on",
                "physical_change_outcome": "correct",
                "restored_state": "off",
                "physical_restore_outcome": "correct",
                "actions": [],
            }
        ),
        encoding="utf-8",
    )
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "requested_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "steps": [
                    {
                        "step_id": "dc_output_cycle",
                        "outcome": "pass",
                        "human_review": "pending",
                        "machine_evidence": [{"path": artifact.name, "sha256": digest}],
                        "reason": "contains private detail and must not be exported",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (private / "tier-bronze-read-only.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "step_id": "read_only_probe",
                "sample_sha256": ["a" * 64, "b" * 64],
                "samples": [
                    {
                        "sampled_at_utc": "2026-11-09T12:00:00+00:00",
                        "telemetry": {
                            "battery": {
                                "value": "50" if invalid_measurement else 50,
                                "verified": True,
                                "source": "ha_rest_entity_state",
                                "sample_age_seconds": 5,
                                "entity_id": "sensor.private_battery",
                            },
                            "telemetry_available": {"value": "on", "verified": True},
                        },
                    },
                    {
                        "sampled_at_utc": "2026-11-09T12:00:01+00:00",
                        "telemetry": {
                            "battery": {
                                "value": "51" if invalid_measurement else 51,
                                "verified": True,
                                "source": "ha_rest_entity_state",
                                "sample_age_seconds": 4,
                            },
                            "telemetry_available": {"value": "on", "verified": True},
                        },
                    },
                ],
                "fresh_verified_samples": True,
                "physical_observation": "plausible",
            }
        ),
        encoding="utf-8",
    )

    archive = export_archive(run, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        payload = exported.read("public/tier-execution.json")
        artifacts_payload = exported.read("public/tier-artifacts.json")
        bronze_payload = exported.read("public/tier-bronze-read-only.json")
        complete_archive = b"".join(exported.read(name) for name in exported.namelist())
    public = json.loads(payload)
    assert public["attained_tier"] is None
    assert public["qualification_status"] == "inconclusive"
    assert public["steps"] == [
        {
            "step_id": "dc_output_cycle",
            "outcome": "pass",
            "human_review": "pending",
            "machine_evidence_sha256": [digest],
            "machine_evidence": [
                {"artifact_id": "step-01-evidence-01", "source_sha256": digest}
            ],
        }
    ]
    assert b"PRIVATE_DEVICE_ID" not in payload
    assert b"tier-dc-output.json" not in payload
    assert b"private detail" not in payload
    assert b"PRIVATE_DEVICE_ID" not in artifacts_payload
    assert b"private/" not in artifacts_payload
    assert b"0123456789abcdef" not in complete_archive
    public_artifacts = json.loads(artifacts_payload)["artifacts"]
    assert public_artifacts[0]["content"]["kind"] == "guided_step_evidence"
    assert public_artifacts[0]["content"]["physical_change_outcome"] == "correct"
    bronze = json.loads(bronze_payload)
    assert bronze["protocol_probe"] == "not_observed"
    assert bronze["qualification_status"] == "inconclusive"
    assert bronze["fresh_verified_samples"] is not invalid_measurement
    assert [
        sample["telemetry"]["battery"]["value"] for sample in bronze["samples"]
    ] == ([None, None] if invalid_measurement else [50, 51])
    assert b"sensor.private_battery" not in bronze_payload
    assert verify_public_archive(archive)["qualification_status"] == "inconclusive"

    artifact.write_text(json.dumps({"outcome": "tampered"}), encoding="utf-8")
    with pytest.raises(HAAPIError, match="(?i)guided tier evidence digest mismatch"):
        export_archive(run, confirmed=True)


def test_public_guided_artifacts_reject_tampered_private_paths(
    tmp_path: Path,
) -> None:
    run = tmp_path / "guided"
    private = run
    private.mkdir(parents=True)
    (private / "environment.json").write_text(
        json.dumps({"schema_version": 1}), encoding="utf-8"
    )
    (private / "session.json").write_text(
        json.dumps({"schema_version": 1, "run_id": "0123456789abcdef"}),
        encoding="utf-8",
    )
    artifact = private / "tier-dc_output_cycle.json"
    artifact.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "step_id": "dc_output_cycle",
                "outcome": "inconclusive",
                "actions": [],
            }
        ),
        encoding="utf-8",
    )
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "requested_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "steps": [
                    {
                        "step_id": "dc_output_cycle",
                        "outcome": "inconclusive",
                        "machine_evidence": [{"path": artifact.name, "sha256": digest}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    archive = export_archive(run, confirmed=True)
    bundle = json.loads(zipfile.ZipFile(archive).read("public/tier-artifacts.json"))
    bundle["artifacts"][0]["content"]["private_path"] = "/private/session.json"
    tampered = tmp_path / "private-path.zip"
    _rewrite_archive_members(
        archive,
        tampered,
        {"tier-artifacts.json": (json.dumps(bundle) + "\n").encode()},
    )
    with pytest.raises(HAAPIError, match="Invalid public guided artifact entry"):
        verify_public_archive(tampered)


def test_blocked_output_run_is_retained_in_public_report(tmp_path: Path) -> None:
    from argparse import Namespace
    from types import SimpleNamespace

    from scripts.hil.discovery import Device
    from scripts.hil.outputs import _execute_output_suite
    from scripts.hil.scenarios import load_scenarios
    from scripts.hil.storage import write_scenario_progress

    run_id = "0123456789abcdef"
    run = write_run(
        tmp_path,
        "blocked-output",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": run_id,
            "qualification_status": "inconclusive",
        },
    )
    services = SimpleNamespace(
        load_scenarios=load_scenarios,
        device_fingerprint=lambda *args: "a" * 64,
        write_scenario_progress=write_scenario_progress,
    )
    device = Device(
        device_id="private-device-id",
        model="S200",
        hardware=None,
        firmware=None,
        state_entities={},
        entry_state=None,
        config_entry_id=None,
    )

    result = _execute_output_suite(
        SimpleNamespace(origin="http://home-assistant.local"),
        Namespace(
            scenario_id="output_ac_cycle", non_interactive=False, route="local_adapter"
        ),
        device,
        {},
        run,
        run_id,
        services,
    )

    assert result == 2
    archive = export_archive(run, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        report = exported.read("public/report.md").decode("utf-8")

    assert scenarios["qualification_status"] == "inconclusive"
    assert len(scenarios["steps"]) == 1
    step = scenarios["steps"][0]
    assert step["step_id"] == "output_preflight"
    assert step["outcome"] == "not_applicable"
    assert step["limitation_reason"] == "precondition_or_observation_incomplete"
    assert "`output_preflight`: **not_applicable**" in report
    assert "limitation `precondition_or_observation_incomplete`" in report
    assert verify_public_archive(archive)["qualification_status"] == "inconclusive"


def test_interrupted_zip_export_cleans_temp_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = tmp_path / "run"
    _run(run)
    archive = export_archive(run, confirmed=True)
    previous = archive.read_bytes()

    def interrupt_write(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(zipfile.ZipFile, "writestr", interrupt_write)
    with pytest.raises(KeyboardInterrupt):
        export_archive(run, confirmed=True)
    assert archive.read_bytes() == previous
    assert list(run.glob(".hil-evidence.zip.*.tmp")) == []

    monkeypatch.undo()
    retried = export_archive(run, confirmed=True)
    assert retried == archive
    assert verify_public_archive(retried)["export_confirmed"] is True


def test_archive_reimport_rejects_tampered_public_member(tmp_path: Path) -> None:
    run = tmp_path / "run"
    _run(run)
    archive = export_archive(run, confirmed=True)
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(tampered, "w") as target:
        for member in source.infolist():
            content = source.read(member.filename)
            if member.filename == "public/report.md":
                content += b"private-token"
            target.writestr(member.filename, content)
    with pytest.raises(HAAPIError):
        verify_public_archive(tampered)


def test_archive_reimport_rejects_extra_member(tmp_path: Path) -> None:
    run = tmp_path / "run"
    _run(run)
    archive = export_archive(run, confirmed=True)
    tampered = tmp_path / "extra-member.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(tampered, "w") as target:
        for member in source.infolist():
            target.writestr(member.filename, source.read(member.filename))
        target.writestr("public/unexpected.txt", b"private data")

    with pytest.raises(HAAPIError, match="Unsafe HIL archive members"):
        verify_public_archive(tampered)


def test_archive_reimport_rejects_malformed_zip(tmp_path: Path) -> None:
    malformed = tmp_path / "malformed.zip"
    malformed.write_bytes(b"this is not a ZIP archive")

    with pytest.raises(HAAPIError, match="Invalid HIL archive"):
        verify_public_archive(malformed)


@pytest.mark.parametrize(
    ("member", "payload", "error"),
    [
        (
            "environment.json",
            {"schema_version": 1, "source_schema_version": 1, "data": {}},
            "Unsupported JSON schema",
        ),
        (
            "scenarios.json",
            {
                "schema_version": 1,
                "source_schema_version": 2,
                "scenario_id": "output_ac_cycle",
                "qualification_status": "inconclusive",
                "steps": [],
            },
            "Unsupported JSON schema",
        ),
        (
            "session.json",
            {
                "schema_version": 1,
                "source_schema_version": 1,
                "data": {"qualification_status": "inconclusive"},
            },
            "Unsupported JSON schema",
        ),
        (
            "session.json",
            {
                "schema_version": 2,
                "source_schema_version": 1,
                "data": {
                    "run_id": "0123456789abcdef",
                    "qualification_status": "inconclusive",
                    "started_at": {"unexpected": "object"},
                },
            },
            "Invalid public session timestamp",
        ),
        (
            "frames.jsonl",
            {
                "schema_version": 2,
                "capture_id": "capture-0001",
                "seq": 1,
                "direction": "tx",
                "command_type": "status_request",
                "frame_validation": "validated_tx",
                "session_generation": "1",
                "payload_omitted": True,
            },
            "Malformed JSONL",
        ),
        (
            "frames.jsonl",
            {
                "schema_version": 2,
                "capture_id": "capture-0001",
                "seq": 1,
                "direction": "tx",
                "command_type": "status_request",
                "frame_validation": "validated_tx",
                "session_generation": 1_000_001,
                "payload_omitted": True,
            },
            "Malformed JSONL",
        ),
    ],
)
def test_archive_verifier_rejects_rehashed_schema_and_type_tampering(
    tmp_path: Path, member: str, payload: dict[str, Any], error: str
) -> None:
    run = tmp_path / "run"
    _run(run)
    archive = export_archive(run, confirmed=True)
    tampered = tmp_path / "tampered-contract.zip"
    if member.endswith(".jsonl"):
        data = (json.dumps(payload, sort_keys=True) + "\n").encode()
        updates = {member: data}
    else:
        updates = {
            member: (json.dumps(payload, sort_keys=True, indent=2) + "\n").encode()
        }
    _rewrite_archive_members(archive, tampered, updates)

    with pytest.raises(HAAPIError, match=error):
        verify_public_archive(tampered)


def test_environment_export_omits_sensitive_and_unknown_source_fields(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private_ip = "192.0.2.123"
    host_secret = "secret-hostname.internal"
    env = {
        "schema_version": 1,
        "home_assistant": {
            "os": {"value": "Linux", "source": "runner_platform"},
            "cpu": {"value": private_ip, "source": "runner_platform"},
            "hostname": host_secret,
        },
        "private_network": private_ip,
    }
    write_run(
        tmp_path,
        "sensitive-environment",
        env,
        {
            "schema_version": 1,
            "run_id": run_id,
            "qualification_status": "inconclusive",
        },
    )

    archive = export_archive(tmp_path / "sensitive-environment", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        members = b"".join(exported.read(name) for name in exported.namelist())
        environment = json.loads(exported.read("public/environment.json"))

    assert private_ip.encode() not in members
    assert host_secret.encode() not in members
    assert "cpu" not in environment["data"]["home_assistant"]
    assert "hostname" not in environment["data"]["home_assistant"]
    assert environment["omitted"] == ["unknown_source_fields"]
    verify_public_archive(archive)


def test_tier_plan_export_drops_unrecognized_sensitive_reason(tmp_path: Path) -> None:
    sensitive_reason = "blocked for 192.0.2.123 at AA:BB:CC:DD:EE:FF"
    run = write_run(
        tmp_path,
        "sensitive-tier-plan",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
            "test_plan": {
                "schema_version": 1,
                "requested_tier": "bronze",
                "attained_tier": None,
                "review_state": "pending",
                "device": {
                    "model": "R600",
                    "hardware_revision": "0.3",
                    "firmware_revision": "1.1",
                    "verified_route": None,
                },
                "operator_actions_estimate": 1,
                "steps": [
                    {
                        "id": "read_only_probe",
                        "feature": "telemetry",
                        "eligibility": "blocked",
                        "outcome": "pending",
                        "reasons": [sensitive_reason],
                        "human_review": "pending",
                    }
                ],
            },
        },
    )

    archive = export_archive(run, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        members = {name: exported.read(name) for name in exported.namelist()}
    session = json.loads(members["public/session.json"])
    combined = b"".join(members.values())

    assert sensitive_reason.encode() not in combined
    assert "test_plan" not in session["data"]
    verify_public_archive(archive)


def test_tier_plan_export_and_verifier_reject_forged_pass(tmp_path: Path) -> None:
    plan = {
        "schema_version": 1,
        "requested_tier": "bronze",
        "attained_tier": None,
        "review_state": "pending",
        "device": {
            "model": "R600",
            "hardware_revision": "0.3",
            "firmware_revision": "1.1",
            "verified_route": None,
        },
        "operator_actions_estimate": 1,
        "steps": [
            {
                "id": "read_only_probe",
                "feature": "telemetry",
                "eligibility": "eligible",
                "outcome": "pending",
                "reasons": [],
                "human_review": "pending",
            }
        ],
    }
    run = write_run(
        tmp_path,
        "forged-private-tier-pass",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
            "test_plan": {
                **plan,
                "steps": [
                    {
                        **plan["steps"][0],
                        "outcome": "pass",
                        "human_review": "accepted",
                    }
                ],
            },
        },
    )

    private_forgery_archive = export_archive(run, confirmed=True)
    with zipfile.ZipFile(private_forgery_archive) as exported:
        public = {name: exported.read(name) for name in exported.namelist()}
    public_session = json.loads(public["public/session.json"])
    assert "test_plan" not in public_session["data"]
    verify_public_archive(private_forgery_archive)

    pending_run = write_run(
        tmp_path,
        "public-tier-pass-verifier",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "1123456789abcdef",
            "qualification_status": "inconclusive",
            "test_plan": plan,
        },
    )
    pending_archive = export_archive(pending_run, confirmed=True)
    with zipfile.ZipFile(pending_archive) as exported:
        forged_session = json.loads(exported.read("public/session.json"))
    # Start with a valid public plan, then forge a PASS and human review.
    forged_session["data"]["test_plan"]["steps"][0]["outcome"] = "pass"
    forged_session["data"]["test_plan"]["steps"][0]["human_review"] = "accepted"
    forged_archive = tmp_path / "forged-public-tier-pass.zip"
    _rewrite_archive_members(
        pending_archive,
        forged_archive,
        {
            "session.json": (
                json.dumps(forged_session, sort_keys=True, indent=2) + "\n"
            ).encode()
        },
    )
    with pytest.raises(HAAPIError, match="Invalid public guided tier plan"):
        verify_public_archive(forged_archive)


def test_environment_export_rejects_embedded_ip_and_hostname_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hil import environment

    monkeypatch.setattr(
        environment,
        "platform",
        type(
            "PlatformFacts",
            (),
            {
                "system": staticmethod(lambda: "Linux"),
                "machine": staticmethod(lambda: "x86_64"),
                "release": staticmethod(lambda: "6.8.0"),
                "processor": staticmethod(lambda: "Intel Core i7 homebox.local"),
                "python_version": staticmethod(lambda: "3.14.0"),
            },
        ),
    )
    monkeypatch.setattr(
        environment, "local_commit", lambda: environment.unknown("unavailable")
    )
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "1.2.3")

    malicious_version = "2026.10.4.192.168.1.25"
    env = environment.build_environment(
        {"version": malicious_version, "installation_type": "Home Assistant OS"},
        {"version": "1.2.3"},
    )
    write_run(
        tmp_path,
        "embedded-identifiers",
        env,
        {"schema_version": 1, "run_id": "0123456789abcdef"},
    )
    archive = export_archive(tmp_path / "embedded-identifiers", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        public_members = {name: exported.read(name) for name in exported.namelist()}
    combined = b"".join(public_members.values())
    assert b"192.168.1.25" not in combined
    assert b"homebox.local" not in combined
    public_environment = json.loads(public_members["public/environment.json"])
    assert "version" not in public_environment["data"]["home_assistant"]
    assert "cpu" not in public_environment["data"]["runner_host"]
    monkeypatch.setattr(
        environment.platform,
        "processor",
        lambda: "Intel Core i7-10700K",
    )
    normal_env = environment.build_environment(
        {"version": "2026.10.4", "installation_type": "Home Assistant OS"},
        {"version": "1.2.3"},
    )
    write_run(
        tmp_path,
        "ordinary-environment",
        normal_env,
        {"schema_version": 1, "run_id": "1123456789abcdef"},
    )
    normal_archive = export_archive(tmp_path / "ordinary-environment", confirmed=True)
    with zipfile.ZipFile(normal_archive) as exported:
        normal_public = json.loads(exported.read("public/environment.json"))
    assert normal_public["data"]["home_assistant"]["version"]["value"] == "2026.10.4"
    assert (
        normal_public["data"]["runner_host"]["cpu"]["value"] == "Intel Core i7-10700K"
    )


def test_device_version_export_omits_ip_and_verifier_rejects_forged_ip(
    tmp_path: Path,
) -> None:
    ip_address = "192.168.1.25"
    run = write_run(
        tmp_path,
        "device-ip-version",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
            "device": {
                "model": {"value": "S200", "verified": True},
                "hardware_version": {"value": ip_address, "verified": True},
                "firmware_version": {"value": "1.2.3", "verified": True},
            },
        },
    )
    archive = export_archive(run, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        members = {name: exported.read(name) for name in exported.namelist()}
        session = json.loads(members["public/session.json"])
    combined = b"".join(members.values())
    assert ip_address.encode() not in combined
    assert "hardware_version" not in session["data"]["device"]
    assert session["data"]["device"]["firmware_version"]["value"] == "1.2.3"
    assert verify_public_archive(archive)["qualification_status"] == "inconclusive"

    session["data"]["device"]["hardware_version"] = {
        "value": ip_address,
        "source": "ha_device_registry",
        "verified": True,
    }
    forged = tmp_path / "forged-device-ip.zip"
    _rewrite_archive_members(
        archive,
        forged,
        {
            "session.json": (
                json.dumps(session, sort_keys=True, indent=2) + "\n"
            ).encode()
        },
    )
    with pytest.raises(HAAPIError, match="Unsafe public device values"):
        verify_public_archive(forged)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"qualification_status": "pass"}, "Unsupported HIL archive manifest"),
        (
            {
                "build_provenance": {
                    "installed_manifest_version": "9.9.9",
                    "verification": "mismatch",
                    "runner_checkout_commit": "b" * 40,
                }
            },
            "disagrees with environment",
        ),
    ],
)
def test_archive_verifier_rejects_contradictory_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], error: str
) -> None:
    from scripts.hil import environment

    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: {
            "value": "a" * 40,
            "source": "runner_git_checkout",
            "verified": True,
        },
    )
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "2.0.0")
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: ("a" * 64, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    env = environment.build_environment(
        {"version": "2026.10.4", "installation_type": "Home Assistant OS"},
        {"version": "1.0.0"},
        remote_fingerprint="b" * 64,
    )
    run = write_run(
        tmp_path,
        "manifest-consistency",
        env,
        {"schema_version": 1, "run_id": "0123456789abcdef"},
    )
    archive = export_archive(run, confirmed=True)
    tampered = tmp_path / "contradictory-manifest.zip"
    _rewrite_archive_manifest(archive, tampered, changes)

    with pytest.raises(HAAPIError, match=error):
        verify_public_archive(tampered)


def test_validated_private_trace_exports_allowlisted_events_and_frame_metadata(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "trace-run",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    route_event = {
        "schema_version": 2,
        "seq": 1,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 0.0,
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "layer": "gatt_api",
        "session_generation": 1,
        "observed_route": "local_adapter",
        "event": "route_observed",
        "backend_kind": "bluez",
        "evidence": "bluez_device_path",
    }
    event = {
        "schema_version": 2,
        "seq": 2,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 1.0,
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "layer": "gatt_api",
        "session_generation": 1,
        "observed_route": "local_adapter",
        "event": "write_attempt",
        "transaction_id": "private-tx-id",
        "vendor_private": "do-not-export-token",
    }
    submitted = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 3,
        "event": "transaction_submitted",
        "transaction_kind": "output",
    }
    confirmed = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 4,
        "event": "transaction_confirmed",
        "reason": "matching_validated_telemetry",
    }
    received = {
        **{key: value for key, value in event.items() if key != "vendor_private"},
        "seq": 5,
        "event": "notification_received",
    }
    frame = {
        **{k: v for k, v in event.items() if k != "vendor_private"},
        "direction": "tx",
        "command_type": "output_control",
        "frame_validation": "validated_tx",
        "hex": "a565b1000106010000000000",
    }
    rx_frame = {
        **received,
        "direction": "rx",
        "command_type": "unknown",
        "frame_validation": "unvalidated_chunk",
        "hex": "deadbeef",
    }
    trace = {
        "schema_version": 2,
        "capture_scope": "runtime_entry",
        "capture_id": "capture-private-id",
        "run_id": run_id,
        "scenario_id": "output_ac_cycle",
        "requested_route": "auto",
        "capture_layer": "gatt_api_not_rf",
        "private_raw_bytes": True,
        "has_gatt_frames": True,
        "closed": True,
        "expired": False,
        "termination_reason": "requested_stop",
        "qualification_allowed": False,
        "observed_route": "local_adapter",
        "complete": True,
        "dropped_events": 0,
        "dropped_frames": 0,
        "event_count": 5,
        "frame_count": 2,
        "events": [route_event, event, submitted, confirmed, received],
        "frames": [frame, rx_frame],
        "route_observations": [
            {
                "session_generation": 1,
                "seq": 1,
                "utc": "2026-11-05T00:00:00+00:00",
                "elapsed_ms": 0.0,
                "observed_route": "local_adapter",
                "backend_kind": "bluez",
                "evidence": "bluez_device_path",
                "adapter_id": "hci0",
            }
        ],
    }
    trace_dir = private / "traces" / "output_ac_cycle"
    trace_dir.mkdir(parents=True)
    _save_private_trace(trace_dir, trace)
    cleanup_trace = deepcopy(trace)
    cleanup_trace["capture_id"] = "cleanup-capture-id"
    for record in cleanup_trace["events"] + cleanup_trace["frames"]:
        if record.get("transaction_id"):
            record["transaction_id"] = "private-cleanup-tx-id"
    cleanup_dir = private / "traces" / "output_ac_cycle_cleanup"
    cleanup_dir.mkdir(parents=True)
    _save_private_trace(cleanup_dir, cleanup_trace)
    write_scenario_progress(
        private,
        run_id,
        "output_ac_cycle",
        "a" * 64,
        [
            {
                "step_id": "ac_on",
                "outcome": "pass",
                "trace": "traces/output_ac_cycle",
                "transaction": {
                    "transaction_id": "private-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "cleanup_trace": "traces/output_ac_cycle_cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "pre_state": "off",
                "post_state": "on",
                "physical_outcome": "yes",
                "started_utc": "2026-11-05T00:00:00+00:00",
                "elapsed_seconds": 1.5,
            }
        ],
    )
    tier_evidence = [
        {
            "path": f"traces/output_ac_cycle/{name}",
            "sha256": hashlib.sha256((trace_dir / name).read_bytes()).hexdigest(),
        }
        for name in ("trace.json", "events.jsonl", "frames.jsonl")
    ]
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": run_id,
                "requested_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "steps": [
                    {
                        "step_id": "ac_output_cycle",
                        "outcome": "pass",
                        "machine_evidence": tier_evidence,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    archive = export_archive(tmp_path / "trace-run", confirmed=True)
    with zipfile.ZipFile(archive) as evidence:
        members = evidence.namelist()
        assert "public/events.jsonl" in members
        assert "public/frames.jsonl" in members
        combined = b"".join(evidence.read(name) for name in members)
        tier_artifacts = json.loads(evidence.read("public/tier-artifacts.json"))[
            "artifacts"
        ]
        assert {item["content"]["kind"] for item in tier_artifacts} == {
            "gatt_trace_metadata",
            "gatt_events",
            "gatt_frames",
        }
        scenarios = json.loads(evidence.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "output_ac_cycle"
        assert scenarios["steps"][0]["target"] == "ac_output"
        assert scenarios["steps"][0]["expected"] == "on"
        assert scenarios["steps"][0]["actual"] == "on"
        assert scenarios["steps"][0]["observation"]["pre_state"] == "off"
        assert scenarios["steps"][0]["observation_evidence"] == ["capture-0001:1"]
        assert scenarios["steps"][0]["evidence"] == [
            "capture-0001:2",
            "capture-0001:3",
            "capture-0001:4",
        ]
        assert scenarios["steps"][0]["missing_evidence"] is False
        assert scenarios["steps"][0]["cleanup_evidence"] == [
            "capture-0002:2",
            "capture-0002:3",
            "capture-0002:4",
        ]
        assert scenarios["steps"][0]["cleanup_missing_evidence"] is False
        public_frames = [
            json.loads(line)
            for line in evidence.read("public/frames.jsonl").splitlines()
        ]
        assert public_frames[0]["payload_omitted"] is True
        assert public_frames[0]["frame_validation"] == "validated_tx"
        assert public_frames[1]["direction"] == "rx"
        assert public_frames[1]["command_type"] == "unknown"
        assert public_frames[1]["frame_validation"] == "unvalidated_chunk"
        assert b"capture-0001:2" in evidence.read("public/report.md")
        assert b"Scenario: `output_ac_cycle`" in evidence.read("public/report.md")
        assert b"expected `on`; observed `on`" in evidence.read("public/report.md")
    assert b"do-not-export-token" not in combined
    assert b"a565b1000106010000000000" not in combined
    assert b"deadbeef" not in combined
    assert b"capture-private-id" not in combined
    assert b"private-tx-id" not in combined
    assert b"capture-0001" in combined
    assert verify_public_archive(archive)["captures"]["complete"] is True

    with zipfile.ZipFile(archive) as source:
        members = {name: source.read(name) for name in source.namelist()}
    base_manifest = json.loads(members["public/manifest.json"])

    duplicate_events = [
        json.loads(line) for line in members["public/events.jsonl"].splitlines()
    ]
    duplicate_events.append(deepcopy(duplicate_events[1]))
    duplicate_frames = [
        json.loads(line) for line in members["public/frames.jsonl"].splitlines()
    ]
    duplicate_frames.append(deepcopy(duplicate_frames[0]))
    duplicate_frames[-1]["command_type"] = "status_request"
    capture_counts = deepcopy(base_manifest["captures"])
    capture_counts["events"] += 1
    capture_counts["frames"] += 1
    capture_row = next(
        row
        for row in capture_counts["by_capture"]
        if row["capture_id"] == "capture-0001"
    )
    capture_row["events"] += 1
    capture_row["frames"] += 1
    ambiguous = tmp_path / "duplicate-public-references.zip"
    _rewrite_archive_members(
        archive,
        ambiguous,
        {
            "events.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_events
            ),
            "frames.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_frames
            ),
        },
        {"captures": capture_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL event reference"):
        verify_public_archive(ambiguous)

    duplicate_frame_rows = [
        json.loads(line) for line in members["public/frames.jsonl"].splitlines()
    ]
    duplicate_frame_rows.append(deepcopy(duplicate_frame_rows[0]))
    duplicate_frame_rows[-1]["command_type"] = "status_request"
    frame_counts = deepcopy(base_manifest["captures"])
    frame_counts["frames"] += 1
    frame_capture_row = next(
        row for row in frame_counts["by_capture"] if row["capture_id"] == "capture-0001"
    )
    frame_capture_row["frames"] += 1
    duplicate_frame = tmp_path / "duplicate-frame-reference.zip"
    _rewrite_archive_members(
        archive,
        duplicate_frame,
        {
            "frames.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in duplicate_frame_rows
            )
        },
        {"captures": frame_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL frame reference"):
        verify_public_archive(duplicate_frame)

    duplicate_capture_counts = deepcopy(base_manifest["captures"])
    duplicate_capture_counts["count"] += 1
    duplicate_capture_counts["by_capture"].append(
        deepcopy(duplicate_capture_counts["by_capture"][0])
    )
    duplicate_capture = tmp_path / "duplicate-capture-summary.zip"
    _rewrite_archive_manifest(
        archive,
        duplicate_capture,
        {"captures": duplicate_capture_counts},
    )
    with pytest.raises(HAAPIError, match="Duplicate HIL capture identity"):
        verify_public_archive(duplicate_capture)

    undeclared_events = [
        json.loads(line) for line in members["public/events.jsonl"].splitlines()
    ]
    undeclared_events[0]["capture_id"] = "capture-9999"
    undeclared = tmp_path / "undeclared-event-capture.zip"
    _rewrite_archive_members(
        archive,
        undeclared,
        {
            "events.jsonl": b"".join(
                (json.dumps(row, sort_keys=True) + "\n").encode()
                for row in undeclared_events
            )
        },
    )
    with pytest.raises(HAAPIError, match="undeclared capture"):
        verify_public_archive(undeclared)

    tampered = tmp_path / "wrong-control-command.zip"
    with zipfile.ZipFile(archive) as source:
        contents = {name: source.read(name) for name in source.namelist()}
    frame_rows = [
        json.loads(line) for line in contents["public/frames.jsonl"].splitlines()
    ]
    frame_rows[0]["command_type"] = "status_request"
    contents["public/frames.jsonl"] = b"".join(
        (json.dumps(row, sort_keys=True) + "\n").encode() for row in frame_rows
    )
    manifest = json.loads(contents["public/manifest.json"])
    frame_manifest = next(
        row for row in manifest["files"] if row["name"] == "frames.jsonl"
    )
    frame_manifest["size"] = len(contents["public/frames.jsonl"])
    frame_manifest["sha256"] = hashlib.sha256(
        contents["public/frames.jsonl"]
    ).hexdigest()
    contents["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for name, content in contents.items():
            target.writestr(name, content)
    with pytest.raises(HAAPIError, match="matching validated control frame"):
        verify_public_archive(tampered)

    cleanup_only_root = write_run(
        tmp_path,
        "cleanup-only",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    incomplete_action_trace = deepcopy(trace)
    incomplete_action_trace["complete"] = False
    incomplete_action_trace["dropped_events"] = 1
    action_dir = cleanup_only_root / "traces" / "action"
    action_dir.mkdir(parents=True)
    _save_private_trace(action_dir, incomplete_action_trace)
    cleanup_only_dir = cleanup_only_root / "traces" / "cleanup"
    cleanup_only_dir.mkdir(parents=True)
    _save_private_trace(cleanup_only_dir, cleanup_trace)
    write_scenario_progress(
        cleanup_only_root,
        run_id,
        "output_ac_cycle",
        "b" * 64,
        [
            {
                "step_id": "ac_on",
                "outcome": "pass",
                "trace": "traces/action",
                "transaction": {
                    "transaction_id": "private-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
                "cleanup_trace": "traces/cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
            },
            {
                "step_id": "restore_original",
                "outcome": "pass",
                "trace": "traces/action",
                "cleanup_trace": "traces/cleanup",
                "cleanup_transaction": {
                    "transaction_id": "private-cleanup-tx-id",
                    "session_generation": 1,
                    "kind": "output",
                    "command_type": "output_control",
                    "write_seq": 2,
                    "submitted_seq": 3,
                    "confirmed_seq": 4,
                },
            },
        ],
    )
    cleanup_only_archive = export_archive(tmp_path / "cleanup-only", confirmed=True)
    with zipfile.ZipFile(cleanup_only_archive) as evidence_zip:
        steps = json.loads(evidence_zip.read("public/scenarios.json"))["steps"]
    incomplete_action, cleanup_only_step = steps
    assert incomplete_action["evidence"] == [
        "capture-0001:2",
        "capture-0001:3",
        "capture-0001:4",
    ]
    assert incomplete_action["missing_evidence"] is True
    assert incomplete_action["cleanup_evidence"] == [
        "capture-0002:2",
        "capture-0002:3",
        "capture-0002:4",
    ]
    assert incomplete_action["cleanup_missing_evidence"] is False
    assert cleanup_only_step["evidence"] == []
    assert cleanup_only_step["missing_evidence"] is True
    assert (
        cleanup_only_step["cleanup_evidence"] == incomplete_action["cleanup_evidence"]
    )
    assert cleanup_only_step["cleanup_missing_evidence"] is False


def test_transaction_reference_requires_submission_and_confirmation() -> None:
    from scripts.hil.evidence import _verified_transaction_references

    event = {"transaction_id": "private-id", "session_generation": 1}
    transaction = {
        "transaction_id": "private-id",
        "session_generation": 1,
        "kind": "output",
        "command_type": "output_control",
        "write_seq": 1,
        "submitted_seq": 2,
        "confirmed_seq": 3,
    }
    events = {
        1: {**event, "seq": 1, "event": "write_attempt"},
        2: {
            **event,
            "seq": 2,
            "event": "transaction_submitted",
            "transaction_kind": "output",
        },
        3: {
            **event,
            "seq": 3,
            "event": "transaction_confirmed",
            "reason": "matching_validated_telemetry",
        },
    }
    frames = {
        1: {
            "event": "write_attempt",
            "direction": "tx",
            "frame_validation": "validated_tx",
            "command_type": "output_control",
            "session_generation": 1,
            "transaction_id": "private-id",
        }
    }
    assert _verified_transaction_references(transaction, events, frames) == [1, 2, 3]
    wrong_command = {1: {**frames[1], "command_type": "status_request"}}
    assert _verified_transaction_references(transaction, events, wrong_command) == []
    assert _verified_transaction_references(transaction, events, {}) == []
    del events[3]
    assert _verified_transaction_references(transaction, events, frames) == []


def test_public_nonwrite_observation_summaries_are_typed_and_redacted() -> None:
    from scripts.hil.evidence import _public_observation, _valid_public_observation

    recovery = _public_observation(
        "recovery_reconnect",
        {
            "step_id": "recovered_session",
            "outcome": "pass",
            "connected": True,
            "status_fresh": True,
            "session_generation_before": 4,
            "session_generation_after": 5,
            "disconnect_observed": True,
            "ha_observation": "ha_recovered",
            "route": "local_adapter",
            "reason": "private address aa:bb:cc:dd:ee:ff recovered",
        },
    )
    assert recovery["expected"] == "verified session observation and fresh status"
    assert recovery["actual"] == "ha_recovered"
    assert recovery["observation"]["session_generation_after"] == 5
    assert recovery["observation"]["route"] == "local_adapter"
    assert recovery["limitation_reason"] == "precondition_or_observation_incomplete"
    assert "aa:bb:cc:dd:ee:ff" not in json.dumps(recovery)

    vendor_stable = _public_observation(
        "recovery_reconnect",
        {
            "step_id": "recovered_session",
            "outcome": "pass",
            "connected": True,
            "status_fresh": True,
            "session_generation_before": 4,
            "session_generation_after": 4,
            "disconnect_observed": False,
            "ha_observation": "ha_stable",
            "operator_app_result": "could_not_connect",
            "fresh_status_telemetry": True,
            "trace_complete": True,
            "route_verified": True,
            "route": "active_proxy",
        },
    )
    assert vendor_stable["actual"] == "ha_stable"
    assert vendor_stable["observation"]["operator_app_result"] == "could_not_connect"
    assert vendor_stable["observation"]["ha_observation"] == "ha_stable"
    assert _valid_public_observation(vendor_stable["observation"])

    soak = _public_observation(
        "soak_24h_observation",
        {
            "step_id": "soak_segment",
            "outcome": "inconclusive",
            "segment": 2,
            "sample_count": 14,
            "measured_seconds": 3900.0,
            "maximum_gap_seconds": 300.0,
            "trace_count": 1,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "restart_discontinuity": True,
            "reason": "process restart makes an unobserved interval unknowable",
        },
    )
    assert soak["expected"] == "24 hours of uninterrupted measured observations"
    assert soak["actual"] == "inconclusive"
    assert soak["observation"]["sample_count"] == 14
    assert soak["observation"]["maximum_gap_seconds"] == 300.0
    assert soak["limitation_reason"] == "restart_discontinuity"
    completed_soak = _public_observation(
        "soak_24h_observation", {"step_id": "soak_segment", "outcome": "pass"}
    )
    assert completed_soak["actual"] == "completed"

    short_stability = _public_observation(
        "short_stability_observation",
        {
            "step_id": "soak_segment",
            "outcome": "inconclusive",
            "segment": 1,
            "sample_count": 8,
            "measured_seconds": 420.0,
            "maximum_gap_seconds": 60.0,
            "trace_count": 1,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "fresh_status_sample_count": 8,
            "status_notification_marker_available": True,
            "status_notifications_observed": 0,
            "route_verified": True,
            "trace_complete": False,
            "disconnect_observed": True,
            "route": "local_adapter",
            "station_model": "R600",
            "station_hardware_revision": "0.3",
            "station_firmware_revision": "0.2",
            "operator_mode": "interactive",
            "reason": "BLE/runtime disconnect observed; physical cause unknown",
        },
    )
    assert (
        short_stability["expected"]
        == "30 minutes of uninterrupted measured observations"
    )
    assert short_stability["actual"] == "inconclusive"
    assert short_stability["observation"]["measured_seconds"] == 420.0
    assert short_stability["observation"]["fresh_status_sample_count"] == 8
    assert (
        short_stability["observation"]["status_notification_marker_available"] is True
    )
    assert short_stability["observation"]["status_notifications_observed"] == 0
    assert short_stability["observation"]["route_verified"] is True
    assert short_stability["observation"]["trace_complete"] is False
    assert short_stability["observation"]["disconnect_observed"] is True
    assert short_stability["observation"]["station_model"] == "R600"
    assert short_stability["observation"]["operator_mode"] == "interactive"

    valid_observation = short_stability["observation"]
    invalid_observations = (
        {**valid_observation, "status_notification_marker_available": "yes"},
        {**valid_observation, "status_notification_marker_available": 1},
        {**valid_observation, "status_notifications_observed": "arbitrary text"},
        {**valid_observation, "status_notifications_observed": True},
        {**valid_observation, "status_notifications_observed": -1},
        {**valid_observation, "status_notifications_observed": 1_000_001},
    )
    assert all(not _valid_public_observation(item) for item in invalid_observations)


def test_recovery_route_observation_exports_with_controlled_scenario_summary(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "recovery",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    event = {
        "schema_version": 1,
        "seq": 1,
        "utc": "2026-11-05T00:00:00+00:00",
        "elapsed_ms": 1.0,
        "run_id": run_id,
        "scenario_id": "recovery_reconnect",
        "layer": "gatt_api",
        "session_generation": 2,
        "observed_route": "unverified",
        "event": "route_observed",
    }
    trace_dir = private / "traces" / "recovery"
    trace_dir.mkdir(parents=True)
    _save_private_trace(
        trace_dir,
        {
            "schema_version": 1,
            "capture_id": "private-recovery-capture",
            "run_id": run_id,
            "scenario_id": "recovery_reconnect",
            "requested_route": "auto",
            "capture_layer": "gatt_api_not_rf",
            "private_raw_bytes": True,
            "has_gatt_frames": False,
            "closed": True,
            "expired": False,
            "termination_reason": "requested_stop",
            "qualification_allowed": False,
            "observed_route": "unverified",
            "complete": True,
            "dropped_events": 0,
            "dropped_frames": 0,
            "event_count": 1,
            "frame_count": 0,
            "events": [event],
            "frames": [],
        },
    )
    write_scenario_progress(
        private,
        run_id,
        "recovery_reconnect",
        "c" * 64,
        [
            {
                "step_id": "baseline",
                "outcome": "pass",
                "connected": True,
                "status_fresh": True,
                "session_generation": 1,
            },
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "vendor-app contention",
                "operator_confirmed": True,
                "operator_app_result": "could_not_connect",
            },
            {
                "step_id": "recovered_session",
                "outcome": "inconclusive",
                "trace": "traces/recovery",
                "connected": True,
                "status_fresh": True,
                "session_generation_before": 1,
                "session_generation_after": 2,
                "disconnect_observed": True,
                "trace_complete": True,
                "route": "unverified",
                "operator_app_result": "could_not_connect",
                "ha_observation": "inconclusive",
                "fresh_status_telemetry": False,
                "route_verified": False,
            },
        ],
    )
    archive = export_archive(tmp_path / "recovery", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "recovery_reconnect"
        recovered = scenarios["steps"][2]
        assert recovered["expected"] == "verified session observation and fresh status"
        assert recovered["actual"] == "inconclusive"
        assert recovered["observation"]["operator_app_result"] == "could_not_connect"
        assert recovered["observation"]["ha_observation"] == "inconclusive"
        assert recovered["observation"]["fresh_status_telemetry"] is False
        assert recovered["observation_evidence"] == ["capture-0001:1"]
        assert recovered["missing_observation_evidence"] is False
        report = exported.read("public/report.md")
        assert b"Scenario: `recovery_reconnect`" in report
        assert b"verified session observation and fresh status" in report
        assert b"operator_app_result `could_not_connect`" in report
        assert b"observed `inconclusive`" in report
        assert b"ha_observation `inconclusive`" in report
        assert b"fresh_status_telemetry `False`" in report
        assert verify_public_archive(archive)["qualification_status"] == "inconclusive"


def test_ordinary_recovery_export_preserves_reconnected_semantics_when_inconclusive(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "ordinary-recovery",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "recovery_reconnect",
        "d" * 64,
        [
            {"step_id": "baseline", "outcome": "pass", "session_generation": 1},
            {
                "step_id": "operator_action",
                "outcome": "pass",
                "action": "route interruption and restoration",
                "operator_confirmed": True,
            },
            {
                "step_id": "recovered_session",
                "outcome": "inconclusive",
                "connected": True,
                "status_fresh": True,
                "session_generation_before": 1,
                "session_generation_after": 2,
                "disconnect_observed": True,
                "trace_complete": False,
                "route": "unverified",
                "route_verified": False,
                "physical_outcome": "unable_to_observe",
            },
        ],
    )

    archive = export_archive(tmp_path / "ordinary-recovery", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        recovered = scenarios["steps"][2]
        assert recovered["outcome"] == "inconclusive"
        assert recovered["actual"] == "reconnected"
        assert "ha_observation" not in recovered["observation"]
        assert recovered["observation"]["route_verified"] is False


def test_soak_summary_exports_metrics_without_private_samples(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "soak",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "soak_24h_observation",
        "d" * 64,
        [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "inconclusive",
                "measured_seconds": 1800.0,
                "sample_count": 7,
                "trace_count": 0,
                "maximum_gap_seconds": 300.0,
                "dropped_traces": 1,
                "clock_discontinuities": 0,
                "restart_discontinuity": True,
                "reason": "process restart makes the unobserved interval unknowable",
            }
        ],
    )
    (private / "soak_samples_001.jsonl").write_text(
        '{"event":"sample","private_state":"192.168.1.25"}\n', encoding="utf-8"
    )
    archive = export_archive(tmp_path / "soak", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        step = scenarios["steps"][0]
        assert scenarios["scenario_id"] == "soak_24h_observation"
        assert step["expected"] == "24 hours of uninterrupted measured observations"
        assert step["actual"] == "inconclusive"
        assert step["observation"]["sample_count"] == 7
        assert step["observation"]["maximum_gap_seconds"] == 300.0
        assert "soak_samples_001.jsonl" not in exported.namelist()
        assert b"192.168.1.25" not in b"".join(
            exported.read(name) for name in exported.namelist()
        )
        assert verify_public_archive(archive)["qualification_status"] == "inconclusive"


def test_short_stability_export_keeps_its_own_scenario_identity(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    private = write_run(
        tmp_path,
        "short-stability",
        {"schema_version": 1},
        {"schema_version": 1, "run_id": run_id},
    )
    write_scenario_progress(
        private,
        run_id,
        "short_stability_observation",
        "e" * 64,
        [
            {
                "step_id": "soak_segment",
                "segment": 1,
                "outcome": "pass",
                "measured_seconds": 1800.0,
                "sample_count": 31,
                "fresh_status_sample_count": 31,
                "trace_count": 6,
                "maximum_gap_seconds": 60.0,
                "dropped_traces": 0,
                "clock_discontinuities": 0,
                "route_verified": True,
                "trace_complete": True,
                "route": "local_adapter",
                "reason": "completed uninterrupted short observation",
            }
        ],
    )
    (private / "stability_samples_001.jsonl").write_text(
        '{"event":"sample","private_state":"192.168.1.25"}\n',
        encoding="utf-8",
    )
    archive = export_archive(tmp_path / "short-stability", confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        scenarios = json.loads(exported.read("public/scenarios.json"))
        assert scenarios["scenario_id"] == "short_stability_observation"
        assert scenarios["scenario_id"] != "soak_24h_observation"
        assert scenarios["steps"][0]["actual"] == "pass"
        assert "stability_samples_001.jsonl" not in exported.namelist()
        assert b"192.168.1.25" not in b"".join(
            exported.read(name) for name in exported.namelist()
        )


def test_real_environment_checkout_and_mismatch_facts_verify(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.hil import environment

    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: {"value": "a" * 40, "source": "runner_git_checkout", "verified": True},
    )
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "2.0.0")
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: ("a" * 64, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    env = environment.build_environment(
        {"version": "2026.10.4", "installation_type": "Home Assistant OS"},
        {"version": "1.0.0"},
        remote_fingerprint="b" * 64,
    )
    write_run(
        tmp_path,
        "environment",
        env,
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
        },
    )
    archive = export_archive(tmp_path / "environment", confirmed=True)
    manifest = verify_public_archive(archive)
    assert manifest["build_provenance"]["runner_checkout_commit"] == "a" * 40
    assert manifest["build_provenance"]["verification"] == "mismatch"
    assert manifest["build_provenance"]["checkout_fingerprint"] == "a" * 64
    assert manifest["build_provenance"]["installed_fingerprint"] == "b" * 64


def test_verified_build_provenance_survives_report_and_public_zip(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.hil import environment

    fingerprint = "c" * 64
    commit = "d" * 40
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed(commit, "runner_git_checkout"),
    )
    facts = environment.build_environment(
        {"version": "2026.10.4", "installation_type": "Home Assistant Core"},
        {"version": "0.3.0"},
        remote_fingerprint=fingerprint,
    )
    assert facts["integration"]["build_match"] == "verified"
    assert facts["integration"]["installed_commit"]["value"] == commit
    assert facts["integration"]["verification_reason"] is None
    assert facts["integration"]["qualification_allowed"] is False

    run = write_run(
        tmp_path,
        "verified-build",
        facts,
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
        },
    )
    archive = export_archive(run, confirmed=True)
    manifest, members, _ = verify_public_archive(archive, include_contents=True)
    assert manifest["build_provenance"]["verification"] == "verified"
    assert manifest["build_provenance"]["installed_commit"] == commit
    public_integration = json.loads(members["environment.json"])["data"]["integration"]
    assert public_integration["build_match"]["verified"] is True
    assert public_integration["installed_commit"]["value"] == commit
    assert commit in members["report.md"].decode()
    assert manifest["qualification_status"] == "inconclusive"


def test_candidate_pending_authorization_survives_real_public_preview_and_export(
    tmp_path: Path,
) -> None:
    run = write_run(
        tmp_path,
        "candidate-plan",
        {"schema_version": 1},
        {
            "schema_version": 1,
            "run_id": "0123456789abcdef",
            "qualification_status": "inconclusive",
            "mode": "guided_tier",
            "test_plan": {
                "schema_version": 1,
                "requested_tier": "silver",
                "execution_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "device": {
                    "model": "S500",
                    "hardware_revision": "0.1",
                    "firmware_revision": "1.0",
                    "profile": "s500-reviewed-candidate",
                    "verified_route": "local_adapter",
                    "build_provenance": {},
                },
                "operator_actions_estimate": 7,
                "restoration_plan": "restore only after separate consent",
                "steps": [
                    {
                        "id": "dc_output_cycle",
                        "feature": "dc_output",
                        "eligibility": "pending_authorization",
                        "outcome": "pending",
                        "reasons": [
                            "candidate needs a fresh, single-use backend HIL grant"
                        ],
                        "human_review": "pending",
                    }
                ],
            },
        },
    )
    private = run
    (private / "tier-execution.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "0123456789abcdef",
                "requested_tier": "silver",
                "execution_tier": "silver",
                "attained_tier": None,
                "review_state": "pending",
                "requested_route": "auto",
                "device": {
                    "model": "S500",
                    "hardware_version": "0.1",
                    "firmware_version": "1.0",
                },
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(HAAPIError, match="explicit confirmation"):
        export_archive(run, confirmed=False)
    archive = export_archive(run, confirmed=True)

    manifest, members, _ = verify_public_archive(archive, include_contents=True)
    public_session = json.loads(members["session.json"])
    plan = public_session["data"]["test_plan"]
    assert plan["steps"][0]["eligibility"] == "pending_authorization"
    assert plan["steps"][0]["reasons"] == [
        "candidate needs a fresh, single-use backend HIL grant"
    ]
    assert plan.get("execution_tier", plan["requested_tier"]) == "silver"
    assert manifest["qualification_status"] == "inconclusive"
