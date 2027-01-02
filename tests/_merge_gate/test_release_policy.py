"""Behavioral tests for the Python policy module used by Merge gate."""

from __future__ import annotations

import json
from typing import Any

import pytest
from scripts.repository.automation import merge_gate, promotion_metadata
from scripts.repository.automation.merge_gate import (
    REQUIRED_CHECKS,
    GateError,
    run_gate,
)
from tests._merge_gate.support import (
    BASE_SHA,
    HEAD_SHA,
    OWNER,
    PR_NUMBER,
    REPO,
    TESTED_SHA,
    FakeApi,
    _heading,
)
from tests.repository.version_cases import INVALID_SEMVER, PRECEDENCE_ORDER


def _event(api: FakeApi, *, action: str = "opened") -> dict[str, Any]:
    return {
        "action": action,
        "pull_request": api.pull_request(PR_NUMBER),
        "changes": {"title": {"from": "old", "to": "new"}}
        if action == "edited"
        else {},
    }


def _run(api: FakeApi, *, action: str = "opened") -> list[str]:
    messages: list[str] = []
    run_gate(_event(api, action=action), api, OWNER, REPO, log=messages.append)
    return messages


def _set_upgrade_revisions(api: FakeApi, *, base: str, head: str, tested: str) -> None:
    for ref, version in (
        (api.base_sha, base),
        (api.head_sha, head),
        (TESTED_SHA, tested),
    ):
        api.contents[(ref, "requirements_test.txt")] = (
            f"homeassistant=={version}\npytest-homeassistant[bluetooth]=={version}\n"
        )


def _add_ci_attempt(
    api: FakeApi,
    *,
    attempt: int,
    status: str,
    conclusion: str | None,
    add_check_run: bool = True,
) -> dict[str, Any]:
    run_id = 1010
    check_id = 510 + attempt
    workflow_run = api.workflow_runs[run_id]
    workflow_run["run_attempt"] = attempt
    workflow_run["status"] = "completed" if status == "completed" else "in_progress"
    candidate = {
        **next(run for run in api.runs if run["name"] == REQUIRED_CHECKS[0]),
        "id": check_id,
        "status": status,
        "conclusion": conclusion,
        "details_url": f"https://github.com/{OWNER}/{REPO}/actions/runs/{run_id}/job/{attempt}",
    }
    if add_check_run:
        api.runs.append(candidate)
    api.workflow_jobs[(run_id, attempt)] = [
        {
            "id": 20000 + attempt,
            "run_id": run_id,
            "run_attempt": attempt,
            "name": REQUIRED_CHECKS[0],
            "status": status,
            "conclusion": conclusion,
            "check_run_url": (
                f"https://api.github.com/repos/{OWNER}/{REPO}/check-runs/{check_id}"
            ),
        }
    ]
    return candidate


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def now(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds

    def sleep_to_missing_grace(self, _seconds: float) -> None:
        self.value = 601.0

    def sleep_to_timeout(self, _seconds: float) -> None:
        self.value = 1801.0


def test_same_repository_sync_accepts_new_release_metadata_and_checks() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])

    messages = _run(api)

    assert messages[-1] == "All required checks completed successfully."


@pytest.mark.parametrize(
    ("baseline", "candidate", "error"),
    [
        ("2026.12.9", "2026.12.10", None),
        ("2026.12.10", "2026.12.10", None),
        ("2026.12.10", "2026.12.9", "regressed"),
        ("2026.12.9", "2026.12.10", "must match exactly"),
    ],
)
def test_coordinated_upgrade_gate_compares_current_baseline_numerically(
    baseline: str, candidate: str, error: str | None
) -> None:
    api = FakeApi(
        head_ref="automation/ha-stack-upgrade",
        files=[{"filename": "requirements_test.txt"}],
    )
    fixture = baseline if error == "must match exactly" else candidate
    _set_upgrade_revisions(api, base=baseline, head=candidate, tested=fixture)
    api.contents[(HEAD_SHA, "requirements_test.txt")] = (
        f"homeassistant=={candidate}\npytest-homeassistant[bluetooth]=={fixture}\n"
    )

    if error:
        with pytest.raises(GateError, match=error):
            _run(api)
    else:
        assert _run(api)[-1] == "All required checks completed successfully."


def test_coordinated_upgrade_gate_checks_versioned_ref_against_head_pins() -> None:
    api = FakeApi(
        head_ref="automation/ha-stack-upgrades/2026.12.10",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(api, base="2026.12.9", head="2026.12.9", tested="2026.12.9")
    api.contents[(HEAD_SHA, "requirements_test.txt")] = (
        "homeassistant==2026.12.9\npytest-homeassistant[bluetooth]==2026.12.9\n"
    )

    with pytest.raises(GateError, match="versioned coordinated upgrade ref"):
        _run(api)


def test_coordinated_upgrade_gate_rejects_malformed_versioned_ref() -> None:
    api = FakeApi(
        head_ref="automation/ha-stack-upgrades/2026.12.10-extra",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(
        api, base="2026.12.9", head="2026.12.10", tested="2026.12.10"
    )
    api.contents[(HEAD_SHA, "requirements_test.txt")] = (
        "homeassistant==2026.12.10\npytest-homeassistant[bluetooth]==2026.12.10\n"
    )

    with pytest.raises(
        GateError, match="versioned coordinated upgrade ref is malformed"
    ):
        _run(api)


def test_ordinary_pr_keeps_same_ha_baseline_and_rejects_downgrade() -> None:
    api = FakeApi(
        head_ref="feature/repository-maintenance",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(api, base="2026.12.10", head="2026.12.9", tested="2026.12.9")

    with pytest.raises(GateError, match="regressed from 2026.12.10 to 2026.12.9"):
        _run(api)

    same = FakeApi(
        head_ref="feature/repository-maintenance",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(
        same, base="2026.12.10", head="2026.12.9", tested="2026.12.10"
    )
    same.contents[(HEAD_SHA, "requirements_test.txt")] = (
        "homeassistant==2026.12.9\npytest-homeassistant[bluetooth]==2026.12.9\n"
    )
    assert _run(same)[-1] == "All required checks completed successfully."


def test_hotfix_uses_its_exact_main_baseline_when_devel_is_newer() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="hotfix/restore-test-tool",
        base_version="2026.12.9",
        head_version="2026.12.10",
        files=[{"filename": "requirements_test.txt"}],
    )
    api.contents[(BASE_SHA, "requirements_test.txt")] = (
        "homeassistant==2026.12.9\npytest-homeassistant[bluetooth]==2026.12.9\n"
    )
    api.contents[(HEAD_SHA, "requirements_test.txt")] = (
        "homeassistant==2026.12.9\npytest-homeassistant[bluetooth]==2026.12.9\n"
        "mypy==1.0.0\n"
    )
    api.contents[(TESTED_SHA, "requirements_test.txt")] = api.contents[
        (BASE_SHA, "requirements_test.txt")
    ]
    api.contents[("devel", "requirements_test.txt")] = (
        "homeassistant==2026.12.10\npytest-homeassistant[bluetooth]==2026.12.10\n"
    )

    assert _run(api)[-1] == "All required checks completed successfully."


def test_matching_versioned_upgrade_ref_passes_against_exact_base() -> None:
    api = FakeApi(
        head_ref="automation/ha-stack-upgrades/2026.12.10",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(
        api, base="2026.12.9", head="2026.12.10", tested="2026.12.10"
    )

    assert _run(api)[-1] == "All required checks completed successfully."


def test_coordinated_fork_head_is_read_from_its_own_repository() -> None:
    api = FakeApi(
        head_ref="automation/ha-stack-upgrades/2026.12.10",
        head_repo="contributor/fork",
        files=[{"filename": "requirements_test.txt"}],
    )
    _set_upgrade_revisions(
        api, base="2026.12.9", head="2026.12.10", tested="2026.12.10"
    )

    assert _run(api)[-1] == "All required checks completed successfully."
    assert (
        "requirements_test.txt",
        HEAD_SHA,
        "contributor/fork",
    ) in api.content_requests


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, "custom_components/allpowers_ble/manifest.json"),
                json.dumps({"version": "0.9.0"}),
            ),
            "Integration version regressed",
        ),
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, ".release-please-manifest.json"), json.dumps({})
            ),
            "removed package history",
        ),
        (
            lambda api: api.contents.__setitem__(
                (HEAD_SHA, ".release-please-manifest.json"),
                json.dumps({".": "not-a-version"}),
            ),
            "Invalid semantic version",
        ),
    ],
)
def test_sync_rejects_release_metadata_regressions_and_malformed_versions(
    mutate: Any, message: str
) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    mutate(api)

    with pytest.raises(GateError, match=message):
        _run(api)


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (
            "custom_components/allpowers_ble/manifest.json",
            "{}",
            "string versions",
        ),
        (
            "custom_components/allpowers_ble/manifest.json",
            json.dumps({"version": 12}),
            "string versions",
        ),
        (
            "custom_components/allpowers_ble/manifest.json",
            "[]",
            "JSON objects",
        ),
        (".release-please-manifest.json", "[]", "version objects"),
        (
            ".release-please-manifest.json",
            json.dumps({".": None}),
            "versions must be strings",
        ),
    ],
)
def test_sync_rejects_missing_non_string_or_malformed_metadata(
    path: str, value: str, message: str
) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents[(HEAD_SHA, path)] = value

    with pytest.raises(GateError, match=message):
        _run(api)


@pytest.mark.parametrize("version", INVALID_SEMVER)
def test_sync_gate_rejects_every_non_semver_version(version: str) -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents[(HEAD_SHA, "custom_components/allpowers_ble/manifest.json")] = (
        json.dumps({"version": version})
    )
    api.contents[(HEAD_SHA, ".release-please-manifest.json")] = json.dumps(
        {".": version}
    )

    with pytest.raises(GateError, match="Invalid semantic version"):
        _run(api)


def test_sync_rejects_missing_manifest_content() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents.pop((HEAD_SHA, "custom_components/allpowers_ble/manifest.json"))

    with pytest.raises(GateError, match="no file at head-current"):
        _run(api)


def test_release_precedence_handles_prerelease_and_rejects_leading_zero() -> None:
    assert promotion_metadata.semver_key("1.2.3-rc.2") < promotion_metadata.semver_key(
        "1.2.3-rc.10"
    )
    assert promotion_metadata.semver_key("1.2.3-rc.10") < promotion_metadata.semver_key(
        "1.2.3"
    )
    api = FakeApi(
        base_version="1.2.3-rc.2",
        head_version="1.2.3",
        files=[{"filename": "CHANGELOG.md"}],
    )
    assert _run(api)[-1] == "All required checks completed successfully."

    invalid = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    invalid.contents[(HEAD_SHA, ".release-please-manifest.json")] = json.dumps(
        {".": "1.2.3-01"}
    )
    with pytest.raises(GateError, match="Invalid semantic version"):
        _run(invalid)


@pytest.mark.parametrize(
    "lower,higher", tuple(zip(PRECEDENCE_ORDER, PRECEDENCE_ORDER[1:], strict=False))
)
def test_sync_gate_enforces_semver_precedence_pairs(lower: str, higher: str) -> None:
    forward = FakeApi(base_version=lower, head_version=higher)
    assert _run(forward)[-1] == "All required checks completed successfully."

    reverse = FakeApi(base_version=higher, head_version=lower)
    with pytest.raises(GateError, match="regressed"):
        _run(reverse)


@pytest.mark.parametrize(
    ("base", "head"),
    [("1.4.0+build.1", "1.4.0+build.2"), ("1.4.0+build.2", "1.4.0+build.1")],
)
def test_sync_gate_treats_build_metadata_as_equal_precedence(
    base: str, head: str
) -> None:
    api = FakeApi(base_version=base, head_version=head)
    assert _run(api)[-1] == "All required checks completed successfully."


def test_sync_rejects_removed_historical_changelog_heading() -> None:
    api = FakeApi(files=[{"filename": "CHANGELOG.md"}])
    api.contents[(BASE_SHA, "CHANGELOG.md")] = (
        "# Changelog\n\n" + _heading("1.0.0") + "\n\n" + _heading("0.9.0")
    )
    api.contents[(HEAD_SHA, "CHANGELOG.md")] = (
        "# Changelog\n\n" + _heading("1.2.0") + "\n\n" + _heading("1.0.0")
    )

    with pytest.raises(GateError, match="Changelog history was removed for 0.9.0"):
        _run(api)


def test_promotion_rejects_release_metadata_file_changes() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[{"filename": ".release-please-manifest.json"}],
    )

    with pytest.raises(
        GateError,
        match="is managed",
    ):
        _run(api)


def test_promotion_rejects_integration_version_changes() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.3.0",
        files=[{"filename": "README.md"}],
    )

    with pytest.raises(
        GateError, match="Promotion must preserve the integration version"
    ):
        _run(api)


def test_promotion_with_unchanged_release_metadata_is_allowed() -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[{"filename": "README.md"}],
    )
    api.contents[(HEAD_SHA, "CHANGELOG.md")] = api.contents[(BASE_SHA, "CHANGELOG.md")]

    assert _run(api)[-1] == "All required checks completed successfully."


def test_ordinary_feature_cannot_update_release_manifest_version() -> None:
    api = FakeApi(
        head_ref="feature/release-bump",
        head_version="1.1.0",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )

    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


@pytest.mark.parametrize(
    "file_change",
    [
        {
            "filename": "custom_components/allpowers_ble/manifest.json",
            "status": "removed",
        },
        {
            "filename": "docs/manifest.json",
            "previous_filename": "custom_components/allpowers_ble/manifest.json",
            "status": "renamed",
        },
    ],
)
def test_feature_pr_cannot_delete_or_rename_integration_manifest(
    file_change: dict[str, Any],
) -> None:
    api = FakeApi(head_ref="feature/manifest", files=[file_change])

    with pytest.raises(GateError, match="deleted or renamed"):
        _run(api)


def test_fork_version_preserving_manifest_change_is_validated() -> None:
    api = FakeApi(
        head_ref="feature/manifest",
        head_repo="fork/repo",
        head_version="1.0.0",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    api.contents[(HEAD_SHA, "custom_components/allpowers_ble/manifest.json")] = (
        json.dumps({"version": "1.0.0", "name": "Fork-edited integration metadata"})
    )

    assert _run(api)[-1] == "All required checks completed successfully."


def test_fork_cannot_use_manifest_change_to_bump_release_version() -> None:
    api = FakeApi(
        head_ref="feature/manifest",
        head_repo="fork/repo",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    api.contents[(HEAD_SHA, "custom_components/allpowers_ble/manifest.json")] = (
        json.dumps({"version": "9.9.9"})
    )
    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


def test_fork_named_main_cannot_use_sync_release_exception() -> None:
    api = FakeApi(
        head_ref="main",
        head_repo="fork/repo",
        files=[{"filename": "custom_components/allpowers_ble/manifest.json"}],
    )
    with pytest.raises(GateError, match="must preserve the integration version"):
        _run(api)


@pytest.mark.parametrize(
    "file_change",
    [
        {"filename": "CHANGELOG.md", "status": "removed"},
        {
            "filename": "docs/renamed-changelog.md",
            "previous_filename": "CHANGELOG.md",
            "status": "renamed",
        },
        {"filename": ".release-please-manifest.json", "status": "removed"},
        {
            "filename": "docs/release-state.json",
            "previous_filename": ".release-please-manifest.json",
            "status": "renamed",
        },
    ],
)
def test_promotion_rejects_deleted_or_renamed_release_files(
    file_change: dict[str, Any],
) -> None:
    api = FakeApi(
        base_ref="main",
        head_ref="devel",
        base_version="1.2.0",
        head_version="1.2.0",
        files=[file_change],
    )

    with pytest.raises(
        GateError,
        match="is managed|was deleted or renamed",
    ):
        _run(api)


def test_preflight_and_merge_gate_share_release_metadata_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_allow_newer: list[bool] = []
    original = promotion_metadata.validate_gate_release_metadata

    def shared_policy(**kwargs: Any) -> None:
        observed_allow_newer.append(kwargs["allow_newer"])
        original(**kwargs)

    monkeypatch.setattr(
        promotion_metadata, "validate_gate_release_metadata", shared_policy
    )
    monkeypatch.setattr(merge_gate, "validate_gate_release_metadata", shared_policy)
    git_files = {
        ("base", promotion_metadata.INTEGRATION_MANIFEST): json.dumps(
            {"version": "1.2.0"}
        ),
        ("head", promotion_metadata.INTEGRATION_MANIFEST): json.dumps(
            {"version": "1.2.0"}
        ),
        ("base", promotion_metadata.RELEASE_MANIFEST): json.dumps({".": "1.2.0"}),
        ("head", promotion_metadata.RELEASE_MANIFEST): json.dumps({".": "1.2.0"}),
        ("base", promotion_metadata.CHANGELOG): f"# Changelog\n\n{_heading('1.2.0')}\n",
        ("head", promotion_metadata.CHANGELOG): f"# Changelog\n\n{_heading('1.2.0')}\n",
    }
    monkeypatch.setattr(promotion_metadata, "_changed_paths", lambda *_args: set())
    monkeypatch.setattr(
        promotion_metadata,
        "_git_text",
        lambda revision, path: git_files[(revision, path)],
    )

    promotion_metadata.validate_revisions("base", "head", "main", "devel")
    _run(FakeApi(files=[{"filename": "CHANGELOG.md"}]))

    assert observed_allow_newer == [False, True]


@pytest.mark.parametrize(
    ("base_repo", "head_repo"),
    [("owner/repo", "fork/repo"), (None, "owner/repo"), ("owner/repo", None)],
)
def test_fork_or_missing_repo_identity_cannot_use_sync_exception(
    base_repo: str | None, head_repo: str | None
) -> None:
    api = FakeApi(
        base_repo=base_repo,
        head_repo=head_repo,
        files=[{"filename": "CHANGELOG.md"}],
    )

    with pytest.raises(GateError, match="CHANGELOG.md is managed"):
        _run(api)


def test_feature_pr_keeps_normal_changelog_policy() -> None:
    api = FakeApi(
        head_ref="feature/docs",
        files=[{"filename": "README.md"}],
    )

    assert _run(api)[-1] == "All required checks completed successfully."


@pytest.mark.parametrize("filename", ["CHANGELOG.md", ".release-please-manifest.json"])
def test_feature_pr_cannot_edit_release_please_files(filename: str) -> None:
    api = FakeApi(head_ref="feature/docs", files=[{"filename": filename}])

    with pytest.raises(GateError, match="managed by Release Please"):
        _run(api)


def test_main_branch_policy_restricts_sources_and_release_bot_identity() -> None:
    feature = FakeApi(base_ref="main", head_ref="feature/unrelated")
    with pytest.raises(GateError, match="must come from 'devel'"):
        _run(feature)

    release_pr = FakeApi(base_ref="main", head_ref="release-please--1")
    event = _event(release_pr)
    event["pull_request"]["user"] = {"login": "ordinary-user", "type": "User"}
    with pytest.raises(GateError, match="approved bot"):
        run_gate(
            event,
            release_pr,
            OWNER,
            REPO,
            log=lambda _message: None,
        )


@pytest.mark.parametrize(
    ("base_repo", "head_repo"),
    [
        (f"{OWNER}/{REPO}", f"{OWNER}/{REPO}"),
        (f"{OWNER}/{REPO}", "foreign/repo"),
        (f"{OWNER}/{REPO}", None),
        ("foreign/repo", f"{OWNER}/{REPO}"),
        (None, f"{OWNER}/{REPO}"),
    ],
)
def test_release_please_exception_requires_target_repository_identity(
    base_repo: str | None, head_repo: str | None
) -> None:
    release_pr = FakeApi(
        base_ref="main",
        head_ref="release-please--1",
        base_version="1.2.0",
        head_version="1.3.0",
        base_repo=base_repo,
        head_repo=head_repo,
        files=[
            {"filename": "CHANGELOG.md"},
            {"filename": ".release-please-manifest.json"},
            {"filename": "custom_components/allpowers_ble/manifest.json"},
        ],
    )
    release_event = _event(release_pr)
    release_event["pull_request"]["user"] = {
        "login": "release-please[bot]",
        "type": "Bot",
    }
    if base_repo == f"{OWNER}/{REPO}" and head_repo == f"{OWNER}/{REPO}":
        messages: list[str] = []
        run_gate(release_event, release_pr, OWNER, REPO, log=messages.append)
        assert messages[-1] == "All required checks completed successfully."
    else:
        with pytest.raises(GateError, match="same target repository"):
            run_gate(
                release_event,
                release_pr,
                OWNER,
                REPO,
                log=lambda _message: None,
            )
