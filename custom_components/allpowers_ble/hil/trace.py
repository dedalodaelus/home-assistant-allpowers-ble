"""Admin-only bounded GATT trace capture, disabled unless explicitly started."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

import probatio as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..const import DOMAIN
from .client import HilClientTracer
from .core import (
    SCHEMA_VERSION,
    TTL,
    Capture,
    CaptureStore,
)

KEY = DOMAIN + "_hil_capture"
MAX_BUILD_FILES = 256
MAX_BUILD_ENTRIES = 1024
MAX_BUILD_FILE_BYTES = 2 * 1024 * 1024
MAX_BUILD_TOTAL_BYTES = 8 * 1024 * 1024


_START_SCHEMA: dict[Any, Any] = {
    vol.Required("type"): "allpowers_ble/hil/start",
    vol.Required("entry_id"): str,
    vol.Required("run_id"): str,
    vol.Required("scenario_id"): str,
    vol.Required("requested_route"): str,
}

_STOP_SCHEMA: dict[Any, Any] = {
    vol.Required("type"): "allpowers_ble/hil/stop",
    vol.Required("entry_id"): str,
    vol.Required("capture_id"): str,
}

_FETCH_SCHEMA: dict[Any, Any] = {
    vol.Required("type"): "allpowers_ble/hil/fetch",
    vol.Required("entry_id"): str,
    vol.Required("capture_id"): str,
}

_BUILD_SCHEMA: dict[Any, Any] = {vol.Required("type"): "allpowers_ble/hil/build"}


def _file_identity(metadata: os.stat_result) -> tuple[int, ...]:
    """Fields that reveal replacement or mutation during a fingerprint scan."""
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _validate_scan_limits(files: dict[Path, tuple[int, ...]]) -> None:
    if not files:
        raise OSError("empty integration")
    if sum(identity[3] for identity in files.values()) > MAX_BUILD_TOTAL_BYTES:
        raise OSError("integration exceeds total size limit")


def _scan_build_tree(
    root: Path,
) -> tuple[
    dict[Path, tuple[int, ...]], dict[Path, tuple[tuple[str, tuple[int, ...]], ...]]
]:
    """Collect a bounded, path-safe snapshot or fail the entire scan."""
    if root.is_symlink() or not stat.S_ISDIR(root.lstat().st_mode):
        raise OSError("invalid integration directory")
    resolved_root = root.resolve(strict=True)
    files: dict[Path, tuple[int, ...]] = {}
    directories: dict[Path, tuple[tuple[str, tuple[int, ...]], ...]] = {}
    pending = [resolved_root]
    entries_seen = 0

    while pending:
        current = pending.pop()
        if current.is_symlink() or not current.resolve(strict=True).is_relative_to(
            resolved_root
        ):
            raise OSError("integration path escaped root")
        snapshot: list[tuple[str, tuple[int, ...]]] = []
        child_directories: list[Path] = []
        with os.scandir(current) as iterator:
            for entry in iterator:
                entries_seen += 1
                if entries_seen > MAX_BUILD_ENTRIES:
                    raise OSError("too many integration entries")
                name = entry.name
                path = current / name
                metadata = entry.stat(follow_symlinks=False)
                identity = _file_identity(metadata)
                if stat.S_ISLNK(metadata.st_mode):
                    raise OSError("symlink in integration")
                if stat.S_ISDIR(metadata.st_mode):
                    if name == "__pycache__":
                        continue
                    snapshot.append((name, identity))
                    child_directories.append(path)
                elif name.endswith(".pyc"):
                    if not stat.S_ISREG(metadata.st_mode):
                        raise OSError("invalid generated integration file")
                else:
                    if not stat.S_ISREG(metadata.st_mode):
                        raise OSError("invalid integration file")
                    if metadata.st_size > MAX_BUILD_FILE_BYTES:
                        raise OSError("integration file exceeds size limit")
                    snapshot.append((name, identity))
                    files[path] = identity
                    if len(files) > MAX_BUILD_FILES:
                        raise OSError("too many integration files")
        directories[current] = tuple(sorted(snapshot))
        pending.extend(reversed(sorted(child_directories)))
    _validate_scan_limits(files)
    return files, directories


def _integration_fingerprint(root: Path | None = None) -> str:
    """Fingerprint packaged files with bounded I/O and race/change detection."""
    if root is None:
        from .. import __file__ as integration_package_file

        root = Path(integration_package_file).parent
    root = root.absolute()
    if root.is_symlink():
        raise OSError("invalid integration directory")
    root = root.resolve(strict=True)
    files, directories = _scan_build_tree(root)
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.relative_to(root).as_posix()):
        expected = files[path]
        relative = path.relative_to(root).as_posix()
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            before = _file_identity(os.fstat(stream.fileno()))
            if before != expected:
                raise OSError("integration file changed during scan")
            content = stream.read(MAX_BUILD_FILE_BYTES + 1)
            after = _file_identity(os.fstat(stream.fileno()))
        if len(content) != expected[3]:
            raise OSError("integration file changed or exceeds size limit")
        if after != before or _file_identity(path.lstat()) != expected:
            raise OSError("integration file changed during scan")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    current_files, current_directories = _scan_build_tree(root)
    if current_files != files or current_directories != directories:
        raise OSError("integration tree changed during scan")
    return digest.hexdigest()


@websocket_api.websocket_command(_BUILD_SCHEMA)
@websocket_api.async_response
async def ws_build(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    """Expose only the admin-authorized installed-file fingerprint."""
    if not _authorized(connection, msg):
        return
    try:
        fingerprint = await hass.async_add_executor_job(_integration_fingerprint)
    except Exception:
        connection.send_error(
            msg["id"], "scan_failed", "Integration fingerprint unavailable"
        )
        return
    connection.send_result(msg["id"], {"schema_version": 1, "fingerprint": fingerprint})


def _store(hass: HomeAssistant) -> CaptureStore:
    store = hass.data.get(KEY)
    if not isinstance(store, CaptureStore):
        store = CaptureStore()
        hass.data[KEY] = store
    return store


def _forget(hass: HomeAssistant, store: CaptureStore, capture: Capture) -> None:
    """Erase only the requested capture and keep unrelated active runs."""
    store.remove(capture)
    capture.erase()
    if store.empty() and hass.data.get(KEY) is store:
        hass.data.pop(KEY, None)


def _deny(connection: Any, msg: dict[str, Any], code: str) -> None:
    connection.send_error(msg["id"], code, "HIL request rejected")


def _authorized(connection: Any, msg: dict[str, Any]) -> bool:
    if not getattr(connection.user, "is_admin", False):
        _deny(connection, msg, "unauthorized")
        return False
    return True


def _lookup(
    hass: HomeAssistant, connection: Any, msg: dict[str, Any]
) -> Capture | None:
    store = hass.data.get(KEY)
    if not isinstance(store, CaptureStore):
        _deny(connection, msg, "not_found")
        return None
    capture = store.find(msg["capture_id"])
    if (
        capture is None
        or capture.entry_id is None
        or capture.entry_id != msg["entry_id"]
        or capture.user_id != connection.user.id
    ):
        _deny(connection, msg, "not_found")
        return None
    if not capture.retrievable():
        entry = hass.config_entries.async_get_entry(capture.entry_id)
        runtime = getattr(entry, "runtime_data", None)
        observer = store.observer_for(capture)
        if runtime is not None and observer is not None:
            runtime.client.detach_observer(observer)
        _forget(hass, store, capture)
        _deny(connection, msg, "expired")
        return None
    return capture


@websocket_api.websocket_command(_START_SCHEMA)
@websocket_api.async_response
async def ws_start(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    if not _authorized(connection, msg):
        return
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", msg["run_id"])
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", msg["scenario_id"])
        or msg["requested_route"] not in ("auto", "local_adapter", "active_proxy")
    ):
        _deny(connection, msg, "invalid_format")
        return
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN:
        _deny(connection, msg, "not_found")
        return
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        _deny(connection, msg, "not_ready")
        return
    store = _store(hass)
    old = store.active
    if old is not None and old.active():
        _deny(connection, msg, "busy")
        return
    if old is not None:
        old_entry = (
            hass.config_entries.async_get_entry(old.entry_id)
            if old.entry_id is not None
            else None
        )
        old_runtime = getattr(old_entry, "runtime_data", None)
        old_observer = store.observer_for(old)
        if old_runtime is not None and old_observer is not None:
            old_runtime.client.detach_observer(old_observer)
        _forget(hass, store, old)
        # Expired A may have removed the empty store; B must re-register it.
        hass.data[KEY] = store
    capture = Capture(
        entry.entry_id,
        connection.user.id,
        msg["run_id"],
        msg["scenario_id"],
        msg["requested_route"],
    )
    observer = HilClientTracer(capture)
    store.active = capture
    store.active_observer = observer

    def expire() -> None:
        runtime.client.detach_observer(observer)
        _forget(hass, store, capture)

    capture._on_expire = expire
    capture._on_seal = store.seal
    capture._expiry_handle = asyncio.get_running_loop().call_later(TTL, expire)
    capture.record(
        "capture_started",
        session_generation=runtime.client._active_session_generation,
    )
    runtime.client.attach_observer(observer)
    connection.send_result(
        msg["id"],
        {
            "capture_id": capture.capture_id,
            "ttl_seconds": TTL,
            "schema_version": SCHEMA_VERSION,
        },
    )


@websocket_api.websocket_command(_STOP_SCHEMA)
@websocket_api.async_response
async def ws_stop(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    if not _authorized(connection, msg):
        return
    capture = _lookup(hass, connection, msg)
    if capture is None or capture.entry_id is None:
        return
    entry = hass.config_entries.async_get_entry(capture.entry_id)
    runtime = getattr(entry, "runtime_data", None)
    store = hass.data.get(KEY)
    observer = store.observer_for(capture) if isinstance(store, CaptureStore) else None
    if not capture.closed:
        if runtime is not None and observer is not None:
            runtime.client.finalize_observer(observer)
        capture.record("capture_stopped")
        capture.stop("requested_stop")
    if runtime is not None and observer is not None:
        runtime.client.detach_observer(observer)
    connection.send_result(msg["id"], capture.snapshot())


@websocket_api.websocket_command(_FETCH_SCHEMA)
@websocket_api.async_response
async def ws_fetch(hass: HomeAssistant, connection: Any, msg: dict[str, Any]) -> None:
    if not _authorized(connection, msg):
        return
    capture = _lookup(hass, connection, msg)
    if capture is not None:
        connection.send_result(msg["id"], capture.snapshot())


async def async_register(hass: HomeAssistant) -> None:
    """Register opt-in commands without enabling capture."""
    websocket_api.async_register_command(hass, ws_start)
    websocket_api.async_register_command(hass, ws_stop)
    websocket_api.async_register_command(hass, ws_fetch)
    websocket_api.async_register_command(hass, ws_build)


def clear_entry_capture(hass: HomeAssistant, entry_id: str) -> None:
    """Erase all active/sealed evidence on this entry's unload or reload."""
    store = hass.data.get(KEY)
    if not isinstance(store, CaptureStore):
        return
    candidates: list[Capture] = list(store.sealed.values())
    active = store.active
    if active is not None:
        candidates.append(active)
    entry = hass.config_entries.async_get_entry(entry_id)
    runtime = getattr(entry, "runtime_data", None)
    for capture in candidates:
        if capture.entry_id != entry_id:
            continue
        observer = store.observer_for(capture)
        if runtime is not None and observer is not None:
            runtime.client.detach_observer(observer)
        _forget(hass, store, capture)
