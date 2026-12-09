#!/usr/bin/env python3
"""Validate required CI jobs and combine unit-test coverage evidence."""

from __future__ import annotations

import argparse
import io
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

REQUIRED_JOBS = (
    "quality",
    "short_validation",
    "unit_tests",
    "real_ha_tests",
    "release_validation",
)
UNIT_SHARDS = ("hil-review", "remaining")


class CoverageAggregationError(ValueError):
    """Raised when shard evidence is missing or inconsistent."""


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


def _junit_cases(path: Path) -> Counter[tuple[str, str, bool]]:
    """Read testcase identities and skip state from one JUnit report."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise CoverageAggregationError(f"Invalid JUnit report: {path}") from error
    cases = Counter(
        (
            case.attrib.get("classname", ""),
            case.attrib.get("name", ""),
            case.find("skipped") is not None,
        )
        for case in root.iter("testcase")
    )
    if not cases:
        raise CoverageAggregationError(f"JUnit report contains no test cases: {path}")
    return cases


def validate_unit_shards(results_dir: Path, baseline: str | None = None) -> None:
    """Require shard artifacts and optionally compare their JUnit union."""
    expected = (*UNIT_SHARDS, *((baseline,) if baseline else ()))
    for shard in expected:
        for artifact in (
            results_dir / f".coverage.{shard}",
            results_dir / f"junit-{shard}.xml",
        ):
            if not artifact.is_file() or artifact.stat().st_size == 0:
                raise CoverageAggregationError(
                    f"Missing unit shard artifact: {artifact}"
                )

    shard_cases: Counter[tuple[str, str, bool]] = Counter()
    shard_identities: Counter[tuple[str, str]] = Counter()
    for shard in UNIT_SHARDS:
        cases = _junit_cases(results_dir / f"junit-{shard}.xml")
        shard_cases.update(cases)
        shard_identities.update(
            {identity[:2]: count for identity, count in cases.items()}
        )
    duplicates = [
        identity for identity, count in shard_identities.items() if count != 1
    ]
    if duplicates:
        raise CoverageAggregationError(
            f"Unit shards contain duplicate testcase identities: {duplicates[0]}"
        )

    if baseline:
        baseline_cases = _junit_cases(results_dir / f"junit-{baseline}.xml")
        if shard_cases != baseline_cases:
            missing = list((baseline_cases - shard_cases).elements())
            unexpected = list((shard_cases - baseline_cases).elements())
            raise CoverageAggregationError(
                "Unit shard testcases differ from the unsplit baseline: "
                f"missing={missing[:1]}, unexpected={unexpected[:1]}"
            )


def combine_unit_coverage(
    results_dir: Path,
    output: Path,
    *,
    config_file: Path = Path("pyproject.toml"),
    fail_under: float = 100.0,
) -> float:
    """Combine only the two shard databases and generate the gated XML report."""
    from coverage import Coverage
    from coverage.exceptions import CoverageException

    validate_unit_shards(results_dir)
    output.parent.mkdir(parents=True, exist_ok=True)
    data_file = output.parent / ".coverage"
    data_file.unlink(missing_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="coverage-shards-") as temporary:
            shard_data = Path(temporary)
            for shard in UNIT_SHARDS:
                shutil.copy2(results_dir / f".coverage.{shard}", shard_data)
            coverage = Coverage(data_file=str(data_file), config_file=str(config_file))
            coverage.combine(data_paths=[str(shard_data)], strict=True, keep=True)
            coverage.load()
            percentage = coverage.report(file=io.StringIO())
            if percentage < fail_under:
                raise CoverageAggregationError(
                    f"Coverage failure: total of {percentage:.0f} is less than "
                    f"fail-under={fail_under:g}"
                )
            coverage.xml_report(outfile=str(output))
    except CoverageException as error:
        raise CoverageAggregationError(str(error)) from error
    return percentage


def main(arguments: Sequence[str] | None = None) -> int:
    """Validate CI job states and, when requested, aggregate shard coverage."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage-results-dir", type=Path)
    parser.add_argument("--coverage-output", type=Path)
    parser.add_argument("--coverage-baseline")
    parser.add_argument("--coverage-config", type=Path, default=Path("pyproject.toml"))
    parser.add_argument("job_results", nargs="*")
    options = parser.parse_args(sys.argv[1:] if arguments is None else arguments)
    try:
        validate_job_results(options.job_results)
        if options.coverage_results_dir is not None:
            if options.coverage_output is None:
                raise ValueError("--coverage-output is required with coverage results")
            validate_unit_shards(
                options.coverage_results_dir, baseline=options.coverage_baseline
            )
            combine_unit_coverage(
                options.coverage_results_dir,
                options.coverage_output,
                config_file=options.coverage_config,
            )
        elif (
            options.coverage_output is not None or options.coverage_baseline is not None
        ):
            raise ValueError("--coverage-results-dir is required for coverage options")
    except (CoverageAggregationError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print("All CI jobs passed.")
    if options.coverage_output is not None:
        print(f"Combined coverage report written to {options.coverage_output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
