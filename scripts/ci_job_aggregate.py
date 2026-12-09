#!/usr/bin/env python3
"""Require success from every named CI dependency before reporting success."""

from __future__ import annotations

import sys
from collections.abc import Sequence

REQUIRED_JOBS = (
    "quality",
    "short_validation",
    "unit_tests",
    "real_ha_tests",
    "release_validation",
)


def validate_job_results(arguments: Sequence[str]) -> None:
    """Reject missing, duplicate, unexpected, or non-success job results."""
    results: dict[str, str] = {}
    for argument in arguments:
        name, separator, result = argument.partition("=")
        if not separator or name not in REQUIRED_JOBS:
            raise ValueError(f"Invalid CI job result entry: {argument!r}")
        if name in results:
            raise ValueError(f"Duplicate CI job result: {name}")
        results[name] = result

    missing = [name for name in REQUIRED_JOBS if name not in results]
    if missing:
        raise ValueError("Missing CI job results: " + ", ".join(missing))

    failed = [
        f"{name}={results[name]}"
        for name in REQUIRED_JOBS
        if results[name] != "success"
    ]
    if failed:
        raise ValueError("Required CI jobs did not succeed: " + ", ".join(failed))


def main(arguments: Sequence[str] | None = None) -> int:
    """Validate the four workflow dependency results supplied by GitHub."""
    try:
        validate_job_results(sys.argv[1:] if arguments is None else arguments)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print("All CI jobs passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
