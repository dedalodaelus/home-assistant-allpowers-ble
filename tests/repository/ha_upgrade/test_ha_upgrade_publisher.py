"""Behavioral tests for verified GitHub App HA upgrade publication."""

from __future__ import annotations

import base64
import hashlib
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from scripts.ha_upgrade.publisher import (
    BRANCH,
    UPGRADE_MANIFESTS,
    PublicationError,
    _pr_body,
    publish_upgrade,
)
from scripts.repository.ha_upgrade.support_baseline import (
    CANDIDATE_REQUIREMENTS,
    DEVELOPMENT_DOC,
    HACS_CONFIG,
    README_EN,
    README_ES,
    SUPPORT_PATHS,
    USER_GUIDE_EN,
    USER_GUIDE_ES,
    COMPATIBILITY_DOC,
    synchronize_support_texts,
)

REPOSITORY = "dedalodaelus/home-assistant-allpowers-ble"
OWNER = "dedalodaelus"
APP_SLUG = "allpowers-upgrade-bot"
BOT = f"{APP_SLUG}[bot]"
BASE_SHA_PLACEHOLDER = "1" * 40
BASE_TREE = "2" * 40
BRANCH_SHA = "3" * 40
BRANCH_TREE = "4" * 40
NEW_COMMIT_SHA = "5" * 40
NEW_TREE_SHA = "6" * 40
CONFLICT_SHA = "7" * 40
EXTRA_BLOB_SHA = "8" * 40
MERGED_TREE_SHA = "9" * 40


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, text=True, capture_output=True
    )
    return result.stdout.strip()


def _contents(version: str) -> dict[str, bytes]:
    support = synchronize_support_texts(
        {
            CANDIDATE_REQUIREMENTS: (
                "# Advisory only; requirements_test.txt remains the selected HA baseline.\n"
                "homeassistant==2026.11.3\n"
            ),
            HACS_CONFIG: '{"name": "ALLPOWERS BLE", "homeassistant": "2026.11.3", "zip_release": true, "filename": "allpowers_ble.zip"}\n',
            README_EN: (
                "<!-- BEGIN HA BASELINE BADGE (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old badge\n<!-- END HA BASELINE BADGE -->\n\n"
                "<!-- BEGIN HA SUPPORT POLICY (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old support\n<!-- END HA SUPPORT POLICY -->\n"
            ),
            README_ES: (
                "<!-- BEGIN HA BASELINE BADGE (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old badge\n<!-- END HA BASELINE BADGE -->\n\n"
                "<!-- BEGIN HA SUPPORT POLICY (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old support\n<!-- END HA SUPPORT POLICY -->\n"
            ),
            DEVELOPMENT_DOC: (
                "intro\n<!-- BEGIN SELECTED HA BASELINE (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old baseline\n<!-- END SELECTED HA BASELINE -->\nending\n"
            ),
            USER_GUIDE_EN: (
                "## Requirements\n<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old policy\n<!-- END HA SUPPORT BASELINE -->\n"
            ),
            USER_GUIDE_ES: (
                "## Requisitos\n<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old policy\n<!-- END HA SUPPORT BASELINE -->\n"
            ),
            COMPATIBILITY_DOC: (
                "## Home Assistant version\n<!-- BEGIN HA VERSION POLICY (managed by scripts/sync_ha_test_deps.py) -->\n"
                "old policy\n<!-- END HA VERSION POLICY -->\n"
            ),
        },
        "2026.11.3",
    )
    support = synchronize_support_texts(support, version)
    return {
        "requirements_test.txt": (
            "# BEGIN HA TEST STACK (managed by scripts/sync_ha_test_deps.py)\n"
            f"homeassistant=={version}\npytest-homeassistant[bluetooth]=={version}\n"
            "# END HA TEST STACK\n\n"
            "# Independent tools remain outside the selected HA baseline.\n"
            "ruff==0.17.6\n"
        ).encode(),
        **{path: text.encode() for path, text in support.items()},
    }


@pytest.fixture
def upgrade_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "devel")
    _git(repo, "config", "user.name", "Upgrade test")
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


class FakeGitHubAPI:
    """Stateful fake at the exact GitHub REST boundary used by the publisher."""

    def __init__(self, base_sha: str, *, verified: bool = True) -> None:
        self.base_sha = base_sha
        self.verified = verified
        self.events: list[tuple[str, str, Any]] = []
        self.base_contents = _contents("2026.11.3")
        self.blobs: dict[str, bytes] = {}
        base_entries = {
            path: self._entry(content) for path, content in self.base_contents.items()
        }
        self.blobs.update(
            {
                entry["sha"]: self.base_contents[path]
                for path, entry in base_entries.items()
            }
        )
        self.trees: dict[str, dict[str, dict[str, str]]] = {BASE_TREE: base_entries}
        self.base_tree_sha = BASE_TREE
        self.refs = {"devel": base_sha}
        self.branch_sha: str | None = None
        self.prs: list[dict[str, Any]] = []
        self.commits: dict[str, Any] = {
            base_sha: {"sha": base_sha, "tree": {"sha": BASE_TREE}}
        }
        self.created_commit_payload: dict[str, Any] | None = None
        self.created_trees: dict[str, str] = {}
        self.created_commits: dict[tuple[str, str, str], str] = {}
        self.next_pr_number = 17
        self.on_create_commit: str | None = None
        self.history_count = 1
        self.branch_verified = True
        self.fail_next_pr_patch = False
        self.add_unexpected_tree_path = False
        self.ancestors = {base_sha}

    def advance_devel(
        self, tested_sha: str, version: str, *, readme: str = "baseline\n"
    ) -> None:
        """Install a later devel commit containing a merged upgrade."""
        entries = dict(self.trees[self.base_tree_sha])
        merged_contents = _contents(version)
        for path, content in merged_contents.items():
            entry = self._entry(content)
            self.blobs[entry["sha"]] = content
            entries[path] = entry
        readme_bytes = _contents(version)[README_EN]
        if readme != "baseline\n":
            readme_bytes += b"\n" + readme.encode()
        self.blobs[self._entry(readme_bytes)["sha"]] = readme_bytes
        entries["README.md"] = self._entry(readme_bytes)
        self.trees[MERGED_TREE_SHA] = entries
        self.commits[tested_sha] = {"sha": tested_sha, "tree": {"sha": MERGED_TREE_SHA}}
        self.ancestors.add(tested_sha)
        self.base_sha = tested_sha
        self.base_tree_sha = MERGED_TREE_SHA
        self.refs["devel"] = tested_sha

    @staticmethod
    def _entry(content: bytes) -> dict[str, str]:
        sha = hashlib.sha1(
            b"blob " + str(len(content)).encode() + b"\0" + content
        ).hexdigest()
        return {"mode": "100644", "type": "blob", "sha": sha}

    def _tree_response(self, sha: str) -> dict[str, object]:
        leaves = self.trees[sha]
        directories = {
            "/".join(path.split("/")[:depth])
            for path in leaves
            for depth in range(1, len(path.split("/")))
        }

        def subtree_sha(prefix: str) -> str:
            children: dict[str, dict[str, str]] = {}
            for path, entry in leaves.items():
                if not path.startswith(prefix + "/"):
                    continue
                relative = path[len(prefix) + 1 :]
                name, separator, _ = relative.partition("/")
                if separator:
                    children[name] = {
                        "mode": "040000",
                        "type": "tree",
                        "sha": subtree_sha(f"{prefix}/{name}"),
                    }
                else:
                    children[name] = entry
            raw = b"".join(
                f"{entry['mode']} {name}\0".encode() + bytes.fromhex(entry["sha"])
                for name, entry in sorted(
                    children.items(),
                    key=lambda item: (
                        item[0] + ("/" if item[1]["type"] == "tree" else "")
                    ),
                )
            )
            return hashlib.sha1(
                b"tree " + str(len(raw)).encode() + b"\0" + raw
            ).hexdigest()

        entries = [{"path": path, **entry} for path, entry in sorted(leaves.items())]
        entries.extend(
            {
                "path": path,
                "mode": "040000",
                "type": "tree",
                "sha": subtree_sha(path),
            }
            for path in sorted(directories)
        )
        return {
            "sha": sha,
            "truncated": False,
            "tree": sorted(entries, key=lambda entry: entry["path"]),
        }

    def _branch_pr(self, sha: str, *, base: str = "devel") -> dict[str, Any]:
        return {
            "number": 17,
            "html_url": "https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/17",
            "head": {
                "ref": BRANCH,
                "sha": sha,
                "user": {"login": OWNER},
                "repo": {"full_name": REPOSITORY},
            },
            "base": {"ref": base, "repo": {"full_name": REPOSITORY}},
            "user": {"login": BOT},
        }

    def install_existing_branch(
        self,
        version: str = "2026.11.4",
        *,
        with_pr: bool = True,
        base: str = "devel",
        head_repo: str = REPOSITORY,
        creator: str = BOT,
        head_sha: str = BRANCH_SHA,
    ) -> None:
        old_contents = _contents(version)
        old_entries = dict(self.trees[BASE_TREE])
        for path, content in old_contents.items():
            blob_sha = self._entry(content)["sha"]
            self.blobs[blob_sha] = content
            old_entries[path] = {"mode": "100644", "type": "blob", "sha": blob_sha}
        self.trees[BRANCH_TREE] = old_entries
        self.branch_sha = BRANCH_SHA
        self.refs[BRANCH] = BRANCH_SHA
        self.commits[BRANCH_SHA] = {
            "sha": BRANCH_SHA,
            "author": {"login": APP_SLUG + "[bot]"},
            "parents": [{"sha": self.base_sha}],
            "commit": {
                "message": f"build: coordinate Home Assistant {version} test stack",
                "verification": {"verified": self.branch_verified},
                "tree": {"sha": BRANCH_TREE},
            },
        }
        if with_pr:
            pr = self._branch_pr(head_sha, base=base)
            pr["head"]["repo"]["full_name"] = head_repo
            pr["user"]["login"] = creator
            pr["title"] = f"build: coordinate Home Assistant {version} test stack"
            pr["body"] = _pr_body(version, source_sha=self.base_sha)
            self.prs = [pr]

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        self.events.append((method, path, payload))
        payload_data = cast(dict[str, Any], payload)
        clean_path = path.split("?", 1)[0]
        if method == "GET" and clean_path == "git/ref/heads/devel":
            return {"object": {"sha": self.refs["devel"], "type": "commit"}}
        if method == "GET" and clean_path == f"git/ref/heads/{BRANCH}":
            if self.branch_sha is None:
                if missing_ok:
                    return None
                raise AssertionError("unexpected missing branch")
            return {"object": {"sha": self.branch_sha, "type": "commit"}}
        if method == "GET" and clean_path.startswith("git/commits/"):
            sha = clean_path.rsplit("/", 1)[1]
            if sha in self.commits:
                if "commit" not in self.commits[sha]:
                    return self.commits[sha]
                return {
                    "sha": sha,
                    "tree": self.commits[sha]["commit"]["tree"],
                    "parents": self.commits[sha]["commit"]["parents"],
                    "message": self.commits[sha]["commit"]["message"],
                }
        if method == "GET" and clean_path.startswith("commits/"):
            return self.commits[clean_path.rsplit("/", 1)[1]]
        if method == "GET" and clean_path.startswith("git/trees/"):
            return self._tree_response(clean_path.rsplit("/", 1)[1])
        if method == "GET" and clean_path.startswith("git/blobs/"):
            sha = clean_path.rsplit("/", 1)[1]
            return {
                "encoding": "base64",
                "content": base64.b64encode(self.blobs[sha]).decode(),
            }
        if method == "GET" and clean_path.startswith("compare/"):
            parent, head = clean_path.removeprefix("compare/").split("...")
            if head == self.base_sha and parent in self.ancestors:
                return {"status": "ahead"}
            if head == self.branch_sha:
                branch_commit = self.commits[head]
                branch_tree_sha = branch_commit["commit"]["tree"]["sha"]
                parent_sha = branch_commit["parents"][0]["sha"]
                parent_tree_sha = self.commits[parent_sha]["tree"]["sha"]
                branch_entries = self.trees[branch_tree_sha]
                base_entries = self.trees[parent_tree_sha]
                changed = [
                    {"filename": path}
                    for path in UPGRADE_MANIFESTS
                    if branch_entries.get(path) != base_entries.get(path)
                ]
                return {
                    "status": "ahead",
                    "total_commits": self.history_count,
                    "files": changed,
                }
            raise AssertionError(f"unexpected comparison {parent}...{head}")
        if method == "GET" and path.startswith("pulls?"):
            return self.prs
        if method == "POST" and path == "git/blobs":
            assert payload is not None and payload_data["encoding"] == "base64"
            content = base64.b64decode(str(payload_data["content"]))
            sha = self._entry(content)["sha"]
            self.blobs[sha] = content
            return {"sha": sha}
        if method == "POST" and path == "git/trees":
            assert (
                payload is not None and payload_data["base_tree"] == self.base_tree_sha
            )
            entries = dict(self.trees[self.base_tree_sha])
            for entry in payload_data["tree"]:
                entries[entry["path"]] = {
                    key: entry[key] for key in ("mode", "type", "sha")
                }
            if self.add_unexpected_tree_path:
                entries["unexpected.txt"] = {
                    "mode": "100644",
                    "type": "blob",
                    "sha": EXTRA_BLOB_SHA,
                }
            if entries == self.trees.get(BRANCH_TREE):
                tree_sha = BRANCH_TREE
            else:
                signature = hashlib.sha1(
                    repr(
                        tuple(
                            sorted(
                                (path, tuple(sorted(entry.items())))
                                for path, entry in entries.items()
                            )
                        )
                    ).encode()
                ).hexdigest()
                existing_tree_sha = self.created_trees.get(signature)
                if existing_tree_sha is None:
                    tree_sha = (
                        NEW_TREE_SHA
                        if not self.created_trees
                        else hashlib.sha1(signature.encode()).hexdigest()
                    )
                    self.created_trees[signature] = tree_sha
                else:
                    tree_sha = existing_tree_sha
                assert tree_sha not in self.trees or self.trees[tree_sha] == entries
                self.trees[tree_sha] = entries
            return {"sha": tree_sha}
        if method == "POST" and path == "git/commits":
            assert payload is not None
            self.created_commit_payload = payload_data
            tree_sha = str(payload_data["tree"])
            parent_sha = str(payload_data["parents"][0])
            message = str(payload_data["message"])
            commit_key = (tree_sha, parent_sha, message)
            commit_sha = self.created_commits.get(commit_key)
            if commit_sha is None:
                commit_sha = (
                    NEW_COMMIT_SHA
                    if not self.created_commits
                    else hashlib.sha1(repr(commit_key).encode()).hexdigest()
                )
                self.created_commits[commit_key] = commit_sha
            assert (
                commit_sha not in self.commits
                or self.commits[commit_sha]["commit"]["tree"]["sha"] == tree_sha
            )
            if self.on_create_commit == "move-base":
                self.refs["devel"] = CONFLICT_SHA
            if self.on_create_commit == "move-branch":
                self.branch_sha = CONFLICT_SHA
                self.refs[BRANCH] = CONFLICT_SHA
            self.commits[commit_sha] = {
                "sha": commit_sha,
                "commit": {
                    "message": message,
                    "verification": {"verified": self.verified},
                    "tree": {"sha": tree_sha},
                    "parents": [{"sha": parent_sha}],
                },
            }
            return {
                "sha": commit_sha,
                "tree": {"sha": tree_sha},
                "parents": [{"sha": parent_sha}],
                "verification": {"verified": self.verified},
            }
        if method == "POST" and path == "git/refs":
            assert payload is not None and payload_data["ref"] == f"refs/heads/{BRANCH}"
            self.branch_sha = str(payload_data["sha"])
            self.refs[BRANCH] = self.branch_sha
            self._remember_created_commit(self.branch_sha)
            return {"ref": payload_data["ref"], "object": {"sha": self.branch_sha}}
        if method == "PATCH" and path == f"git/refs/heads/{BRANCH}":
            assert payload is not None and payload_data["force"] is True
            self.branch_sha = str(payload_data["sha"])
            self.refs[BRANCH] = self.branch_sha
            self._remember_created_commit(self.branch_sha)
            if self.prs:
                self.prs[0]["head"]["sha"] = self.branch_sha
            return {"object": {"sha": self.branch_sha}}
        if method == "DELETE" and clean_path == f"git/refs/heads/{BRANCH}":
            self.branch_sha = None
            self.refs.pop(BRANCH, None)
            return {}
        if method == "POST" and path == "pulls":
            assert payload is not None
            pr = self._branch_pr(self.branch_sha or "", base=str(payload_data["base"]))
            pr["number"] = self.next_pr_number
            pr["html_url"] = (
                f"https://github.com/{REPOSITORY}/pull/{self.next_pr_number}"
            )
            self.next_pr_number += 1
            pr["title"] = payload_data["title"]
            pr["body"] = payload_data["body"]
            self.prs = [pr]
            return pr
        if method == "PATCH" and path.startswith("pulls/"):
            assert payload is not None and self.prs
            if self.fail_next_pr_patch:
                self.fail_next_pr_patch = False
                raise PublicationError("simulated PR metadata update failure")
            self.prs[0].update(payload_data)
            return self.prs[0]
        raise AssertionError(f"unexpected GitHub API call: {method} {path}")

    def _remember_created_commit(self, sha: str) -> None:
        if self.created_commit_payload is None:
            return
        payload = self.created_commit_payload
        self.commits[sha] = {
            "sha": sha,
            "author": {"login": BOT},
            "parents": [{"sha": payload["parents"][0]}],
            "commit": {
                "message": payload["message"],
                "verification": {"verified": self.verified},
                "tree": {"sha": payload["tree"]},
            },
        }


def _publish(
    repo: Path, base_sha: str, api: FakeGitHubAPI, version: str = "2026.11.4"
) -> str | None:
    assert Path.cwd() == repo
    return publish_upgrade(
        version, base_sha, REPOSITORY, "installation-token", APP_SLUG, api=api
    )


def _write_upgrade(repo: Path, version: str) -> None:
    current_support = {
        path: (repo / path).read_text(encoding="utf-8") for path in SUPPORT_PATHS
    }
    support = synchronize_support_texts(current_support, version)
    generated = _contents(version)
    generated.update({path: content.encode() for path, content in support.items()})
    for path, content in generated.items():
        (repo / path).write_bytes(content)


def _append_unmanaged_readme(repo: Path, readme: str) -> None:
    if readme == "baseline\n":
        return
    path = repo / README_EN
    path.write_text(
        path.read_text(encoding="utf-8") + "\n" + readme,
        encoding="utf-8",
    )


def _calls(api: FakeGitHubAPI, method: str, path: str) -> list[tuple[str, str, Any]]:
    return [
        event
        for event in api.events
        if event[0] == method and event[1].split("?", 1)[0] == path
    ]


def test_valid_verified_commit_creates_only_intended_branch_and_devel_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)

    url = _publish(repo, base_sha, api)

    assert url == "https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/17"
    commit_call = _calls(api, "POST", "git/commits")[0]
    payload = commit_call[2]
    assert payload == {
        "message": "build: coordinate Home Assistant 2026.11.4 test stack",
        "tree": NEW_TREE_SHA,
        "parents": [base_sha],
    }
    assert set(payload) == {"message", "tree", "parents"}
    tree_call = _calls(api, "POST", "git/trees")[0][2]
    assert tree_call["base_tree"] == BASE_TREE
    assert {entry["path"] for entry in tree_call["tree"]} == set(UPGRADE_MANIFESTS) - {
        HACS_CONFIG
    }
    blobs = {
        entry["path"]: base64.b64decode(blob_call[2]["content"])
        for entry, blob_call in zip(
            tree_call["tree"], _calls(api, "POST", "git/blobs"), strict=True
        )
    }
    expected_blobs = _contents("2026.11.4")
    expected_blobs.pop(HACS_CONFIG)
    assert blobs == expected_blobs
    base_tree = cast(dict[str, Any], api._tree_response(BASE_TREE))["tree"]
    new_tree = cast(dict[str, Any], api._tree_response(NEW_TREE_SHA))["tree"]
    base_directories = {
        entry["path"]: entry["sha"] for entry in base_tree if entry["type"] == "tree"
    }
    published_directories = {
        entry["path"]: entry["sha"] for entry in new_tree if entry["type"] == "tree"
    }
    assert set(published_directories) == {
        "docs",
        "requirements",
        "requirements/ha-candidate",
    }
    assert all(
        published_directories[path] != base_directories[path]
        for path in published_directories
    )
    writes = [
        event
        for event in api.events
        if event[0] in {"POST", "PATCH"} and event[1].startswith(("git/refs", "pulls"))
    ]
    assert [event[1] for event in writes] == ["git/refs", "pulls"]
    assert api.events.index(commit_call) < api.events.index(writes[0])
    assert api.refs[BRANCH] == NEW_COMMIT_SHA
    created_pr = _calls(api, "POST", "pulls")[0][2]
    assert created_pr["head"] == BRANCH
    assert created_pr["base"] == "devel"
    assert created_pr["body"] == _pr_body("2026.11.4", source_sha=base_sha)
    assert base_sha in created_pr["body"]
    assert "prepared pending its ordinary CI checks" in created_pr["body"]
    assert api.prs[0]["user"]["login"] == BOT
    assert api.prs[0]["head"]["user"]["login"] == OWNER

    rerun_url = _publish(repo, base_sha, api, "2026.11.4")

    assert rerun_url == url
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "POST", "pulls")) == 1
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_unverified_commit_never_publishes_ref_or_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha, verified=False)

    with pytest.raises(PublicationError, match="did not verify"):
        _publish(repo, base_sha, api)

    assert _calls(api, "POST", "git/refs") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "POST", "pulls") == []
    assert _calls(api, "PATCH", "pulls/17") == []


@pytest.mark.parametrize("movement", ["move-base", "move-branch"])
def test_concurrent_base_or_branch_change_refuses_publication(
    upgrade_repo: tuple[Path, str], movement: str
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    if movement == "move-branch":
        api.install_existing_branch(version="2026.11.4")
    api.on_create_commit = movement

    with pytest.raises(PublicationError, match="moved|concurrently"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert _calls(api, "POST", "git/refs") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "POST", "pulls") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_stale_devel_at_start_aborts_before_creating_commit(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.refs["devel"] = CONFLICT_SHA

    with pytest.raises(PublicationError, match="moved after preparation"):
        _publish(repo, base_sha, api)

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/refs") == []


@pytest.mark.parametrize(
    ("base", "head_repo", "creator", "head_sha"),
    [
        ("main", REPOSITORY, BOT, BRANCH_SHA),
        ("devel", "another-owner/repo", BOT, BRANCH_SHA),
        ("devel", REPOSITORY, "someone-else", BRANCH_SHA),
        ("devel", REPOSITORY, BOT, CONFLICT_SHA),
    ],
)
def test_wrong_pr_identity_or_target_refuses_branch_update(
    upgrade_repo: tuple[Path, str],
    base: str,
    head_repo: str,
    creator: str,
    head_sha: str,
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(
        base=base, head_repo=head_repo, creator=creator, head_sha=head_sha
    )

    with pytest.raises(PublicationError, match="mismatch|did not converge"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_valid_bot_pr_is_updated_without_duplicate_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()

    url = _publish(repo, base_sha, api, "2026.11.5")

    assert url is not None
    assert url.endswith("/pull/17")
    assert _calls(api, "POST", "git/refs") == []
    assert len(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")) == 1
    assert _calls(api, "POST", "pulls") == []
    assert len(_calls(api, "PATCH", "pulls/17")) == 1


def test_retry_repairs_pr_metadata_after_branch_update_succeeded(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")
    api.fail_next_pr_patch = True

    with pytest.raises(PublicationError, match="metadata update failure"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert api.refs[BRANCH] == NEW_COMMIT_SHA
    assert api.prs[0]["head"]["sha"] == NEW_COMMIT_SHA
    assert api.prs[0]["title"].endswith("2026.11.4 test stack")

    url = _publish(repo, base_sha, api, "2026.11.5")

    assert url is not None and url.endswith("/pull/17")
    assert (
        api.prs[0]["title"] == "build: coordinate Home Assistant 2026.11.5 test stack"
    )
    assert api.prs[0]["body"] == _pr_body("2026.11.5", source_sha=base_sha)
    assert len(_calls(api, "POST", "git/commits")) == 1
    assert len(_calls(api, "PATCH", "pulls/17")) == 2


def test_existing_branch_with_unexpected_history_is_refused(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.5")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()
    api.history_count = 2

    with pytest.raises(PublicationError, match="unexpected commit history"):
        _publish(repo, base_sha, api, "2026.11.5")

    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_unverified_existing_branch_is_refused_before_any_mutation(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    api = FakeGitHubAPI(base_sha)
    api.branch_verified = False
    api.install_existing_branch()

    with pytest.raises(PublicationError, match="unverified commit"):
        _publish(repo, base_sha, api, "2026.11.3")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_branch_with_unapproved_leaf_is_refused(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()
    api.trees[BRANCH_TREE]["unexpected.txt"] = {
        "mode": "100644",
        "type": "blob",
        "sha": EXTRA_BLOB_SHA,
    }

    with pytest.raises(PublicationError, match="changed unexpected files"):
        _publish(repo, base_sha, api, "2026.11.3")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_branch_with_stale_support_document_is_refused(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()
    stale = b"stale support policy\n"
    stale_entry = api._entry(stale)
    api.blobs[stale_entry["sha"]] = stale
    api.trees[BRANCH_TREE][README_EN] = stale_entry

    with pytest.raises(
        PublicationError,
        match="support files contain changes beyond the selected baseline",
    ):
        _publish(repo, base_sha, api, "2026.11.4")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_existing_branch_manifest_must_remain_a_regular_file(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch()
    api.trees[BRANCH_TREE]["requirements_test.txt"]["mode"] = "120000"

    with pytest.raises(PublicationError, match="regular manifest"):
        _publish(repo, base_sha, api, "2026.11.3")

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []


def test_github_generated_tree_with_unapproved_leaf_is_refused(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.add_unexpected_tree_path = True

    with pytest.raises(PublicationError, match="tree that differs"):
        _publish(repo, base_sha, api)

    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/refs") == []
    assert _calls(api, "POST", "pulls") == []


def test_current_inputs_do_not_create_a_commit_or_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    api = FakeGitHubAPI(base_sha)

    result = _publish(repo, base_sha, api, "2026.11.3")

    assert result is None
    assert _calls(api, "POST", "git/blobs") == []
    assert _calls(api, "POST", "git/trees") == []
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/refs") == []
    assert _calls(api, "POST", "pulls") == []


@pytest.mark.parametrize("readme", ["baseline\n", "independent change\n"])
def test_existing_pr_with_same_tree_is_refreshed_from_current_tested_base(
    upgrade_repo: tuple[Path, str], readme: str
) -> None:
    repo, parent_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    _append_unmanaged_readme(repo, readme)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "advance devel before upgrade refresh")
    tested_sha = _git(repo, "rev-parse", "HEAD")

    api = FakeGitHubAPI(parent_sha)
    api.install_existing_branch(version="2026.11.5")
    api.advance_devel(tested_sha, "2026.11.4", readme=readme)
    _write_upgrade(repo, "2026.11.5")

    url = _publish(repo, tested_sha, api, "2026.11.5")

    assert url is not None and url.endswith("/pull/17")
    commit_payload = _calls(api, "POST", "git/commits")[0][2]
    assert commit_payload["parents"] == [tested_sha]
    expected_tree = BRANCH_TREE if readme == "baseline\n" else NEW_TREE_SHA
    assert commit_payload["tree"] == expected_tree
    assert api.commits[NEW_COMMIT_SHA]["commit"]["verification"]["verified"] is True
    assert api.commits[NEW_COMMIT_SHA]["parents"] == [{"sha": tested_sha}]
    assert api.trees[expected_tree]["requirements_test.txt"] == api._entry(
        _contents("2026.11.5")["requirements_test.txt"]
    )
    assert api.trees[expected_tree]["requirements/ha-candidate/requirements.txt"] == (
        api._entry(_contents("2026.11.5")["requirements/ha-candidate/requirements.txt"])
    )
    expected_readme = _contents("2026.11.5")[README_EN]
    if readme != "baseline\n":
        expected_readme += b"\n" + readme.encode()
    assert api.blobs[api.trees[expected_tree]["README.md"]["sha"]] == expected_readme
    assert api.base_tree_sha == MERGED_TREE_SHA
    assert _calls(api, "POST", "git/trees")[0][2]["base_tree"] == MERGED_TREE_SHA
    assert api.refs[BRANCH] == NEW_COMMIT_SHA
    assert api.prs[0]["number"] == 17
    assert api.prs[0]["head"]["sha"] == NEW_COMMIT_SHA
    assert _calls(api, "POST", "pulls") == []
    assert len(_calls(api, "PATCH", f"git/refs/heads/{BRANCH}")) == 1
    assert len(_calls(api, "PATCH", "pulls/17")) == 1
    assert api.events.index(_calls(api, "POST", "git/commits")[0]) < api.events.index(
        _calls(api, "PATCH", f"git/refs/heads/{BRANCH}")[0]
    )


def test_noop_does_not_return_unrelated_pending_upgrade_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(version="2026.11.4")

    result = _publish(repo, base_sha, api, "2026.11.3")

    assert result is None
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_current_base_noop_does_not_refresh_same_version_pending_pr(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, parent_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    _append_unmanaged_readme(repo, "independent change\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "advance devel to requested version")
    tested_sha = _git(repo, "rev-parse", "HEAD")

    api = FakeGitHubAPI(parent_sha)
    api.install_existing_branch(version="2026.11.4")
    api.prs[0]["title"] = "stale title"
    api.prs[0]["body"] = "stale body"
    api.advance_devel(tested_sha, "2026.11.4", readme="independent change\n")

    result = _publish(repo, tested_sha, api, "2026.11.4")

    assert result is None
    assert api.refs["devel"] == tested_sha
    assert api.refs[BRANCH] == BRANCH_SHA
    assert api.prs[0]["title"] == "stale title"
    assert api.prs[0]["body"] == "stale body"
    assert _calls(api, "POST", "git/blobs") == []
    assert _calls(api, "POST", "git/trees") == []
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/refs") == []
    assert _calls(api, "PATCH", f"git/refs/heads/{BRANCH}") == []
    assert _calls(api, "POST", "pulls") == []
    assert _calls(api, "PATCH", "pulls/17") == []


def test_verified_orphan_branch_recovers_pr_without_redundant_commit(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    api = FakeGitHubAPI(base_sha)
    api.install_existing_branch(with_pr=False)

    url = _publish(repo, base_sha, api, "2026.11.4")

    assert url is not None
    assert url.endswith("/pull/17")
    assert _calls(api, "POST", "git/commits") == []
    assert _calls(api, "POST", "git/refs") == []
    assert len(_calls(api, "POST", "pulls")) == 1


def test_unexpected_worktree_path_fails_before_github_calls(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    _write_upgrade(repo, "2026.11.4")
    (repo / "unexpected.txt").write_text("not allowed\n", encoding="utf-8")
    api = FakeGitHubAPI(base_sha)

    with pytest.raises(PublicationError, match="outside managed baseline"):
        _publish(repo, base_sha, api)

    assert api.events == []


def test_candidate_must_match_requested_version_before_api_calls(
    upgrade_repo: tuple[Path, str],
) -> None:
    repo, base_sha = upgrade_repo
    (repo / "requirements_test.txt").write_bytes(
        _contents("2026.11.4")["requirements_test.txt"]
    )
    api = FakeGitHubAPI(base_sha)

    with pytest.raises(PublicationError, match="candidate manifest"):
        _publish(repo, base_sha, api)

    assert api.events == []
