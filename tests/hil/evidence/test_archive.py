"""Archive export confirmation, privacy, and integrity contracts."""

import json
import hashlib
from pathlib import Path
from typing import Any, cast
import zipfile
import pytest
from scripts.hil.api import HAAPIError
from scripts.hil.evidence import export_archive, verify_public_archive
from scripts.hil.guided import build_tier_plan
from scripts.hil.importer import import_archive
from scripts.hil.storage import write_run, write_scenario_progress
from tests.hil.support.archives import _matrix
from tests.hil.support.tier_plans import complete_plan_steps
from tests.hil.support.export_archive_fixtures import (
    _rewrite_archive_manifest,
    _rewrite_archive_members,
    _run,
)


def _verified_archive(path: Path) -> dict[str, Any]:
    result = verify_public_archive(path)
    assert isinstance(result, dict)
    return result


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

    assert current.work_mode is not None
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
    manifest = _verified_archive(archive)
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
    assert _verified_archive(archive)["qualification_status"] == "inconclusive"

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
        cast(Any, SimpleNamespace(origin="http://home-assistant.local")),
        Namespace(
            scenario_id="output_ac_cycle", non_interactive=False, route="local_adapter"
        ),
        device,
        {},
        run,
        run_id,
        cast(Any, services),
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
    assert _verified_archive(archive)["qualification_status"] == "inconclusive"


def test_interrupted_zip_export_cleans_temp_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = tmp_path / "run"
    _run(run)
    archive = export_archive(run, confirmed=True)
    previous = archive.read_bytes()

    def interrupt_write(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(zipfile.ZipFile, "writestr", interrupt_write)
    with pytest.raises(KeyboardInterrupt):
        export_archive(run, confirmed=True)
    assert archive.read_bytes() == previous
    assert list(run.glob(".hil-evidence.zip.*.tmp")) == []

    monkeypatch.undo()
    retried = export_archive(run, confirmed=True)
    assert retried == archive
    assert _verified_archive(retried)["export_confirmed"] is True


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
    plan: dict[str, Any] = complete_plan_steps(
        {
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
    )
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
                    },
                    *plan["steps"][1:],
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

    malicious_version = "2026.11.3.192.168.1.25"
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
        {"version": "2026.11.3", "installation_type": "Home Assistant OS"},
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
    assert normal_public["data"]["home_assistant"]["version"]["value"] == "2026.11.3"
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
    assert _verified_archive(archive)["qualification_status"] == "inconclusive"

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
    ("firmware", "live_fields", "expected_runtime_firmware"),
    [
        ("0xF1", {"raw_hardware_revision": 3, "raw_firmware_revision": 0xF1}, "0xF1"),
        ("1.2.3", {}, "1.2.3"),
        (
            "0xF1",
            {
                "raw_hardware_revision": 3,
                "raw_firmware_revision": 0xF1,
                "settings_fresh": False,
            },
            None,
        ),
    ],
)
def test_public_archive_preserves_revision_scope(
    tmp_path: Path,
    firmware: str,
    live_fields: dict[str, Any],
    expected_runtime_firmware: str | None,
) -> None:
    runtime = {
        "schema_version": 2,
        "model": "VOLIX P1800",
        "hardware_revision": "0.3",
        "firmware_revision": firmware,
        "verified": True,
        "connected": True,
        "settings_fresh": True,
        "identity_conflicted": False,
        "session_generation": 2,
        "capabilities": {},
        "features": {
            "car_charger": {"physical_presence": "unknown", "runtime_ready": False}
        },
        **live_fields,
    }
    session = {
        "schema_version": 1,
        "run_id": "0123456789abcdef",
        "qualification_status": "inconclusive",
        "device": {
            key: {"value": value, "source": "ha_device_registry", "verified": True}
            for key, value in (
                ("model", "VOLIX P1800"),
                ("hardware_version", "0.3"),
                ("firmware_version", firmware),
            )
        },
        "runtime_capabilities": runtime,
        "test_plan": build_tier_plan("bronze", runtime, {}, observed_route=None),
    }
    run = write_run(tmp_path, "revision-scope", {"schema_version": 1}, session).parent
    archive = export_archive(run, confirmed=True)
    assert _verified_archive(archive)["qualification_status"] == "inconclusive"
    with zipfile.ZipFile(archive) as exported:
        public = json.loads(exported.read("public/session.json"))
    data = public["data"]
    assert data["device"]["firmware_version"]["value"] == firmware
    assert data["test_plan"]["device"]["firmware_revision"] == firmware
    assert (
        data["runtime_capabilities"].get("firmware_revision")
        == expected_runtime_firmware
    )
    assert "raw_firmware_revision" not in data["runtime_capabilities"]
    if expected_runtime_firmware is None:
        return

    data["runtime_capabilities"]["firmware_revision"] = "9.9"
    forged = tmp_path / "forged-revision.zip"
    _rewrite_archive_members(
        archive, forged, {"session.json": json.dumps(public).encode()}
    )
    with pytest.raises(
        HAAPIError, match="Public runtime identity does not match the run scope"
    ):
        verify_public_archive(forged)
    matrix_path = _matrix(tmp_path / "tests" / "hil")
    previous_matrix = matrix_path.read_bytes()
    with pytest.raises(
        HAAPIError, match="Public runtime identity does not match the run scope"
    ):
        import_archive(forged, repo_root=tmp_path, apply=True)
    assert matrix_path.read_bytes() == previous_matrix

    if live_fields:
        runtime["raw_firmware_revision"] = 0xF2
        bad_run = write_run(
            tmp_path, "bad-revision", {"schema_version": 1}, session
        ).parent
        with pytest.raises(HAAPIError, match="Malformed HIL version metadata"):
            export_archive(bad_run, confirmed=True)
        assert not (bad_run / "hil-evidence.zip").exists()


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
        {"version": "2026.11.3", "installation_type": "Home Assistant OS"},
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
