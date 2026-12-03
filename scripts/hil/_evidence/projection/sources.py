"""Safe reads for private HIL evidence source files."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from typing import Any

from ...api import HAAPIError
from ..schema.common import MAX_FILE


def _regular(path: Path) -> bytes:
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        if current.is_symlink():
            raise HAAPIError("Unsafe HIL evidence path")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
        raise HAAPIError("HIL evidence file is not a bounded regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise HAAPIError("HIL evidence file is not regular")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_FILE + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE:
        raise HAAPIError("HIL evidence file exceeds size limit")
    return data


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_regular(path))
    except (UnicodeError, ValueError, TypeError) as exc:
        raise HAAPIError("Malformed HIL JSON evidence") from exc
    if not isinstance(value, dict):
        raise HAAPIError("Malformed HIL JSON evidence")
    return value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    raw = _regular(path)
    rows = []
    try:
        for line in raw.splitlines():
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError
            rows.append(row)
            if len(rows) > 10_000:
                raise ValueError
    except (UnicodeError, ValueError, TypeError) as exc:
        raise HAAPIError("Malformed private HIL trace records") from exc
    return rows


def _safe_directory(path: Path) -> None:
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except OSError as exc:
            raise HAAPIError("HIL run directory is unavailable") from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise HAAPIError("Unsafe HIL run directory")
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise HAAPIError("HIL run path is not a directory")
