"""Environment fingerprint, checkpoint, and identity contracts."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, NoReturn
import zipfile

import pytest

from scripts.hil import api, cli, discovery, environment, storage
from scripts.hil.evidence import export_archive, verify_public_archive
from tests.hil.support.cli_fixtures import RegistryData


def test_compatibility_version_is_explicit() -> None:
    environment.check_ha_version("2026.11.3")
    with pytest.raises(api.HAAPIError, match="Unsupported"):
        environment.check_ha_version("2026.7.4")
    with pytest.raises(api.HAAPIError, match="verify"):
        environment.check_ha_version(None)
    with pytest.raises(api.HAAPIError, match="Unsupported"):
        environment.check_ha_version("untrusted")


def test_public_environment_allowlists_ha_config_and_labels() -> None:
    payload = environment.build_environment(
        {
            "version": "2026.11.3",
            "location_name": "private home",
            "longitude": -0.3763,
            "latitude": 39.4699,
            "time_zone": "private-zone",
            "installation_type": "Home Assistant Container",
        },
        {"version": "0.3.0", "secret": "AA:BB:CC:DD:EE:FF"},
    )
    public = json.dumps(payload)
    assert "private" not in public
    assert "39.4699" not in public
    assert "AA:BB" not in public
    assert (
        payload["home_assistant"]["installation_type"]["value"]
        == "Home Assistant Container"
    )
    assert payload["integration"]["qualification_allowed"] is False
    assert payload["home_assistant"]["host"]["bluez_version"]["value"] is None
    assert "runner_host" in payload


def test_manifest_version_mismatch_does_not_claim_fingerprint_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment, "local_commit", lambda: environment.unknown("test")
    )
    mismatch = environment.integration_build({"version": "1.2.0"})
    assert mismatch["build_match"] == "unverified"
    assert mismatch["qualification_allowed"] is False
    same_version = environment.integration_build({"version": "0.3.0"})
    assert same_version["build_match"] == "unverified"
    assert same_version["qualification_allowed"] is False
    assert environment.integration_build(None)["installed_commit"]["value"] is None


def test_integration_fingerprint_is_deterministic_and_ignores_generated_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(environment, "ROOT", tmp_path)
    package = tmp_path / "custom_components" / "allpowers_ble"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text('{"version":"0.3.0"}')
    (package / "module.py").write_text("VALUE = 1")
    for name in environment.RELEASE_NOTICE_FILES:
        (tmp_path / name).write_text(f"fixture:{name}")
    first = environment.local_integration_fingerprint()
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "module.cpython.pyc").write_bytes(b"generated")
    assert environment.local_integration_fingerprint() == first
    (package / "module.py").write_text("VALUE = 2")
    assert environment.local_integration_fingerprint() != first


def test_fingerprint_match_requires_clean_checkout_and_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fingerprint = "a" * 64
    monkeypatch.setattr(
        environment, "_local_integration_snapshot", lambda: (fingerprint, [])
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(environment, "local_manifest_version", lambda: "0.3.0")
    monkeypatch.setattr(
        environment,
        "local_commit",
        lambda: environment.observed("b" * 40, "runner_git_checkout"),
    )
    verified = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert verified["build_match"] == "verified"
    assert verified["installed_commit"]["value"] == "b" * 40
    assert (
        environment.integration_build({"version": "0.3.0"}, "c" * 64)["build_match"]
        == "mismatch"
    )
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: False)
    dirty = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert dirty["build_match"] == "unverified"
    assert dirty["installed_commit"]["value"] is None
    assert "dirty" in dirty["verification_reason"]
    monkeypatch.setattr(environment, "_checkout_clean", lambda paths: True)
    monkeypatch.setattr(
        environment, "local_commit", lambda: environment.unknown("git unavailable")
    )
    missing_sha = environment.integration_build({"version": "0.3.0"}, fingerprint)
    assert missing_sha["build_match"] == "unverified"
    assert missing_sha["installed_commit"]["value"] is None
    assert (
        missing_sha["verification_reason"]
        == "checkout Git commit unavailable or invalid"
    )


def test_fingerprint_api_fails_closed_for_unsupported_or_invalid_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = api.HAClient("https://example.test", "token")
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [{"schema_version": 1, "fingerprint": "a" * 64}],
    )
    assert client.integration_build_fingerprint() == "a" * 64
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [{"schema_version": 1, "fingerprint": "not-a-digest"}],
    )
    assert client.integration_build_fingerprint() is None
    monkeypatch.setattr(
        client,
        "websocket",
        lambda commands: [
            {"schema_version": 1, "fingerprint": "a" * 64, "path": "/config"}
        ],
    )
    assert client.integration_build_fingerprint() is None

    def unsupported(commands: list[dict[str, Any]]) -> NoReturn:
        raise api.HAAPIError("unsupported")

    monkeypatch.setattr(client, "websocket", unsupported)
    assert client.integration_build_fingerprint() is None


def test_checkout_clean_requires_exact_tracked_integration_subtree(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    package = root / "custom_components" / "allpowers_ble"
    package.mkdir(parents=True)
    module = package / "module.py"
    manifest = package / "manifest.json"
    module.write_text("VALUE = 1\n")
    manifest.write_text('{"version":"0.3.0"}')
    notice_files = [root / name for name in environment.RELEASE_NOTICE_FILES]
    for path in notice_files:
        path.write_text(f"fixture:{path.name}\n")
    (root / ".gitignore").write_text("custom_components/allpowers_ble/*.ignored\n")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Tester",
            "-c",
            "user.email=test@example.test",
            "add",
            ".",
        ],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Tester",
            "-c",
            "user.email=test@example.test",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    monkeypatch.setattr(environment, "ROOT", root)
    files = [module, manifest, *notice_files]
    assert environment._checkout_clean(files) is True

    extra = package / "untracked.py"
    extra.write_text("EXTRA = True\n")
    assert environment._checkout_clean([*files, extra]) is False
    extra.unlink()

    ignored = package / "generated.ignored"
    ignored.write_text("LOADABLE = True\n")
    assert environment._checkout_clean([*files, ignored]) is False
    ignored.unlink()

    module.write_text("VALUE = 2\n")
    assert environment._checkout_clean(files) is False
    module.write_text("VALUE = 1\n")
    notice_files[0].write_text("changed notice\n")
    assert environment._checkout_clean(files) is False
    notice_files[0].write_text(f"fixture:{notice_files[0].name}\n")
    manifest.unlink()
    assert environment._checkout_clean([module]) is False


def test_output_symlink_rejected(tmp_path: Path) -> None:
    destination = tmp_path / "real"
    destination.mkdir()
    link = tmp_path / "link"
    link.symlink_to(destination, target_is_directory=True)
    with pytest.raises(api.HAAPIError, match="symlink"):
        storage.write_run(link, "2026_test", {}, {})


def test_hex_firmware_in_registry_and_telemetry_is_preserved(
    allpowers_registry: RegistryData,
) -> None:
    entities, devices, entries = allpowers_registry
    devices[0]["sw_version"] = "0xF1"
    devices[0]["hw_version"] = "0x03"
    selected = discovery.find_devices(entities, devices, entries)[0]
    assert selected.firmware == "0xF1"
    assert selected.hardware == "0x03"
    assert environment.safe_state_value("firmware_version", "0xF1") == "0xF1"
    assert environment.safe_state_value("hardware_version", "0x03") == "0x03"


def test_ws_unauthorized_manifest_keeps_device_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ha = api.HAClient("https://example.test", "SECRET")

    def mock_websocket(commands: list[dict[str, Any]]) -> list[Any]:
        if commands[0]["type"] == "config/entity_registry/list":
            return [[], []]
        raise api.HAAPIError("Home Assistant WebSocket command rejected (unauthorized)")

    monkeypatch.setattr(ha, "websocket", mock_websocket)
    assert ha.discovery() == ([], [], None, None)


def test_json_storage_excludes_internal_ids_when_public_types_are_used(
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    device = discovery.find_devices(*allpowers_registry)[0]
    env = environment.build_environment({"version": "2026.11.3"}, {"version": "0.3.0"})
    session = environment.build_session(
        run_id="0123456789abcdef",
        requested_route="auto",
        device=device,
        environment=env,
        sample={},
    )
    folder = storage.write_run(tmp_path, "safe", env, session)
    saved = (folder / "session.json").read_text()
    assert "secret-device-id" not in saved
    assert "AA:BB" not in saved
    assert session["route"]["qualification_allowed"] is False


def test_r1500_registry_identity_survives_session_and_verified_public_archive(
    tmp_path: Path, allpowers_registry: RegistryData
) -> None:
    entities, devices, entries = allpowers_registry
    devices[0]["model"] = "AP R1500 LITE"
    devices[0]["hw_version"] = "0.1"
    devices[0]["sw_version"] = "0.6"
    device = discovery.find_devices(entities, devices, entries)[0]
    assert device.model == "AP R1500 LITE"

    env = environment.build_environment({"version": "2026.11.3"}, {"version": "0.3.0"})
    session = environment.build_session(
        run_id="0123456789abcdef",
        requested_route="auto",
        device=device,
        environment=env,
        sample={},
    )
    assert session["device"]["model"] == {
        "value": "AP R1500 LITE",
        "source": "ha_device_registry",
        "verified": True,
    }

    run_dir = storage.write_run(tmp_path, "r1500-model", env, session).parent
    archive = export_archive(run_dir, confirmed=True)
    verified = verify_public_archive(archive)
    assert isinstance(verified, dict)
    assert verified["qualification_status"] == "inconclusive"
    with zipfile.ZipFile(archive) as public_zip:
        archived_session = json.loads(public_zip.read("public/session.json"))
    assert archived_session["data"]["device"]["model"] == {
        "value": "AP R1500 LITE",
        "source": "ha_device_registry",
        "verified": True,
    }


def test_checkpoint_round_trip_is_versioned_private_and_run_bound(
    tmp_path: Path,
) -> None:
    run_id = "0123456789abcdef"
    folder = storage.write_run(
        tmp_path, "resume-safe", {"ok": True}, {"run_id": run_id}
    )
    fingerprint = "a" * 64
    steps = [{"step_id": "baseline", "outcome": "pass"}]
    storage.write_scenario_progress(
        folder, run_id, "recovery_reconnect", fingerprint, steps
    )

    loaded_dir, checkpoint = storage.load_scenario_checkpoint(folder)

    assert loaded_dir == folder
    assert checkpoint["schema_version"] == 2
    assert checkpoint["scenario_id"] == "recovery_reconnect"
    assert checkpoint["device_fingerprint"] == fingerprint
    assert checkpoint["steps"] == steps
    assert (folder / "checkpoint.json").stat().st_mode & 0o077 == 0


def test_checkpoint_loader_rejects_symlinked_checkpoint(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    folder = storage.write_run(tmp_path, "resume-link", {}, {"run_id": run_id})
    storage.write_scenario_progress(folder, run_id, "recovery_reconnect", "b" * 64, [])
    saved = folder / "checkpoint.saved"
    (folder / "checkpoint.json").rename(saved)
    (folder / "checkpoint.json").symlink_to(saved.name)

    with pytest.raises(api.HAAPIError, match="private regular files"):
        storage.load_scenario_checkpoint(folder)


def test_checkpoint_loader_rejects_legacy_schema(tmp_path: Path) -> None:
    run_id = "0123456789abcdef"
    folder = storage.write_run(tmp_path, "resume-old", {}, {"run_id": run_id})
    storage.write_scenario_progress(folder, run_id, "recovery_reconnect", "c" * 64, [])
    payload = json.loads((folder / "checkpoint.json").read_text())
    payload["schema_version"] = 1
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    (folder / "checkpoint.json").write_text(encoded)
    (folder / "scenarios.json").write_text(encoded)

    with pytest.raises(api.HAAPIError, match="schema or run identity"):
        storage.load_scenario_checkpoint(folder)


def test_output_suite_checkpoint_cannot_be_resumed() -> None:
    args = cli.make_parser().parse_args(
        ["run", "--suite", "outputs", "--resume", "/tmp/not-read"]
    )

    with pytest.raises(api.HAAPIError, match="scenario cannot be resumed"):
        cli.execute(args)


def test_device_fingerprint_is_run_and_server_scoped() -> None:
    device = discovery.Device(
        device_id="private-device",
        model="R600",
        hardware="0.3",
        firmware="0.2",
        state_entities={},
        config_entry_id="entry-safe",
    )
    same = cli._device_fingerprint("0123456789abcdef", device, "https://ha.example")
    assert same == cli._device_fingerprint(
        "0123456789abcdef", device, "https://ha.example"
    )
    assert same != cli._device_fingerprint(
        "fedcba9876543210", device, "https://ha.example"
    )
    assert same != cli._device_fingerprint(
        "0123456789abcdef", device, "https://other.example"
    )
    assert same != cli._device_fingerprint(
        "0123456789abcdef", device, "https://ha.example", "active_proxy"
    )
