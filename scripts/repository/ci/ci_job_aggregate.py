#!/usr/bin/env python3
"""Validate required CI jobs and combine unit-test coverage evidence."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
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


def _junit_cases(path: Path) -> Counter[tuple[str, str]]:
    """Read canonical testcase identities, preserving duplicates and skip variants."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise CoverageAggregationError(f"Invalid JUnit report: {path}") from error
    cases = Counter(
        (
            case.attrib.get("classname", ""),
            case.attrib.get("name", ""),
        )
        for case in root.iter("testcase")
    )
    if not cases:
        raise CoverageAggregationError(f"JUnit report contains no test cases: {path}")
    return cases


def validate_unit_shards(results_dir: Path) -> None:
    """Require shard artifacts and validate unique identities in their JUnit union.

    This checks the cases present in the reports; without an independent
    collection inventory, it does not prove that the reports contain every
    expected testcase.
    """
    for shard in UNIT_SHARDS:
        for artifact in (
            results_dir / f".coverage.{shard}",
            results_dir / f"junit-{shard}.xml",
        ):
            if not artifact.is_file() or artifact.stat().st_size == 0:
                raise CoverageAggregationError(
                    f"Missing unit shard artifact: {artifact}"
                )

    shard_identities: Counter[tuple[str, str]] = Counter()
    for shard in UNIT_SHARDS:
        cases = _junit_cases(results_dir / f"junit-{shard}.xml")
        shard_identities.update(cases)
    duplicates = [
        identity for identity, count in shard_identities.items() if count != 1
    ]
    if duplicates:
        raise CoverageAggregationError(
            f"Unit shards contain duplicate testcase identities: {duplicates[0]}"
        )


def _coverage_metadata(data_file: Path, config_file: Path) -> dict[str, str]:
    """Validate one coverage database and describe its producer environment."""
    import coverage
    from coverage import CoverageData
    from coverage.exceptions import CoverageException

    try:
        data = CoverageData(basename=str(data_file))
        data.read()
    except CoverageException as error:
        raise CoverageAggregationError(
            f"Invalid coverage shard database {data_file}: {error}"
        ) from error
    if not data.measured_files():
        raise CoverageAggregationError(
            f"Coverage shard database contains no measured files: {data_file}"
        )
    if not data.has_arcs():
        raise CoverageAggregationError(
            f"Coverage shard database contains no branch arcs: {data_file}"
        )
    try:
        config_digest = hashlib.sha256(config_file.read_bytes()).hexdigest()
    except OSError as error:
        raise CoverageAggregationError(
            f"Cannot read coverage configuration {config_file}: {error}"
        ) from error
    return {
        "coverage_version": coverage.__version__,
        "config_sha256": config_digest,
    }


def write_coverage_metadata(
    data_file: Path, output: Path, *, config_file: Path = Path("pyproject.toml")
) -> None:
    """Record the validated coverage version and configuration for a shard."""
    metadata = _coverage_metadata(data_file, config_file)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(metadata, sort_keys=True) + "\n", encoding="utf-8")


def _validate_coverage_shard_metadata(results_dir: Path, *, config_file: Path) -> None:
    """Require both shard databases to match the aggregate environment."""
    expected = _coverage_metadata(
        results_dir / f".coverage.{UNIT_SHARDS[0]}", config_file
    )
    for shard in UNIT_SHARDS:
        data_file = results_dir / f".coverage.{shard}"
        metadata_file = results_dir / f".coverage-metadata.{shard}.json"
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise CoverageAggregationError(
                f"Missing or invalid coverage shard metadata: {metadata_file}"
            ) from error
        actual = _coverage_metadata(data_file, config_file)
        if metadata != actual or actual != expected:
            raise CoverageAggregationError(
                f"Coverage shard {shard} version or configuration does not match "
                "the other shard and aggregate environment"
            )


def combine_unit_coverage(
    results_dir: Path,
    output: Path,
    *,
    config_file: Path = Path("pyproject.toml"),
) -> float:
    """Combine only the two shard databases and generate the gated XML report."""
    from coverage import Coverage
    from coverage.exceptions import CoverageException

    validate_unit_shards(results_dir)
    _validate_coverage_shard_metadata(results_dir, config_file=config_file)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    data_file = output.parent / ".coverage"
    data_file.unlink(missing_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="coverage-shards-") as temporary:
            shard_data = Path(temporary)
            for shard in UNIT_SHARDS:
                shutil.copy2(results_dir / f".coverage.{shard}", shard_data)
            coverage = Coverage(data_file=str(data_file), config_file=str(config_file))
            branch_coverage = coverage.get_option("run:branch")
            fail_under = coverage.get_option("report:fail_under")
            if branch_coverage is not True:
                raise CoverageAggregationError(
                    "Coverage policy must require branch coverage"
                )
            if fail_under != 100:
                raise CoverageAggregationError(
                    "Coverage policy must require 100% line and branch coverage"
                )
            coverage.combine(data_paths=[str(shard_data)], strict=True, keep=True)
            coverage.load()
            coverage.xml_report(outfile=str(output))
            totals = ET.parse(output).getroot().attrib
            branches_valid = int(totals.get("branches-valid", "0"))
            branches_covered = int(totals.get("branches-covered", "0"))
            if branches_covered < branches_valid:
                output.unlink(missing_ok=True)
                raise CoverageAggregationError(
                    "Branch coverage failure: "
                    f"{branches_covered} of {branches_valid} branches are covered"
                )
            coverage.set_option("report:fail_under", 0)
            percentage = coverage.report(file=io.StringIO())
            if percentage < fail_under:
                output.unlink(missing_ok=True)
                raise CoverageAggregationError(
                    f"Coverage failure: total of {percentage:.0f} is less than "
                    f"fail-under={fail_under:g}"
                )
    except CoverageException as error:
        raise CoverageAggregationError(str(error)) from error
    return percentage


def main(arguments: Sequence[str] | None = None) -> int:
    """Validate CI job states and, when requested, aggregate shard coverage."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage-results-dir", type=Path)
    parser.add_argument("--coverage-output", type=Path)
    parser.add_argument("--coverage-config", type=Path, default=Path("pyproject.toml"))
    parser.add_argument("--coverage-data-file", type=Path)
    parser.add_argument("--coverage-metadata-output", type=Path)
    parser.add_argument("job_results", nargs="*")
    options = parser.parse_args(sys.argv[1:] if arguments is None else arguments)
    try:
        if options.coverage_metadata_output is not None:
            if options.coverage_data_file is None or options.job_results:
                raise ValueError(
                    "coverage metadata requires --coverage-data-file and no job results"
                )
            write_coverage_metadata(
                options.coverage_data_file,
                options.coverage_metadata_output,
                config_file=options.coverage_config,
            )
            print(
                f"Coverage shard metadata written to {options.coverage_metadata_output}."
            )
            return 0
        if options.coverage_data_file is not None:
            raise ValueError("--coverage-data-file requires --coverage-metadata-output")
        validate_job_results(options.job_results)
        if options.coverage_results_dir is not None:
            if options.coverage_output is None:
                raise ValueError("--coverage-output is required with coverage results")
            validate_unit_shards(options.coverage_results_dir)
            combine_unit_coverage(
                options.coverage_results_dir,
                options.coverage_output,
                config_file=options.coverage_config,
            )
        elif options.coverage_output is not None:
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
