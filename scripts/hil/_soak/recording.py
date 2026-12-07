"""Private capped evidence writing and segment bookkeeping for soak runs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import stat
from typing import Any
from collections.abc import Callable

from ..api import HAAPIError, HILCapabilities
from ..discovery import Device


def private_run_size(run_dir: Path) -> int:
    """Measure regular private files without following symlinks."""
    total = 0
    for root, directories, files in os.walk(run_dir, followlinks=False):
        root_path = Path(root)
        if root_path.is_symlink():
            raise HAAPIError("Run output must not contain symlinks")
        for name in directories:
            if (root_path / name).is_symlink():
                raise HAAPIError("Run output must not contain symlinks")
        for name in files:
            path = root_path / name
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                raise HAAPIError("Run output contains a non-regular file")
            total += metadata.st_size
    return total


@dataclass(slots=True)
class SoakRecorder:
    args: argparse.Namespace
    parameters: dict[str, Any]
    output_dir: Path
    is_short: bool
    segment_number: int
    steps: list[dict[str, Any]]
    checkpoint: Callable[[], None]
    baseline: HILCapabilities
    device: Device
    sample_file_index: int
    segment_started: float | None = None
    sample_count: int = 0
    trace_count: int = 0
    maximum_gap: float = 0.0
    dropped_traces: int = 0
    clock_discontinuities: int = 0
    data_limit_hit: bool = False
    active_segment: dict[str, Any] | None = None
    last_status_notification_count: int | None = None
    last_status_notification_generation: int | None = None

    def __post_init__(self) -> None:
        self.last_status_notification_count = self.baseline.get(
            "status_notification_count"
        )
        self.last_status_notification_generation = self.baseline["session_generation"]

    def begin_segment(self, now: float, utc_now: datetime) -> None:
        self.segment_started = now
        self.sample_count = 0
        self.trace_count = 0
        self.maximum_gap = 0.0
        self.dropped_traces = 0
        self.clock_discontinuities = 0
        self.active_segment = {
            "step_id": "soak_segment",
            "segment": self.segment_number,
            "outcome": "inconclusive",
            "segment_started_utc": utc_now.isoformat(),
            "measured_seconds": 0.0,
            "sample_count": 0,
            "trace_count": 0,
            "fresh_status_sample_count": 0,
            "route_verified": False,
            "trace_complete": False,
            "route": "unverified",
            "station_model": self.baseline.get("model"),
            "station_hardware_revision": self.device.hardware,
            "station_firmware_revision": self.device.firmware,
            "operator_mode": "non_interactive"
            if getattr(self.args, "non_interactive", False)
            else "interactive",
            "maximum_gap_seconds": 0.0,
            "dropped_traces": 0,
            "clock_discontinuities": 0,
            "sample_file_index": self.sample_file_index,
        }
        self.steps.append(self.active_segment)
        self.checkpoint()

    def append_record(self, record: dict[str, Any]) -> bool:
        encoded = (json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n").encode(
            "utf-8"
        )
        prefix = "stability" if self.is_short else "soak"
        sample_path = (
            self.output_dir / f"{prefix}_samples_{self.sample_file_index:03d}.jsonl"
        )
        if sample_path.is_symlink():
            raise HAAPIError("Soak sample path must not be a symlink")
        current_size = sample_path.stat().st_size if sample_path.exists() else 0
        if sample_path.exists():
            metadata = sample_path.lstat()
            if (
                not stat.S_ISREG(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) & 63
            ):
                raise HAAPIError("Soak sample file is not private")
        if current_size + len(encoded) > 256 * 1024:
            self.sample_file_index += 1
            sample_path = (
                self.output_dir / f"{prefix}_samples_{self.sample_file_index:03d}.jsonl"
            )
            current_size = 0
        if (
            private_run_size(self.output_dir) + len(encoded) + 4096
            > self.parameters["max_bytes"]
        ):
            self.data_limit_hit = True
            return False
        fd = os.open(sample_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 384)
        with os.fdopen(fd, "ab") as stream:
            stream.write(encoded)
            stream.flush()
        if self.active_segment is not None:
            self.active_segment["sample_file_index"] = self.sample_file_index
        return True

    def end_segment(self, reason: str, outcome: str = "inconclusive") -> None:
        if self.active_segment is not None:
            self.active_segment["outcome"] = outcome
            self.active_segment["reason"] = reason
            self.checkpoint()
        self.active_segment = None
        self.segment_started = None
        self.segment_number += 1
        if self.is_short:
            self.last_status_notification_count = None
            self.last_status_notification_generation = None
