#!/usr/bin/env python3
"""Compatibility command forwarding to the responsibility package."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.repository.release.check_version import main as _main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_main())
