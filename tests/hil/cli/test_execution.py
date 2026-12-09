"""Read-only and guided CLI execution contracts."""

from __future__ import annotations
import json
import re
import builtins
import zipfile
from pathlib import Path

import pytest
from scripts.hil import cli
from tests.hil.support.cli_fixtures import FakeHA, RegistryData, make_args


def test_guided_read_only_run_saves_allowlisted_runtime_capabilities(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    """Explicit suite reads current metadata but never persists HA identifiers."""
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output_root = tmp_path / "scenario"

    assert (
        cli.main(
            [
                "run",
                "--suite",
                "read-only",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ]
        )
        == 0
    )

    (run_dir,) = tuple(output_root.iterdir())
    report = json.loads((run_dir / "private" / "session.json").read_text())
    assert report["runtime_capabilities"]["profile"] == "r600-hw-0.3"
    assert report["controls"]["car_charger"]["eligible"] is False
    assert "secret-entry-1" not in json.dumps(report)
    assert "AA:BB:CC:DD:EE:FF" not in json.dumps(report)
    assert ("ws", "hil_capabilities", "secret-entry-1") in fake.calls

    from scripts.hil.evidence import export_archive, verify_public_archive

    assert cli.main(["report", str(run_dir)]) == 0
    archive = export_archive(run_dir, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        public = {name: exported.read(name) for name in exported.namelist()}
        session = json.loads(public["public/session.json"])
        report_text = public["public/report.md"].decode()
    combined = b"".join(public.values())
    assert session["data"]["mode"] == "read_only_preflight"
    assert session["data"]["route"]["requested"] == "auto"
    assert session["data"]["preflight"]["checks"] == {
        "connected": "ready",
        "entry_loaded": "ready",
        "telemetry_fresh": "ready",
    }
    assert session["data"]["telemetry"]["battery"] == {
        "value": 76,
        "verified": True,
    }
    assert (
        session["data"]["runtime_capabilities"]["capabilities"]["read_telemetry"]
        is True
    )
    assert "battery `76`" in report_text
    assert "connected `ready`" in report_text
    assert "Requested route: `auto`" in report_text
    assert b"secret-device-id-012345" not in combined
    assert b"secret-entry-1" not in combined
    assert b"10.0.0.100" not in combined
    assert b"PRIVATE_TOKEN" not in combined
    verified = verify_public_archive(archive)
    assert isinstance(verified, dict)
    assert verified["qualification_status"] == "inconclusive"


def test_tier_plan_is_persisted_and_privacy_safe_on_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli, "read_only_sample", lambda *_args: {"sample": "fresh"})
    monkeypatch.setattr(
        cli, "_has_verified_telemetry", lambda sample: sample == {"sample": "fresh"}
    )
    monkeypatch.setattr(builtins, "input", lambda _prompt: "1")
    monkeypatch.setenv("HA_HIL_TOKEN", "PRIVATE_TOKEN")
    output_root = tmp_path / "guided-tier"

    assert (
        cli.main(
            [
                "run",
                "--tier",
                "bronze",
                "--route",
                "active_proxy",
                "--ha-url",
                "https://example.test",
                "--output-root",
                str(output_root),
            ]
        )
        == 2
    )

    (run_dir,) = tuple(output_root.iterdir())
    private_session = json.loads((run_dir / "private" / "session.json").read_text())
    assert private_session["test_plan"]["requested_tier"] == "bronze"
    assert private_session["test_plan"]["attained_tier"] is None
    tier_execution = json.loads(
        (run_dir / "private" / "tier-execution.json").read_text()
    )
    assert tier_execution["device"] == {
        "model": "R600",
        "hardware_version": "0.3",
        "firmware_version": "0.2",
    }
    assert tier_execution["requested_route"] == "active_proxy"
    assert tier_execution["verified_routes"] == []
    assert (
        tier_execution["build_provenance"]
        == private_session["test_plan"]["device"]["build_provenance"]
    )

    from scripts.hil.evidence import export_archive, verify_public_archive

    archive = export_archive(run_dir, confirmed=True)
    with zipfile.ZipFile(archive) as exported:
        public = {name: exported.read(name) for name in exported.namelist()}
    session = json.loads(public["public/session.json"])
    bronze_evidence = json.loads(public["public/tier-bronze-read-only.json"])
    combined = b"".join(public.values())
    tier_plan = session["data"]["test_plan"]
    assert tier_plan["requested_tier"] == "bronze"
    assert tier_plan["attained_tier"] is None
    assert tier_plan["device"]["verified_route"] is None
    assert bronze_evidence["protocol_probe"] == "inconclusive"
    assert bronze_evidence["qualification_status"] == "inconclusive"
    assert session["data"]["route"]["requested"] == "active_proxy"
    assert b"secret-device-id-012345" not in combined
    assert b"secret-entry-1" not in combined
    assert b"PRIVATE_TOKEN" not in combined
    verified = verify_public_archive(archive)
    assert isinstance(verified, dict)
    assert verified["qualification_status"] == "inconclusive"


def test_run_writes_private_allowlisted_json_without_identifiers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(allpowers_registry)
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "MY_PRIVATE_TOKEN")
    args = make_args(
        "run",
        "--ha-url",
        "https://my-secret-host.local:8123",
        "--device",
        "1",
        "--route",
        "active_proxy",
        "--non-interactive",
        "--output-root",
        str(tmp_path / "results"),
    )
    assert cli.execute(args) == 0
    dirs = list((tmp_path / "results").iterdir())
    assert len(dirs) == 1
    assert {p.name for p in dirs[0].iterdir()} == {"private", "public"}
    private = dirs[0] / "private"
    public_files = {p.name for p in private.iterdir()}
    assert public_files == {"session.json", "environment.json"}
    data = json.loads((private / "session.json").read_text())
    content = " ".join(p.read_text() for p in private.iterdir())
    for secret in (
        "MY_PRIVATE_TOKEN",
        "my-secret-host",
        "AA:BB:CC:DD:EE:FF",
        "secret-entry-1",
        "secret-device-id",
        "sensor.my_name",
        "39.4699",
        "10.0.0.100",
        "My very private",
    ):
        assert secret not in content
    assert data["route"]["requested"] == "active_proxy"
    assert data["route"]["observed"]["value"] is None
    assert data["qualification_status"] == "inconclusive"
    assert data["integration_build"]["qualification_allowed"] is False
    assert data["device"]["integration_entry_state"]["value"] == "loaded"
    assert "secret-entry-1" not in content
    assert re.fullmatch(r"[a-f0-9]{16}", data["run_id"])
    assert "MY_PRIVATE_TOKEN" not in capsys.readouterr().out
    assert (dirs[0].stat().st_mode & 0o077) == 0
    for file in dirs[0].iterdir():
        assert (file.stat().st_mode & 0o077) == 0


def test_run_no_device_and_noninteractive_missing_token_fail_safely(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allpowers_registry: RegistryData,
) -> None:
    fake = FakeHA(([], [], []))
    monkeypatch.setattr(cli, "HAClient", lambda *args, **kwargs: fake)
    monkeypatch.setenv("HA_HIL_TOKEN", "SECRET_VALUE")
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )
    assert (
        cli.main(["run", "--ha-url", "https://example.test", "--non-interactive"]) == 2
    )
    assert "SECRET_VALUE" not in capsys.readouterr().err
    monkeypatch.delenv("HA_HIL_TOKEN", raising=False)
    assert (
        cli.main(["doctor", "--ha-url", "https://example.test", "--non-interactive"])
        == 2
    )
