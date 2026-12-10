"""GitHub REST API primitives used by the coordinated HA upgrade publisher."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol

API_VERSION = "2022-11-28"
USER_AGENT = "allpowers-ble-ha-upgrade"


class PublicationError(RuntimeError):
    """Raised when publication cannot prove the expected repository state."""


class GitHubAPIProtocol(Protocol):
    """Request boundary shared by the REST client and behavior fakes."""

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None: ...


class GitHubAPI:
    """Small JSON-only GitHub REST client with token-safe errors."""

    def __init__(self, repository: str, token: str) -> None:
        self.repository = repository
        self.token = token

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, object] | None = None,
        *,
        missing_ok: bool = False,
    ) -> object | None:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repository}/{path}",
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": USER_AGENT,
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read()
        except urllib.error.HTTPError as error:
            if missing_ok and error.code == 404:
                return None
            raise PublicationError(
                f"GitHub API {method} {path} failed with HTTP {error.code}"
            ) from None
        except (urllib.error.URLError, TimeoutError) as error:
            detail = (
                error.reason if isinstance(error, urllib.error.URLError) else "timeout"
            )
            raise PublicationError(
                f"GitHub API {method} {path} failed: {detail}"
            ) from None
        if not data:
            return {}
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            raise PublicationError(
                f"GitHub API {method} {path} returned invalid JSON"
            ) from None


def _object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PublicationError(f"GitHub returned an invalid {label}")
    return value


def _list(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        raise PublicationError(f"GitHub returned an invalid {label}")
    return value


def _sha(value: object, label: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{40}", value) is None:
        raise PublicationError(f"GitHub returned an invalid {label} SHA")
    return value


def _api_object(
    api: GitHubAPIProtocol,
    method: str,
    path: str,
    payload: dict[str, object] | None = None,
    *,
    missing_ok: bool = False,
) -> dict[str, object] | None:
    value = api.request(method, path, payload, missing_ok=missing_ok)
    if value is None:
        return None
    return _object(value, f"response for {method} {path}")


def _tree(api: GitHubAPIProtocol, sha: str) -> tuple[str, dict[str, dict[str, str]]]:
    response = _api_object(api, "GET", f"git/trees/{sha}?recursive=1")
    assert response is not None
    entries = _list(response.get("tree"), "Git tree")
    if response.get("truncated") is not False:
        raise PublicationError(
            "Git tree was truncated; refusing incomplete manifest validation"
        )
    result: dict[str, dict[str, str]] = {}
    for raw in entries:
        entry = _object(raw, "Git tree entry")
        path = entry.get("path")
        if not isinstance(path, str) or path in result:
            raise PublicationError("Git tree contains an invalid or repeated path")
        result[path] = {
            key: value
            for key in ("mode", "type", "sha")
            if isinstance((value := entry.get(key)), str)
        }
        if set(result[path]) != {"mode", "type", "sha"}:
            raise PublicationError(f"Git tree entry is incomplete: {path}")
    return _sha(response.get("sha"), "tree"), result


def _leaf_entries(
    entries: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Return files and gitlinks, excluding derived recursive directory SHAs."""
    return {
        path: entry for path, entry in entries.items() if entry.get("type") != "tree"
    }


def _blob_text(api: GitHubAPIProtocol, sha: str) -> str:
    blob = _api_object(api, "GET", f"git/blobs/{sha}")
    assert blob is not None
    content = blob.get("content")
    if blob.get("encoding") != "base64" or not isinstance(content, str):
        raise PublicationError("GitHub returned an invalid manifest blob")
    try:
        return base64.b64decode(content, validate=False).decode("utf-8")
    except ValueError, UnicodeDecodeError:
        raise PublicationError(
            "automation branch contains a malformed manifest"
        ) from None


def _pull_request(
    api: GitHubAPIProtocol, owner: str, branch: str
) -> list[dict[str, object]]:
    query = urllib.parse.urlencode(
        {"state": "open", "head": f"{owner}:{branch}", "per_page": "100"}
    )
    response = _list(api.request("GET", f"pulls?{query}"), "open upgrade PR list")
    if len(response) >= 100:
        raise PublicationError(
            "upgrade branch has too many open PRs to validate safely"
        )
    return [_object(item, "upgrade PR") for item in response]


def _pr_url(pr: dict[str, object]) -> str:
    url = pr.get("html_url")
    if not isinstance(url, str) or not url.startswith("https://github.com/"):
        raise PublicationError("GitHub returned an invalid upgrade PR URL")
    return url
