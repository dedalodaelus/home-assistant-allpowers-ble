"""Tests for Git and REST-based promotion preparation."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from scripts._shared import github_api
from scripts.repository.automation import promote_devel, promotion_metadata
from scripts.repository.automation.promote_devel import PromotionError
from tests.repository.version_cases import (
    INVALID_SEMVER,
    PRECEDENCE_ORDER,
    VALID_SEMVER,
)

TEMPLATE = """## Summary

### Changes

<!-- GENERATED_COMMITS -->

### Tests

<!-- GENERATED_TESTS -->
"""


def test_render_body_groups_mixed_commits_in_exact_markdown_order() -> None:
    commit_log = "\n".join(
        (
            "0000001\trefactor: extract keepalive recovery (#462)",
            "0000002\tfeat(ha-upgrade): synchronize baseline (#533) (#534)",
            "0000003\tfeat(ha): add config options (#510)",
            "0000004\tfeat(dev-container): zulu credential setup (#999)",
            "0000005\tfeat(devcontainer): alpha credential setup (#001)",
            "0000006\tfeat(devcontainer): add credential-free base (#441)",
            "0000007\tfeat(devcontainer): add credential-free base (#441)",
            "0000008\tfix(ble): zulu recovery path (#999)",
            "0000009\tfix(ble): bound GATT initialization (#452)",
            "0000010\tfix(ci): expose upgrade tools (#508)",
            "0000011\tfix(ble): alpha recovery path (#001)",
            "0000012\trefactor(hil): reorganize HIL review suites (#450)",
            "0000013\trefactor(ble): modularize session decisions (#456)",
            "0000014\ttest: reorganize HIL suites",
            "0000015\ttest(ble): preserve unknown command bits (#445)",
            "0000016\tdocs: explain promotion workflow (#500)",
            "0000017\tci: require verified promotion revisions (#501)",
            "0000018\tbuild: update validation tooling (#502)",
            "0000019\tchore(ci): synchronize main into devel",
            "0000020\trevert: revert unsafe promotion (#503)",
            "0000021\tperf: reduce validation startup time (#504)",
            "0000022\tfeat!: replace promotion format (#505)",
            "0000023\tfeature: keep unknown type subject intact",
            "0000024\tMerge pull request #435 from owner/main",
            "0000025\ttest: reorganize HIL suites",
        )
    )
    with (
        patch.object(
            promote_devel,
            "run",
            return_value=commit_log,
        ),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess(
                [], 0, b"tests/test_feature.py\0README.md\0", b""
            ),
        ),
    ):
        body = promote_devel.render_body(TEMPLATE, "base", "head")

    assert (
        body
        == """## Summary

### Changes

#### Features

- BREAKING: replace promotion format (#505)

##### Dev Container

- zulu credential setup (#999)
- alpha credential setup (#001)
- add credential-free base (#441)
- add credential-free base (#441)

##### Home Assistant

- add config options (#510)

##### Home Assistant Upgrade

- synchronize baseline (#533, #534)

#### Bug Fixes

##### BLE

- zulu recovery path (#999)
- bound GATT initialization (#452)
- alpha recovery path (#001)

##### CI

- expose upgrade tools (#508)

#### Performance Improvements

- reduce validation startup time (#504)

#### Code Refactoring

- extract keepalive recovery (#462)

##### BLE

- modularize session decisions (#456)

##### HIL

- reorganize HIL review suites (#450)

#### Tests

- reorganize HIL suites
- reorganize HIL suites

##### BLE

- preserve unknown command bits (#445)

#### Documentation

- explain promotion workflow (#500)

#### Continuous Integration

- require verified promotion revisions (#501)

#### Build System

- update validation tooling (#502)

#### Maintenance

##### CI

- synchronize main into devel

#### Reverts

- revert unsafe promotion (#503)

#### Other Changes

- feature: keep unknown type subject intact
- Merge pull request #435 from owner/main

### Tests

* `tests/test_feature.py`
"""
    )


def test_repository_promotion_template_markers_are_consumed() -> None:
    root = Path(__file__).resolve().parents[3]
    template = (root / ".github/PULL_REQUEST_TEMPLATE/promotion.md").read_text(
        encoding="utf-8"
    )
    with (
        patch.object(
            promote_devel,
            "run",
            return_value="0123456789abcdef\tfeat: actual template smoke (#602)\n",
        ),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess(
                [], 0, b"tests/repository/automation/test_promote_devel.py\0", b""
            ),
        ),
    ):
        body = promote_devel.render_body(template, "base", "head")

    assert "<!-- GENERATED_COMMITS -->" not in body
    assert "<!-- GENERATED_TESTS -->" not in body
    assert "actual template smoke (#602)" in body
    assert "tests/repository/automation/test_promote_devel.py" in body


def test_render_body_fails_when_no_commits_exist() -> None:
    with (
        patch.object(promote_devel, "run", side_effect=[""]),
        pytest.raises(PromotionError, match="no promotable commits"),
    ):
        promote_devel.render_body(TEMPLATE, "base", "head")


def test_render_body_omits_empty_categories() -> None:
    with (
        patch.object(
            promote_devel,
            "run",
            return_value="0123456789abcdef\tfeat: add lone feature (#123)\n",
        ),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
    ):
        body = promote_devel.render_body(TEMPLATE, "base", "head")

    assert (
        body
        == """## Summary

### Changes

#### Features

- add lone feature (#123)

### Tests

* No test files changed. This describes changed files, not test results.
"""
    )


class FakeGitHubApi:
    owner = "owner"
    repo = "repo"
    api_url = "https://api.github.com"
    api_url = "https://api.github.com"

    def __init__(self, pulls: list[dict[str, object]] | None = None) -> None:
        self.pulls = pulls or []
        self.created: dict[str, object] | None = None
        self.create_args: dict[str, object] | None = None
        self.create_call_count = 0
        self.detail: dict[str, object] | None = None
        self.create_error: Exception | None = None

    def list_pull_requests(self, **_kwargs: object) -> list[dict[str, object]]:
        return self.pulls

    def create_pull_request(self, **kwargs: object) -> dict[str, object]:
        self.create_call_count += 1
        self.create_args = kwargs
        if self.create_error is not None:
            raise self.create_error
        if self.created is None:
            self.created = _rest_pr(42, kwargs.get("draft", False), "head", "base")
        return self.created

    def pull_request(self, _number: int) -> dict[str, object]:
        return self.detail or self.created or {}


def _rest_pr(
    number: int, draft: object, head_sha: str, base_sha: str
) -> dict[str, object]:
    return {
        "number": number,
        "html_url": f"https://github.com/owner/repo/pull/{number}",
        "state": "open",
        "draft": draft,
        "base": {"ref": "main", "sha": base_sha, "repo": {"full_name": "owner/repo"}},
        "head": {"ref": "devel", "sha": head_sha, "repo": {"full_name": "owner/repo"}},
    }


def test_open_promotion_selects_same_repository_pr_after_fork_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fork = _rest_pr(4, True, "head", "base")
    fork["html_url"] = "https://github.com/fork/repo/pull/4"
    fork["head"]["repo"] = {"full_name": "fork/repo"}  # type: ignore[index]
    own = _rest_pr(5, True, "head", "base")
    api = FakeGitHubApi([fork, own])
    monkeypatch.setattr(promote_devel, "client_from_env", lambda **_kwargs: api)
    assert promote_devel.open_promotion() == {
        "url": own["html_url"],
        "number": 5,
        "isDraft": True,
        "baseSha": "base",
        "headSha": "head",
    }


def test_open_promotion_ignores_fork_only_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    fork = _rest_pr(4, True, "head", "base")
    fork["head"]["repo"] = {"full_name": "fork/repo"}  # type: ignore[index]
    monkeypatch.setattr(
        promote_devel, "client_from_env", lambda **_kwargs: FakeGitHubApi([fork])
    )
    assert promote_devel.open_promotion() is None


def test_open_promotion_rejects_incomplete_repository_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _rest_pr(6, True, "head", "base")
    candidate["head"]["repo"] = None  # type: ignore[index]
    monkeypatch.setattr(
        promote_devel,
        "client_from_env",
        lambda **_kwargs: FakeGitHubApi([candidate]),
    )

    with pytest.raises(PromotionError, match="incomplete repository identity"):
        promote_devel.open_promotion()


def test_open_promotion_rejects_url_for_another_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _rest_pr(7, True, "head", "base")
    candidate["html_url"] = "https://github.com/other/repo/pull/7"
    monkeypatch.setattr(
        promote_devel,
        "client_from_env",
        lambda **_kwargs: FakeGitHubApi([candidate]),
    )

    with pytest.raises(PromotionError, match="mismatched identity"):
        promote_devel.open_promotion()


def test_open_promotion_returns_none_when_no_pr_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        promote_devel, "client_from_env", lambda **_kwargs: FakeGitHubApi()
    )
    assert promote_devel.open_promotion() is None


def test_open_promotion_rejects_invalid_rest_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeGitHubApi([{"base": None, "head": None}])
    monkeypatch.setattr(promote_devel, "client_from_env", lambda **_kwargs: api)
    with pytest.raises(PromotionError, match="without base/head"):
        promote_devel.open_promotion()


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def test_prepare_promotion_creates_draft_from_real_local_git_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = tmp_path / "origin.git"
    repo = tmp_path / "checkout"
    subprocess.run(
        ["git", "init", "--bare", str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "clone", str(remote), str(repo)], check=True, capture_output=True
    )
    _git(repo, "config", "user.name", "Promotion test")
    _git(repo, "config", "user.email", "promotion@example.test")
    _git(repo, "switch", "-c", "main")

    manifest_path = repo / "custom_components/allpowers_ble/manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text('{"version": "1.2.3"}\n', encoding="utf-8")
    (repo / ".release-please-manifest.json").write_text(
        '{".": "1.2.3"}\n', encoding="utf-8"
    )
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: initialize release metadata")
    _git(repo, "push", "--set-upstream", "origin", "main")
    base_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "switch", "-c", "devel")
    (repo / "tests").mkdir()
    (repo / "tests/test_promotion_smoke.py").write_text(
        "def test_smoke():\n    assert True\n", encoding="utf-8"
    )
    (repo / "README.md").write_text("Promotion change\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat(ha-upgrade): update promotion smoke change (#43)")
    (repo / "README.md").write_text(
        "Promotion change\nHome Assistant scope\n", encoding="utf-8"
    )
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "feat(ha): add promotion smoke coverage (#42)")
    (repo / "README.md").write_text(
        "Promotion change\nHome Assistant scope\nalpha follow-up\n",
        encoding="utf-8",
    )
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "feat(ha): alpha follow-up (#41)")
    (repo / "README.md").write_text(
        "Promotion change\nHome Assistant scope\nalpha follow-up\nConfig flow scope\n",
        encoding="utf-8",
    )
    _git(repo, "add", "README.md")
    _git(
        repo,
        "commit",
        "-m",
        "refactor(config-flow): split setup and reconfigure logic (#480)",
    )
    _git(repo, "push", "--set-upstream", "origin", "devel")
    head_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    url = "https://github.com/owner/repo/pull/42"
    api = FakeGitHubApi()
    api.created = _rest_pr(42, True, head_sha, base_sha)
    api.detail = api.created
    monkeypatch.setattr(promote_devel, "client_from_env", lambda **_kwargs: api)

    assert promote_devel.prepare_promotion(TEMPLATE) == url
    assert api.create_args is not None
    assert api.create_args["draft"] is True
    assert api.create_args["base"] == "main"
    assert api.create_args["head"] == "devel"
    body = str(api.create_args["body"])
    assert (
        "#### Features\n\n##### Home Assistant\n\n"
        "- add promotion smoke coverage (#42)\n"
        "- alpha follow-up (#41)\n\n"
        "##### Home Assistant Upgrade\n\n"
        "- update promotion smoke change (#43)"
    ) in body
    assert "##### Config Flow\n\n- split setup and reconfigure logic (#480)" in body
    assert "initialize release metadata" not in body
    assert "https://github.com/owner/repo/commit/" not in body
    assert "tests/test_promotion_smoke.py" in body


def test_prepare_promotion_reuses_open_draft_without_fetching() -> None:
    existing = {
        "url": "https://github.com/owner/repo/pull/9",
        "number": 9,
        "isDraft": True,
    }
    with (
        patch.object(promote_devel, "open_promotion", return_value=existing),
        patch.object(promote_devel, "inspect_promotion", return_value=existing),
    ):
        assert promote_devel.prepare_promotion(TEMPLATE) == existing["url"]


def test_prepare_promotion_fails_closed_for_diverged_refs() -> None:
    with (
        patch.object(promote_devel, "open_promotion", return_value=None),
        patch.object(promote_devel, "run", return_value="") as command,
        patch.object(promote_devel, "remote_refs", return_value=("main", "devel")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 1, b"", b""),
        ),
        pytest.raises(PromotionError, match="diverged"),
    ):
        promote_devel.prepare_promotion(TEMPLATE)
    assert command.call_count == 3  # fetch and both commit-object checks


def test_prepare_promotion_identical_trees_are_a_noop() -> None:
    with (
        patch.object(promote_devel, "open_promotion", return_value=None),
        patch.object(promote_devel, "run", side_effect=["", "", "", "tree", "tree"]),
        patch.object(promote_devel, "remote_refs", return_value=("main", "devel")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
    ):
        assert promote_devel.prepare_promotion(TEMPLATE) is None


def test_prepare_promotion_rejects_refs_moving_before_pr_creation() -> None:
    with (
        patch.object(promote_devel, "open_promotion", return_value=None),
        patch.object(
            promote_devel, "run", side_effect=["", "", "", "main-tree", "devel-tree"]
        ),
        patch.object(
            promote_devel,
            "remote_refs",
            side_effect=[("main", "devel"), ("new-main", "devel")],
        ),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
        patch.object(promote_devel, "validate_revisions"),
        patch.object(promote_devel, "render_body", return_value="body"),
        pytest.raises(PromotionError, match="moved during preflight"),
    ):
        promote_devel.prepare_promotion(TEMPLATE)


@pytest.mark.parametrize("changed_sha", ["none", "head", "base"])
def test_prepare_promotion_checks_each_sha_independently(changed_sha: str) -> None:
    opened = iter([None, None])
    api = FakeGitHubApi()
    api.created = _rest_pr(3, True, "devel", "main")
    api.detail = _rest_pr(
        3,
        True,
        "new-head" if changed_sha == "head" else "devel",
        "new-base" if changed_sha == "base" else "main",
    )
    with (
        patch.object(promote_devel, "open_promotion", side_effect=lambda: next(opened)),
        patch.object(
            promote_devel,
            "run",
            side_effect=["", "", "", "main-tree", "devel-tree"],
        ),
        patch.object(promote_devel, "remote_refs", return_value=("main", "devel")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
        patch.object(promote_devel, "client_from_env", return_value=api),
        patch.object(promote_devel, "validate_revisions"),
        patch.object(promote_devel, "render_body", return_value="body"),
    ):
        if changed_sha == "none":
            assert promote_devel.prepare_promotion(TEMPLATE) == api.created["html_url"]
        else:
            with pytest.raises(PromotionError, match="validated revisions"):
                promote_devel.prepare_promotion(TEMPLATE)
    assert api.create_call_count == 1


@pytest.mark.parametrize(
    ("mismatch", "error_match"),
    [("post", "mismatched identity"), ("detail", "mismatched PR")],
)
def test_prepare_promotion_rejects_inconsistent_created_pr_identity(
    mismatch: str, error_match: str
) -> None:
    opened = iter([None, None, None])
    api = FakeGitHubApi()
    api.created = _rest_pr(42, True, "head", "base")
    api.detail = _rest_pr(43 if mismatch == "detail" else 42, True, "head", "base")
    if mismatch == "post":
        api.created["html_url"] = "https://github.com/owner/repo/pull/43"
    with (
        patch.object(promote_devel, "open_promotion", side_effect=lambda: next(opened)),
        patch.object(
            promote_devel,
            "run",
            side_effect=["", "", "", "base-tree", "head-tree"],
        ),
        patch.object(promote_devel, "remote_refs", return_value=("base", "head")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
        patch.object(promote_devel, "client_from_env", return_value=api),
        patch.object(promote_devel, "validate_revisions"),
        patch.object(promote_devel, "render_body", return_value="body"),
        pytest.raises(PromotionError, match=error_match),
    ):
        promote_devel.prepare_promotion(TEMPLATE)


def test_prepare_promotion_surfaces_git_errors() -> None:
    with (
        patch.object(promote_devel, "open_promotion", return_value=None),
        patch.object(
            promote_devel,
            "run",
            side_effect=PromotionError("git fetch permission denied"),
        ),
        pytest.raises(PromotionError, match="permission denied"),
    ):
        promote_devel.prepare_promotion(TEMPLATE)


def test_prepare_promotion_reuses_pr_won_by_concurrent_invocation() -> None:
    existing = {
        "url": "https://github.com/owner/repo/pull/12",
        "number": 12,
        "isDraft": True,
        "baseSha": "main",
        "headSha": "devel",
    }
    opened = iter([None, None, existing])
    api = FakeGitHubApi()
    api.create_error = github_api.GitHubApiError("already exists")
    api.detail = _rest_pr(12, True, "devel", "main")

    with (
        patch.object(promote_devel, "open_promotion", side_effect=lambda: next(opened)),
        patch.object(
            promote_devel, "run", side_effect=["", "", "", "main-tree", "devel-tree"]
        ),
        patch.object(promote_devel, "remote_refs", return_value=("main", "devel")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
        patch.object(promote_devel, "client_from_env", return_value=api),
        patch.object(promote_devel, "validate_revisions"),
        patch.object(promote_devel, "render_body", return_value="body"),
    ):
        assert promote_devel.prepare_promotion(TEMPLATE) == existing["url"]


def test_prepare_promotion_rejects_stale_pr_won_by_ambiguous_create() -> None:
    candidate = {
        "url": "https://github.com/owner/repo/pull/12",
        "number": 12,
        "isDraft": True,
        "baseSha": "main",
        "headSha": "stale-head",
    }
    opened = iter([None, None, candidate])
    api = FakeGitHubApi()
    api.create_error = github_api.GitHubApiError("request timed out")
    api.detail = _rest_pr(12, True, "stale-head", "main")

    with (
        patch.object(promote_devel, "open_promotion", side_effect=lambda: next(opened)),
        patch.object(
            promote_devel, "run", side_effect=["", "", "", "main-tree", "devel-tree"]
        ),
        patch.object(promote_devel, "remote_refs", return_value=("main", "devel")),
        patch.object(
            promote_devel,
            "run_git",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ),
        patch.object(promote_devel, "client_from_env", return_value=api),
        patch.object(promote_devel, "validate_revisions"),
        patch.object(promote_devel, "render_body", return_value="body"),
        pytest.raises(PromotionError, match="validated refs do not match"),
    ):
        promote_devel.prepare_promotion(TEMPLATE)

    assert api.create_args is not None
    assert api.create_args["draft"] is True


@pytest.mark.parametrize(
    ("base", "head", "regresses"),
    [
        ("1.2.3", "1.2.3", False),
        ("1.2.3", "1.2.4", False),
        ("1.2.3", "1.2.2", True),
        ("1.2.3", "1.2.3-rc.1", True),
        ("1.2.3-rc.1", "1.2.3", False),
    ],
)
def test_semver_preflight_rejects_version_regression(
    base: str, head: str, regresses: bool
) -> None:
    if regresses:
        with pytest.raises(promotion_metadata.MetadataError, match="regressed"):
            promotion_metadata.validate_version_change(base, head)
    else:
        promotion_metadata.validate_version_change(base, head)


def test_promotion_requires_unchanged_integration_version() -> None:
    with pytest.raises(promotion_metadata.MetadataError, match="must remain unchanged"):
        promotion_metadata.validate_version_policy("1.2.3", "1.2.4", "main", "devel")


def test_main_to_devel_sync_can_import_newer_release_metadata() -> None:
    promotion_metadata.validate_version_policy("0.3.0", "1.2.0", "devel", "main")
    promotion_metadata.validate_release_file_changes(
        {"CHANGELOG.md", ".release-please-manifest.json"},
        "devel",
        "main",
        same_repository_sync=True,
    )
    promotion_metadata.validate_release_please_versions({".": "0.3.0"}, {".": "1.2.0"})


def test_sync_file_exception_requires_same_repository_evidence() -> None:
    with pytest.raises(promotion_metadata.MetadataError, match="CHANGELOG.md"):
        promotion_metadata.validate_release_file_changes(
            {"CHANGELOG.md"}, "devel", "main"
        )


def test_main_to_devel_sync_rejects_release_metadata_regression() -> None:
    with pytest.raises(promotion_metadata.MetadataError, match="regressed"):
        promotion_metadata.validate_version_policy("1.2.0", "0.3.0", "devel", "main")
    with pytest.raises(promotion_metadata.MetadataError, match="regressed"):
        promotion_metadata.validate_release_please_versions(
            {".": "1.2.0"}, {".": "0.3.0"}
        )


def test_release_please_manifest_cannot_drop_history_or_regress() -> None:
    with pytest.raises(promotion_metadata.MetadataError, match="regressed"):
        promotion_metadata.validate_release_please_versions(
            {".": "1.2.0"}, {".": "1.1.9"}
        )
    with pytest.raises(
        promotion_metadata.MetadataError, match="removed package history"
    ):
        promotion_metadata.validate_release_please_versions({".": "1.2.0"}, {})


@pytest.mark.parametrize("version", VALID_SEMVER)
def test_promotion_semver_key_accepts_semver_versions(version: str) -> None:
    promotion_metadata.semver_key(version)


@pytest.mark.parametrize("version", INVALID_SEMVER)
def test_promotion_semver_key_rejects_non_semver_versions(version: str) -> None:
    with pytest.raises(
        promotion_metadata.MetadataError,
        match="Invalid semantic version in integration manifest",
    ):
        promotion_metadata.semver_key(version)


@pytest.mark.parametrize("version", (*VALID_SEMVER, *INVALID_SEMVER))
def test_promotion_metadata_main_checks_real_git_revision_versions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    version: str,
) -> None:
    repo = tmp_path / "promotion-metadata"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.name", "SemVer test")
    _git(repo, "config", "user.email", "semver@example.test")
    (repo / "custom_components/allpowers_ble").mkdir(parents=True)
    (repo / "custom_components/allpowers_ble/manifest.json").write_text(
        json.dumps({"version": version}), encoding="utf-8"
    )
    (repo / ".release-please-manifest.json").write_text(
        json.dumps({".": version}), encoding="utf-8"
    )
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "test: seed promotion metadata")
    sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "promotion_metadata.py",
            "--base-sha",
            sha,
            "--head-sha",
            sha,
            "--base-ref",
            "main",
            "--head-ref",
            "devel",
        ],
    )

    result = promotion_metadata.main()
    output = capsys.readouterr()
    if version in VALID_SEMVER:
        assert result == 0
        assert output.out == "Release metadata validation passed\n"
        assert output.err == ""
    else:
        assert result == 1
        assert "Invalid semantic version in integration manifest" in output.err


def test_promotion_semver_precedence_matches_specification_cases() -> None:
    keys = [promotion_metadata.semver_key(version) for version in PRECEDENCE_ORDER]
    assert keys == sorted(keys)
    assert promotion_metadata.semver_key("1.4.0+build.1") == (
        promotion_metadata.semver_key("1.4.0+build.2")
    )
    with pytest.raises(promotion_metadata.MetadataError, match="must remain unchanged"):
        promotion_metadata.validate_version_policy(
            "1.4.0+build.1", "1.4.0+build.2", "main", "devel"
        )


def test_promotion_changelog_history_keeps_build_metadata_identity() -> None:
    base = "# Changelog\n\n## [1.4.0+build.1](https://example.test/compare/1.3.0...1.4.0+build.1)\n"
    head = "# Changelog\n\n## [1.4.0+build.2](https://example.test/compare/1.3.0...1.4.0+build.2)\n"
    with pytest.raises(promotion_metadata.MetadataError, match="1.4.0\\+build.1"):
        promotion_metadata.validate_changelog_history(base, head)


def test_release_files_are_protected_in_promotion() -> None:
    with pytest.raises(promotion_metadata.MetadataError, match="CHANGELOG.md"):
        promotion_metadata.validate_release_file_changes(
            {"CHANGELOG.md"}, "main", "devel"
        )
    with pytest.raises(
        promotion_metadata.MetadataError, match=".release-please-manifest.json"
    ):
        promotion_metadata.validate_release_file_changes(
            {".release-please-manifest.json"}, "main", "devel"
        )


def test_renamed_manifest_source_is_treated_as_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Completed:
        returncode = 0
        stdout = (
            b"R100\0custom_components/allpowers_ble/manifest.json\0docs/manifest.json\0"
        )
        stderr = b""

    monkeypatch.setattr(
        promotion_metadata, "run_git", lambda *args, **kwargs: Completed()
    )
    paths = promotion_metadata._changed_paths("base", "head")
    with pytest.raises(promotion_metadata.MetadataError, match="deleted or renamed"):
        promotion_metadata.validate_release_file_changes(paths, "main", "devel")
