"""Tests for shard evidence validation and global coverage enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest
from coverage import Coverage

from scripts.ci_job_aggregate import (
    CoverageAggregationError,
    combine_unit_coverage,
    validate_unit_shards,
)


def _junit(path: Path, name: str, *, skipped: bool = False) -> None:
    skip = "<skipped />" if skipped else ""
    path.write_text(
        "<testsuites><testsuite><testcase classname='sample' "
        f"name='{name}'>{skip}</testcase></testsuite></testsuites>",
        encoding="utf-8",
    )


def _results_dir(path: Path, *, baseline: bool = False) -> Path:
    path.mkdir()
    shards = (
        ("hil-review", "remaining", "full-baseline")
        if baseline
        else (
            "hil-review",
            "remaining",
        )
    )
    for shard in shards:
        (path / f".coverage.{shard}").write_bytes(b"coverage data")
        _junit(path / f"junit-{shard}.xml", shard)
    if baseline:
        (path / "junit-full-baseline.xml").write_text(
            "<testsuites><testsuite><testcase classname='sample' name='hil-review'/>"
            "<testcase classname='sample' name='remaining'/></testsuite></testsuites>",
            encoding="utf-8",
        )
    return path


def _coverage_data(data_file: Path, source: Path, function: str) -> None:
    coverage = Coverage(
        data_file=str(data_file), branch=True, source=[str(source.parent)]
    )
    coverage.start()
    namespace: dict[str, object] = {}
    exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), namespace)
    target = namespace[function]
    assert callable(target)
    target()
    coverage.stop()
    coverage.save()


def _coverage_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    source = source_dir / "sample.py"
    source.write_text(
        "def first():\n    return True\n\ndef second():\n    return True\n",
        encoding="utf-8",
    )
    config = tmp_path / "pyproject.toml"
    config.write_text(
        f"[tool.coverage.run]\nbranch = true\nsource = ['{source_dir}']\n",
        encoding="utf-8",
    )
    results = _results_dir(tmp_path / "results")
    return source, config, results


def test_missing_shard_database_or_junit_report_fails_closed(tmp_path: Path) -> None:
    results = _results_dir(tmp_path / "results")
    (results / ".coverage.remaining").unlink()

    with pytest.raises(CoverageAggregationError, match="Missing unit shard artifact"):
        validate_unit_shards(results)


def test_shard_testcases_must_match_unsplit_baseline(tmp_path: Path) -> None:
    results = _results_dir(tmp_path / "results", baseline=True)
    _junit(results / "junit-full-baseline.xml", "baseline-case")

    with pytest.raises(
        CoverageAggregationError, match="differ from the unsplit baseline"
    ):
        validate_unit_shards(results, baseline="full-baseline")


def test_shard_testcases_match_unsplit_baseline(tmp_path: Path) -> None:
    results = _results_dir(tmp_path / "results", baseline=True)

    validate_unit_shards(results, baseline="full-baseline")


def test_combined_shard_coverage_passes_at_one_hundred_percent(
    tmp_path: Path,
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first")
    _coverage_data(results / ".coverage.remaining", source, "second")
    output = tmp_path / "coverage.xml"

    percentage = combine_unit_coverage(results, output, config_file=config)

    assert percentage == 100.0
    assert output.is_file()
    assert "<coverage" in output.read_text(encoding="utf-8")


def test_combined_shard_coverage_below_threshold_fails(tmp_path: Path) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first")
    _coverage_data(results / ".coverage.remaining", source, "first")

    with pytest.raises(CoverageAggregationError, match="fail-under=100"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)
