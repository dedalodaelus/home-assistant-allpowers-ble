"""Public archive builders shared by HIL import contract tests."""

from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any
import zipfile
from scripts.hil.evidence import export_archive
from tests.hil.support.archives import _fact


def _public_archive(
    path: Path,
    *,
    source_run_id: str | None = "0123456789abcdef",
    installed_version: str = "1.2.3",
    firmware_version: str = "1.1",
    verified_build: bool = False,
    guided_tier: bool = False,
    guided_authorization_context: str | None = None,
) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    run = path / "run"
    run.mkdir(parents=True)
    integration_facts = {
        "installed_manifest_version": _fact(installed_version, "ha_ws_manifest_get"),
        "build_match": _fact(
            "verified" if verified_build else "mismatch",
            "runner_build_verification",
        ),
        "runner_checkout_commit": (
            _fact("a" * 40, "runner_git_checkout")
            if verified_build
            else _fact(None, "unknown", False)
        ),
    }
    if verified_build:
        integration_facts.update(
            installed_commit=_fact("a" * 40, "runner_git_checkout"),
            installed_fingerprint=_fact("b" * 64, "ha_ws_hil_build"),
            checkout_fingerprint=_fact("b" * 64, "runner_integration_files"),
        )
    environment = {
        "schema_version": 1,
        "home_assistant": {},
        "runner_host": {},
        "integration": integration_facts,
    }
    session = {
        "schema_version": 1,
        "qualification_status": "inconclusive",
        "mode": "read_only_preflight",
        "scenario_id": "read_only",
        "started_at": "2026-11-09T12:00:00+00:00",
        "device": {
            "model": _fact("R600", "ha_device_registry"),
            "hardware_version": _fact("0.3", "ha_device_registry"),
            "firmware_version": _fact(firmware_version, "ha_device_registry"),
        },
    }
    if source_run_id is not None:
        session["run_id"] = source_run_id
    (run / "environment.json").write_text(json.dumps(environment), encoding="utf-8")
    (run / "session.json").write_text(json.dumps(session), encoding="utf-8")
    if guided_tier:
        artifact = run / "tier-dc_output_cycle.json"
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
        (run / "tier-execution.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "run_id": source_run_id,
                    "requested_tier": "silver",
                    "attained_tier": None,
                    "review_state": "pending",
                    "steps": [
                        {
                            "step_id": "dc_output_cycle",
                            "outcome": "pass",
                            "human_review": "pending",
                            **(
                                {
                                    "authorization_context": guided_authorization_context,
                                    "authorization_context_source": {
                                        "production": "runtime_production_authorized",
                                        "experimental_hil": "experimental_hil_grant",
                                    }.get(guided_authorization_context, "invalid"),
                                }
                                if guided_authorization_context is not None
                                else {}
                            ),
                            "machine_evidence": [
                                {
                                    "path": artifact.name,
                                    "sha256": hashlib.sha256(
                                        artifact.read_bytes()
                                    ).hexdigest(),
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    return export_archive(run, confirmed=True)


def _repack_archive(
    source: Path, destination: Path, timestamp: tuple[int, int, int, int, int, int]
) -> Path:
    with (
        zipfile.ZipFile(source) as old_archive,
        zipfile.ZipFile(
            destination, "w", compression=zipfile.ZIP_DEFLATED
        ) as new_archive,
    ):
        for name in old_archive.namelist():
            original = old_archive.getinfo(name)
            info = zipfile.ZipInfo(name, date_time=timestamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = original.external_attr
            new_archive.writestr(info, old_archive.read(name))
    return destination


def _rewrite_capture_archive(
    source: Path,
    destination: Path,
    *,
    capture_updates: dict[str, dict[str, Any]],
    member_updates: dict[str, bytes] | None = None,
) -> Path:
    with zipfile.ZipFile(source) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members.update(
        {f"public/{name}": value for name, value in (member_updates or {}).items()}
    )
    manifest = json.loads(members["public/manifest.json"])
    captures = manifest["captures"]
    for capture in captures["by_capture"]:
        capture.update(capture_updates.get(capture["capture_id"], {}))
    captures["dropped_events"] = sum(
        capture["dropped_events"] for capture in captures["by_capture"]
    )
    captures["dropped_frames"] = sum(
        capture["dropped_frames"] for capture in captures["by_capture"]
    )
    manifest["files"] = [
        {
            "name": name.removeprefix("public/"),
            "size": len(contents),
            "sha256": hashlib.sha256(contents).hexdigest(),
        }
        for name, contents in sorted(members.items())
        if name != "public/manifest.json"
    ]
    members["public/manifest.json"] = (
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    ).encode()
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, contents in members.items():
            archive.writestr(name, contents)
    return destination
