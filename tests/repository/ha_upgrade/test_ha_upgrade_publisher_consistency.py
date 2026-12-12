"""Exercise bounded recovery from stale GitHub pull request read models."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, cast

import pytest

from scripts.ha_upgrade.github import PublicationError
from scripts.ha_upgrade import remote
from scripts.ha_upgrade.advisories import upgrade_pr_body
from scripts.ha_upgrade.publisher import _pr_title
from tests.repository.ha_upgrade.test_ha_upgrade_publisher import (
    BRANCH,
    BRANCH_SHA,
    CONFLICT_SHA,
    FakeGitHubAPI,
    _calls,
    _contents,
    _git,
    _publish,
    _write_upgrade,
)


class LaggingPullRequestAPI(FakeGitHubAPI):
    """Return a prior PR head for selected reads after moving its branch ref."""

    def __init__(self, base_sha: str) -> None:
        super().__init__(base_sha)
        self.stale_pr: dict[str, Any] | None = None
        self.stale_reads: int | None = 0
        self.identity_change: str | None = None
        self.concurrent_ref_change = False
        self.stale_create_response = False
        self.stale_created_pr_view = False
        self.move_ref_after_published_ref_read = False
        self.published_ref_reads = 0
        self.move_ref_after_pr_read: int | None = None
        self.pr_reads_after_ref_update = 0
        self.replacement_number = False
        self.branch_was_published = False
        self.move_on_next_ref_read = False
        self.empty_pr_reads = 0

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        clean_path = path.split("?", 1)[0]
        if (
            method == "GET"
            and clean_path == f"git/ref/heads/{BRANCH}"
            and self.move_ref_after_published_ref_read
            and self.branch_was_published
        ):
            result = super().request(method, path, payload, missing_ok=missing_ok)
            self.published_ref_reads += 1
            if self.published_ref_reads == 1:
                self.branch_sha = CONFLICT_SHA
                self.refs[BRANCH] = CONFLICT_SHA
            return result
        if (
            method == "GET"
            and clean_path == f"git/ref/heads/{BRANCH}"
            and self.move_on_next_ref_read
        ):
            self.move_on_next_ref_read = False
            self.branch_sha = CONFLICT_SHA
            self.refs[BRANCH] = CONFLICT_SHA
        if method == "POST" and clean_path == "pulls":
            result = super().request(method, path, payload, missing_ok=missing_ok)
            if self.stale_created_pr_view:
                self.stale_pr = deepcopy(cast(dict[str, Any], result))
                self.stale_pr["head"]["sha"] = BRANCH_SHA
                self.stale_reads = None
            if self.stale_create_response:
                stale = deepcopy(cast(dict[str, Any], result))
                stale["head"]["sha"] = BRANCH_SHA
                return stale
            return result
        if method == "POST" and clean_path == "git/refs":
            result = super().request(method, path, payload, missing_ok=missing_ok)
            self.branch_was_published = True
            self.published_ref_reads = 0
            return result
        if (
            method == "GET"
            and path.startswith("pulls?")
            and self.stale_pr is not None
            and self.stale_reads != 0
        ):
            self.events.append((method, path, payload))
            if self.stale_reads is not None:
                self.stale_reads -= 1
            if self.concurrent_ref_change:
                self.concurrent_ref_change = False
                self.branch_sha = CONFLICT_SHA
                self.refs[BRANCH] = CONFLICT_SHA
                self.prs[0]["head"]["sha"] = CONFLICT_SHA
            result = [deepcopy(self.stale_pr)]
            self._after_pr_read()
            return result
        if method == "GET" and path.startswith("pulls?"):
            result = super().request(method, path, payload, missing_ok=missing_ok)
            if self.empty_pr_reads and self.branch_was_published:
                self.empty_pr_reads -= 1
                self._after_pr_read()
                return []
            if self.replacement_number and self.branch_was_published:
                replacement = deepcopy(cast(list[dict[str, Any]], result)[0])
                replacement["number"] = 18
                self._after_pr_read()
                return [replacement]
            self._after_pr_read()
            return result
        if method == "PATCH" and clean_path == f"git/refs/heads/{BRANCH}":
            self.stale_pr = deepcopy(self.prs[0]) if self.prs else None
            self.pr_reads_after_ref_update = 0
            self.branch_was_published = True
            self.published_ref_reads = 0
            result = super().request(method, path, payload, missing_ok=missing_ok)
            if self.identity_change == "creator":
                self.prs[0]["user"]["login"] = "maintainer"
            if self.identity_change == "repository":
                self.prs[0]["head"]["repo"]["full_name"] = "other/repository"
            if self.identity_change == "branch":
                self.prs[0]["head"]["ref"] = "other-branch"
            if self.identity_change == "base":
                self.prs[0]["base"]["ref"] = "main"
            return result
        return super().request(method, path, payload, missing_ok=missing_ok)

    def _after_pr_read(self) -> None:
        self.pr_reads_after_ref_update += 1
        if self.move_ref_after_pr_read is None or (
            self.move_ref_after_pr_read == 1 and not self.branch_was_published
        ):
            return
        if self.pr_reads_after_ref_update == self.move_ref_after_pr_read:
            self.move_on_next_ref_read = True


@pytest.fixture
def upgrade_repo(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "devel")
    _git(repo, "config", "user.name", "Upgrade consistency test")
    _git(repo, "config", "user.email", "upgrade@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    for path, content in _contents("2026.11.3").items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "baseline")
    base_sha = _git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    return repo, base_sha


def _published_scenario(
    upgrade_repo: tuple[Any, str],
) -> tuple[Any, str, LaggingPullRequestAPI]:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = LaggingPullRequestAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")
    return repo, base_sha, api


def test_publisher_retries_stale_pr_head_until_ref_and_pr_converge(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.stale_reads = 2

    url = _publish(repo, base_sha, api, "2026.11.5")

    assert url is not None and url.endswith("/pull/17")
    assert api.stale_pr is not None
    assert api.refs[BRANCH] == api.prs[0]["head"]["sha"]
    assert api.prs[0]["head"]["sha"] != api.stale_pr["head"]["sha"]
    events = api.events
    ref_update = events.index(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")[0])
    metadata_update = events.index(_calls(api, "PATCH", "pulls/17")[0])
    between = events[ref_update + 1 : metadata_update]
    assert (
        sum(
            method == "GET" and path.startswith("pulls?") for method, path, _ in between
        )
        >= 3
    )
    assert (
        sum(
            method == "GET" and path == f"git/ref/heads/{BRANCH}"
            for method, path, _ in between
        )
        >= 2
    )
    final_ref_read = events.index(
        ("GET", f"git/ref/heads/{BRANCH}", None),
        ref_update + 1,
    )
    assert final_ref_read < metadata_update
    assert events[metadata_update - 1][0:2] == (
        "GET",
        f"git/ref/heads/{BRANCH}",
    )
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")) == 1
    assert len(_calls(api, "PATCH", "pulls/17")) == 1
    assert api.prs[0]["title"] == _pr_title("2026.11.5")
    assert api.prs[0]["body"] == upgrade_pr_body("2026.11.5", source_sha=base_sha)


def test_new_pr_with_stale_create_response_is_verified_from_converged_read(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = LaggingPullRequestAPI(base_sha)
    api.stale_create_response = True

    url = _publish(repo, base_sha, api)

    assert url is not None and url.endswith("/pull/17")
    assert api.refs[BRANCH] == api.prs[0]["head"]["sha"]
    assert api.prs[0]["head"]["sha"] != BRANCH_SHA
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "POST", "pulls")) == 1
    assert "prepared pending its ordinary CI checks" in api.prs[0]["body"]


def test_created_pr_timeout_reports_partial_create_and_rerun_reuses_it(
    upgrade_repo: tuple[Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = LaggingPullRequestAPI(base_sha)
    api.stale_created_pr_view = True
    clock = [0.0]
    monkeypatch.setattr(remote, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(
        remote,
        "_sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )

    with pytest.raises(
        PublicationError,
        match=r"upgrade PR #17 was created, but post-creation verification failed.*head did not converge",
    ) as failure:
        _publish(repo, base_sha, api, "2026.11.4")

    assert "metadata was not changed" not in str(failure.value)
    created_sha = api.refs[BRANCH]
    created_title = _pr_title("2026.11.4")
    created_body = upgrade_pr_body("2026.11.4", source_sha=base_sha)
    assert api.prs[0]["title"] == created_title
    assert api.prs[0]["body"] == created_body
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "POST", "git/refs")) == 1
    assert len(_calls(api, "POST", "pulls")) == 1

    api.stale_reads = 0
    url = _publish(repo, base_sha, api, "2026.11.4")

    assert url is not None and url.endswith("/pull/17")
    assert api.refs[BRANCH] == created_sha
    assert len(api.prs) == 1
    assert api.prs[0]["title"] == created_title
    assert api.prs[0]["body"] == created_body
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "POST", "git/refs")) == 1
    assert len(_calls(api, "POST", "pulls")) == 1
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_ref_movement_after_publication_read_prevents_pr_creation(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = LaggingPullRequestAPI(base_sha)
    api.move_ref_after_published_ref_read = True

    with pytest.raises(
        PublicationError, match="refusing PR creation POST.*before PR creation POST"
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert api.refs[BRANCH] == CONFLICT_SHA
    assert _calls(api, "POST", "git/commits")
    assert len(_calls(api, "POST", "git/refs")) == 1
    assert _calls(api, "POST", "pulls") == []


def test_temporary_empty_pr_list_rechecks_branch_then_recovers(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.empty_pr_reads = 1

    url = _publish(repo, base_sha, api, "2026.11.5")

    assert url is not None and url.endswith("/pull/17")
    assert api.refs[BRANCH] == api.prs[0]["head"]["sha"]
    ref_update = api.events.index(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")[0])
    after_update = api.events[ref_update + 1 :]
    empty_list = next(
        index
        for index, event in enumerate(after_update)
        if event[0] == "GET" and event[1].startswith("pulls?")
    )
    assert after_update[empty_list + 1][0:2] == (
        "GET",
        f"git/ref/heads/{BRANCH}",
    )


def test_publisher_stops_after_bounded_pr_head_timeout(
    upgrade_repo: tuple[Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.stale_reads = None
    clock = [0.0]
    monkeypatch.setattr(remote, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(
        remote,
        "_sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )

    with pytest.raises(PublicationError, match="head did not converge.*5s"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert clock[0] == remote.PR_HEAD_READ_TIMEOUT_SECONDS
    assert api.stale_pr is not None
    assert api.refs[BRANCH] != api.stale_pr["head"]["sha"]
    assert api.prs[0]["head"]["sha"] == api.refs[BRANCH]
    assert _calls(api, "POST", "git/commits")
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}")
    assert _calls(api, "PATCH", "pulls/17") == []


def test_timeout_partial_publication_recovers_without_an_extra_commit(
    upgrade_repo: tuple[Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.stale_reads = None
    api.prs[0]["title"] = "legacy title: tests passed"
    api.prs[0]["body"] = "Legacy metadata claims all tests passed."
    clock = [0.0]
    monkeypatch.setattr(remote, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(
        remote,
        "_sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )

    with pytest.raises(PublicationError, match="head did not converge"):
        _publish(repo, base_sha, api, "2026.11.5")
    published_sha = api.refs[BRANCH]
    assert api.prs[0]["head"]["sha"] == published_sha
    assert api.refs[BRANCH] == published_sha
    assert api.prs[0]["head"]["sha"] == published_sha
    assert api.prs[0]["title"] == "legacy title: tests passed"
    assert api.prs[0]["body"] == "Legacy metadata claims all tests passed."
    api.stale_reads = 2
    url = _publish(repo, base_sha, api, "2026.11.5")
    assert url is not None and url.endswith("/pull/17")
    assert api.prs[0]["title"] == _pr_title("2026.11.5")
    assert api.prs[0]["body"] == upgrade_pr_body("2026.11.5", source_sha=base_sha)
    assert "Legacy metadata" not in api.prs[0]["body"]
    assert "2026.11.5" in api.prs[0]["title"]
    assert base_sha in api.prs[0]["body"]
    assert "prepared pending its ordinary CI checks" in api.prs[0]["body"]
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert _calls(api, "POST", "pulls") == []
    assert len(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")) == 1
    assert len(_calls(api, "PATCH", "pulls/17")) == 1


@pytest.mark.parametrize(
    "identity_change", ["creator", "repository", "branch", "base", "number"]
)
def test_publisher_does_not_retry_or_update_pr_with_wrong_identity(
    upgrade_repo: tuple[Any, str], identity_change: str
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    if identity_change == "number":
        api.replacement_number = True
    else:
        api.identity_change = identity_change

    with pytest.raises(PublicationError, match="mismatch|number changed"):
        _publish(repo, base_sha, api, "2026.11.5")

    ref_update = _calls(api, "PATCH", f"git/refs/heads/{BRANCH}")[0]
    update_index = api.events.index(ref_update)
    post_update_reads = [
        event
        for event in api.events[update_index + 1 :]
        if event[0] == "GET" and event[1].startswith("pulls?")
    ]
    assert len(post_update_reads) == 1
    assert _calls(api, "PATCH", "pulls/17") == []


def test_publisher_rechecks_ref_after_pr_head_converges(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.stale_reads = 1
    api.concurrent_ref_change = True

    with pytest.raises(
        PublicationError, match="branch changed during PR #17 reconciliation"
    ):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.refs[BRANCH] == CONFLICT_SHA
    assert api.prs[0]["head"]["sha"] == CONFLICT_SHA
    assert _calls(api, "PATCH", "pulls/17") == []


def test_publisher_final_ref_guard_blocks_metadata_patch_after_convergence(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    api.move_ref_after_pr_read = 1

    with pytest.raises(PublicationError, match="before PR metadata PATCH"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.refs[BRANCH] == CONFLICT_SHA
    assert api.prs[0]["head"]["sha"] != CONFLICT_SHA
    assert _calls(api, "PATCH", "pulls/17") == []


def test_metadata_repair_final_ref_guard_blocks_patch(
    upgrade_repo: tuple[Any, str],
) -> None:
    repo, base_sha, api = _published_scenario(upgrade_repo)
    _write_upgrade(repo, "2026.11.4")
    api.prs[0]["title"] = "legacy title"
    api.prs[0]["body"] = "legacy body"
    # The publisher now performs one extra read to discover versioned proposals.
    api.move_ref_after_pr_read = 5

    with pytest.raises(
        PublicationError,
        match="metadata was not edited.*before PR metadata PATCH",
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert api.refs[BRANCH] == CONFLICT_SHA
    assert api.prs[0]["head"]["sha"] != CONFLICT_SHA
    assert api.prs[0]["title"] == "legacy title"
    assert api.prs[0]["body"] == "legacy body"
    assert _calls(api, "PATCH", "pulls/17") == []
