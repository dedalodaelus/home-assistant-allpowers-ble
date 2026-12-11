"""Build local PR text from a verified imported HIL run."""

from __future__ import annotations

from pathlib import Path

from scripts.repository.automation.pr_body import render_pr_body

from .. import importer
from . import common as _common
from .preflight import _shell_join, _shell_quote


def _public_bronze_summary(archive_path: _common.Path) -> tuple[str, str, bool, bool]:
    try:
        _, public_members, _ = importer._load_archive(archive_path)
        bronze_evidence = _common.json.loads(
            public_members["tier-bronze-read-only.json"]
        )
        sampled = [
            _common.datetime.fromisoformat(
                item["sampled_at_utc"].replace("Z", "+00:00")
            )
            for item in bronze_evidence["samples"]
            if isinstance(item, dict) and isinstance(item.get("sampled_at_utc"), str)
        ]
        sample_interval = (
            f"{(max(sampled) - min(sampled)).total_seconds():g} seconds"
            if len(sampled) >= 2
            else "not explicitly recorded"
        )
        physical_observation = bronze_evidence.get("physical_observation", "unknown")
        capture_id = bronze_evidence.get("protocol_capture_id")
        request_seq = bronze_evidence.get("protocol_status_request_seq")
        write_ok_seq = bronze_evidence.get("protocol_status_write_ok_seq")
        decoded_seq = bronze_evidence.get("protocol_decoded_response_seq")
        session_generation = bronze_evidence.get("protocol_session_generation")
        public_events = [
            _common.json.loads(line)
            for line in public_members["events.jsonl"].decode("utf-8").splitlines()
            if line
        ]
        public_frames = [
            _common.json.loads(line)
            for line in public_members["frames.jsonl"].decode("utf-8").splitlines()
            if line
        ]
        status_request = any(
            frame.get("capture_id") == capture_id
            and frame.get("direction") == "tx"
            and frame.get("command_type") == "status_request"
            and frame.get("frame_validation") == "validated_tx"
            and frame.get("seq") == request_seq
            and frame.get("session_generation") == session_generation
            for frame in public_frames
        )
        write_ack = any(
            event.get("capture_id") == capture_id
            and event.get("event") == "write_ok"
            and event.get("seq") == write_ok_seq
            and event.get("session_generation") == session_generation
            for event in public_events
        )
        decoded_status = any(
            event.get("capture_id") == capture_id
            and event.get("event") == "status_data_decoded"
            and event.get("seq") == decoded_seq
            and event.get("session_generation") == session_generation
            for event in public_events
        )
        protocol_behavior_verified = (
            bronze_evidence.get("protocol_probe") == "verified"
            and isinstance(capture_id, str)
            and bool(capture_id)
            and type(session_generation) is int
            and status_request
            and write_ack
            and decoded_status
        )
        from ..evidence import _bronze_samples_fresh

        freshness = bronze_evidence.get("status_freshness")
        freshness_event = next(
            (
                event
                for event in public_events
                if isinstance(freshness, dict)
                and event.get("capture_id") == freshness.get("capture_id")
                and event.get("seq") == freshness.get("decoded_response_seq")
            ),
            None,
        )

        fresh_samples_verified = _bronze_samples_fresh(
            bronze_evidence["samples"],
            status_evidence=freshness,
            status_event=freshness_event,
            allow_missing_source=True,
        )
    except (
        _common.HAAPIError,
        KeyError,
        TypeError,
        ValueError,
        UnicodeError,
        _common.json.JSONDecodeError,
    ):
        sample_interval = "not available in the verified public archive"
        physical_observation = "unknown"
        protocol_behavior_verified = False
        fresh_samples_verified = False
    return (
        sample_interval,
        physical_observation,
        protocol_behavior_verified,
        fresh_samples_verified,
    )


def _write_hil_pr_handoff(
    assurance_label: str,
    attained_tier: str,
    bronze_assurance_label: str,
    evidence_paths: list[str],
    expected_assurance: str,
    firmware: str,
    hardware: str,
    matrix_path: Path,
    model: str,
    output_dir: Path,
    repo_root: Path,
    requested_tier: str,
    reviewed_absences: list[str],
    reviewed_controls: list[str],
    reviewed_exclusions: list[str],
    reviewed_scenarios: list[str],
    route: str,
    run_id: str,
    sample_interval: str,
    stage_paths: list[str],
    title: str,
    topic_branch: str,
) -> bool:
    validation_text = (
        f"The imported public archive passed integrity and schema checks. The exact "
        f"run's Bronze identity, protocol, and freshness claims were "
        f"{bronze_assurance_label}; its requested {attained_tier} review evidence "
        f"has {assurance_label} status. Both are applied. The resulting "
        "matrix passed schema-v3 validation and the tier evaluator both in scope "
        "and with this run isolated, so earlier evidence cannot complete this run."
    )
    safety_text = (
        "This PR adds privacy-filtered qualification evidence only. It changes no "
        "protocol implementation, writable flags, BLE timing, or connection behavior. "
        + (
            f"The acquisition performed {assurance_label} control transitions "
            f"({', '.join(reviewed_controls) or 'none'}) and scenarios "
            f"({', '.join(reviewed_scenarios) or 'none'}); reviewed evidence includes "
            f"restoration records and physical absences ({', '.join(reviewed_absences) or 'none'}). "
            f"Safely disabled optional controls excluded/unverified: "
            f"{', '.join(reviewed_exclusions) or 'none'}."
            if requested_tier in {"silver", "gold"}
            else "The evidence contains a read-only status request; no output controls were changed."
        )
        + " Unknown protocol bits and current-session freshness safeguards in the integration are unaffected."
    )
    hardware_text = (
        f"For the exact {model}, hardware {hardware}, firmware {firmware}, and "
        f"observed {route} route, the reviewed public artifacts at "
        f"{', '.join(evidence_paths)} record a validated status-request TX, a write "
        "acknowledgement, and decoded StatusData in the same complete capture and "
        "session generation. The trace validates capture/session identity and the "
        "recorded event sequence; it does not establish that the decoded notification "
        "was causally caused by that request. Two fresh telemetry samples and a "
        "plausible operator observation are present, and the identity, protocol, and "
        f"freshness claims were {bronze_assurance_label} and applied. Telemetry sample "
        f"interval: {sample_interval}. "
        + (
            f"{assurance_label.title()} controls: {', '.join(reviewed_controls) or 'none'}. "
            f"{assurance_label.title()} scenarios: {', '.join(reviewed_scenarios) or 'none'}. "
            f"{assurance_label.title()} physical absences: {', '.join(reviewed_absences) or 'none'}. "
            f"The generated staging command includes only this run's "
            f"{len(stage_paths) - 1} verified public and review artifacts plus the "
            "matrix; previously committed runs remain in branch history and are "
            "not re-staged."
            if requested_tier in {"silver", "gold"}
            else "This evidence does not qualify output writes or other routes, firmware, or hardware revisions."
        )
    )
    checked = {
        "For normal changes, the base branch is `devel` (`main` is release-only). If this PR comes from a fork, confirm the base repository and branch before submitting; GitHub may default to `main`.": True,
        "The PR title uses Conventional Commits syntax, for example `docs: clarify contributor workflow` or `test: cover status freshness timeout boundary`.": True,
        "The related issue, if applicable, is linked, and existing issues and PRs were checked to avoid duplicate work.": False,
        "No protocol write behavior changes.": True,
        "Unknown bits remain preserved.": True,
        "Writes still require fresh state from the current GATT session.": True,
        "Hardware model/revision evidence is attached or linked when required.": True,
        "Documentation and changelog impact addressed.": True,
        "Logs, diagnostics, addresses, serial numbers, and packet captures are sanitized.": True,
        "For non-hotfix work, base branch is `devel`.": True,
        "This change does not require bypassing branch protections on `devel` or `main`.": True,
    }
    body_data = {
        "title": title,
        "issue": (
            "#350 (solo-operator onboarding and reports); #349 (assurance contract); "
            "#227 (qualification plan); #328 (Bronze reviewer); #329 "
            "(higher-tier reviewer); #330 (onboard orchestration)"
        ),
        "summary": (
            f"Add {assurance_label} {attained_tier} qualification evidence for run "
            f"{run_id} on {model}, "
            f"hardware {hardware}, firmware {firmware}, on the observed {route} "
            f"route with `{expected_assurance}` assurance. The linked public evidence paths substantiate the hardware and "
            "revision checklist item for this exact scope. The related qualification "
            "and reviewer issues are linked; check for duplicate issues and PRs before "
            "submitting this generated hardware-evidence PR. "
            "No new production write authorization is requested or granted; "
            f"tested controls: {', '.join(reviewed_controls) or 'none'}; "
            f"safely disabled optional controls excluded/unverified: "
            f"{', '.join(reviewed_exclusions) or 'none'}; "
            f"physical absences: {', '.join(reviewed_absences) or 'none'}. "
            "The exact staging allowlist includes the verified evidence for this "
            "acquisition, so its reviewed matrix remains valid in a clean checkout. "
            "Release tooling owns "
            "CHANGELOG.md; no changelog entry is included. No user-facing strings "
            "changed, so translations are not applicable. The main-source-branch "
            "checklist item applies only to main-target PRs."
        ),
        "safety_impact": safety_text,
        "validation": validation_text,
        "hardware_results": hardware_text,
        "checked": checked,
    }
    body_path = output_dir / "pr.md"
    try:
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_path.write_text(
            render_pr_body(
                (repo_root / ".github/PULL_REQUEST_TEMPLATE.md").read_text(
                    encoding="utf-8"
                ),
                body_data,
            ),
            encoding="utf-8",
        )
    except (OSError, UnicodeError, ValueError) as ex:
        _common.present("Unable to generate the complete PR body:", ex)
        return False
    _common.present(
        f"REVIEWED TIER: {attained_tier}; ASSURANCE: {expected_assurance} "
        f"({model} / {hardware} / {firmware} / {route})"
    )
    _common.present(
        "READY FOR QUALIFICATION PR. Inspect the staged diff and body first."
    )
    _common.present("Local PR body:", body_path)
    gh_executable = _common.shutil.which("gh")
    if gh_executable is None:
        _common.present(
            "GitHub CLI is not installed; install gh before opening the PR."
        )
    else:
        try:
            auth_status = _common.subprocess.run(
                [gh_executable, "auth", "status"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except OSError, _common.subprocess.SubprocessError:
            auth_status = None
        if auth_status is None or auth_status.returncode != 0:
            _common.present(
                "GitHub CLI authentication is unavailable; run `gh auth login` "
                "before opening the PR."
            )
    _common.present("Exact allowlisted Git/gh commands:")
    _common.present("  git status --short")
    _common.present(
        "  "
        + _shell_join(
            [
                "python",
                "scripts/validate_hil_qualification.py",
                "--matrix",
                matrix_path,
            ]
        )
    )
    _common.present(
        "  "
        + _shell_join(["python", "-m", "scripts.hil", "tiers", "--matrix", matrix_path])
    )
    _common.present("  pre-commit run --all-files")
    _common.present("  git add " + _shell_join(stage_paths))
    _common.present("  git diff --cached --check")
    _common.present("  git diff --cached")
    _common.present("  git diff --cached --stat")
    _common.present("  git commit -S -m " + _shell_quote(title))
    _common.present("  git verify-commit HEAD")
    _common.present("  git push -u origin " + _shell_quote(topic_branch))
    _common.present(
        "  gh pr create --repo dedalodaelus/home-assistant-allpowers-ble "
        "--base devel --head "
        + _shell_quote(topic_branch)
        + " --title "
        + _shell_quote(title)
        + " --body-file "
        + _shell_quote(body_path)
    )
    _common.present(
        "Do not stage private HIL results, ZIP archives, tokens, or raw traces."
    )
    _common.present(
        "After pushing, confirm GitHub shows the commit signature as Verified."
    )
    return True
