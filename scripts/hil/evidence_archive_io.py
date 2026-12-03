"""Read an untrusted public archive with strict path/member/size checks."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import zipfile

from .api import HAAPIError
from .evidence_schema import MAX_ARCHIVE, MAX_FILE, MAX_MEMBERS, PUBLIC_NAMES


def _read_public_archive(path: Path) -> tuple[dict[str, bytes], str]:
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current /= part
        if current.is_symlink():
            raise HAAPIError("Unsafe HIL archive path")
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_ARCHIVE:
        raise HAAPIError("Invalid HIL archive")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as archive_file:
            if not stat.S_ISREG(os.fstat(archive_file.fileno()).st_mode):
                raise HAAPIError("Invalid HIL archive file")
            archive_bytes = archive_file.read(MAX_ARCHIVE + 1)
            if len(archive_bytes) > MAX_ARCHIVE:
                raise HAAPIError("Invalid HIL archive")
            archive_digest = hashlib.sha256(archive_bytes).hexdigest()
            archive_file.seek(0)
            with zipfile.ZipFile(archive_file) as archive:
                infos = archive.infolist()
                names = [i.filename for i in infos]
                if (
                    len(infos) > MAX_MEMBERS
                    or len(set(names)) != len(names)
                    or any(
                        n.startswith("/")
                        or ".." in Path(n).parts
                        or "\\" in n
                        or n != "public/" + n.removeprefix("public/")
                        or n.removeprefix("public/") not in PUBLIC_NAMES
                        for n in names
                    )
                ):
                    raise HAAPIError("Unsafe HIL archive members")
                if sum(i.file_size for i in infos) > MAX_ARCHIVE or any(
                    i.file_size > MAX_FILE for i in infos
                ):
                    raise HAAPIError("HIL archive exceeds size limits")
                if any(stat.S_ISLNK(i.external_attr >> 16) for i in infos):
                    raise HAAPIError("Symbolic links are forbidden in HIL archives")
                data = {
                    i.filename.removeprefix("public/"): archive.read(i) for i in infos
                }
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise HAAPIError("Invalid HIL archive") from exc
    return data, archive_digest
