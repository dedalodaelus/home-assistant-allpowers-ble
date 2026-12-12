"""Tests for shard evidence validation and global coverage enforcement."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from coverage import Coverage
from scripts.repository.ci.ci_job_aggregate import (
    CoverageAggregationError,
    combine_unit_coverage,
    main,
    validate_unit_shards,
)


def _junit(path: Path, name: str, *, skipped: bool = False) -> None:
    _junit_cases(path, [(name, skipped)])


def _junit_cases(path: Path, cases: Sequence[tuple[str, bool]]) -> None:
    testcase_xml = "".join(
        f"<testcase classname='sample' name='{name}'>"
        f"{'<skipped />' if skipped else ''}</testcase>"
        for name, skipped in cases
    )
    path.write_text(
        f"<testsuites><testsuite>{testcase_xml}</testsuite></testsuites>",
        encoding="utf-8",
    )


def _results_dir(path: Path) -> Path:
    path.mkdir()
    for shard in ("hil-review", "remaining"):
        (path / f".coverage.{shard}").write_bytes(b"coverage data")
        _junit(path / f"junit-{shard}.xml", shard)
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


def test_empty_shard_artifact_fails_closed(tmp_path: Path) -> None:
    results = _results_dir(tmp_path / "results")
    (results / "junit-remaining.xml").write_text("", encoding="utf-8")

    with pytest.raises(CoverageAggregationError, match="Missing unit shard artifact"):
        validate_unit_shards(results)


def test_malformed_junit_report_fails_closed(tmp_path: Path) -> None:
    results = _results_dir(tmp_path / "results")
    (results / "junit-hil-review.xml").write_text("<testsuites>", encoding="utf-8")

    with pytest.raises(CoverageAggregationError, match="Invalid JUnit report"):
        validate_unit_shards(results)


_SUCCESSFUL_RESULTS = (
    "quality=success",
    "short_validation=success",
    "unit_tests=success",
    "real_ha_tests=success",
    "release_validation=success",
)


@pytest.mark.parametrize(
    ("first_cases", "second_cases"),
    [
        ([("duplicate", False), ("duplicate", False)], [("other", False)]),
        ([("other", False)], [("duplicate", False), ("duplicate", False)]),
        ([("duplicate", False), ("duplicate", True)], [("other", False)]),
        ([("duplicate", False)], [("duplicate", False)]),
        ([("duplicate", False)], [("duplicate", True)]),
    ],
)
def test_duplicate_identity_variants_and_cross_shard_duplicates_fail(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    first_cases: Sequence[tuple[str, bool]],
    second_cases: Sequence[tuple[str, bool]],
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first")
    _coverage_data(results / ".coverage.remaining", source, "second")
    _junit_cases(results / "junit-hil-review.xml", first_cases)
    _junit_cases(results / "junit-remaining.xml", second_cases)
    output = tmp_path / "coverage.xml"

    result = main(
        [
            "--coverage-results-dir",
            str(results),
            "--coverage-output",
            str(output),
            "--coverage-config",
            str(config),
            *_SUCCESSFUL_RESULTS,
        ]
    )

    assert result == 1
    assert "duplicate testcase identities" in capsys.readouterr().err
    assert not output.exists()


def test_cli_accepts_unique_parametrized_cases_and_legitimate_skip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first")
    _coverage_data(results / ".coverage.remaining", source, "second")
    _junit_cases(
        results / "junit-hil-review.xml",
        [("test_case[value_a]", False), ("test_case[value_b]", True)],
    )
    _junit(results / "junit-remaining.xml", "test_other")
    output = tmp_path / "coverage.xml"

    result = main(
        [
            "--coverage-results-dir",
            str(results),
            "--coverage-output",
            str(output),
            "--coverage-config",
            str(config),
            *_SUCCESSFUL_RESULTS,
        ]
    )

    assert result == 0
    captured = capsys.readouterr()
    assert captured.out == (
        f"All CI jobs passed.\nCombined coverage report written to {output}.\n"
    )
    assert not captured.err
    assert output.is_file()


def test_duplicate_junit_testcase_identity_across_shards_fails_closed(
    tmp_path: Path,
) -> None:
    results = _results_dir(tmp_path / "results")
    _junit(results / "junit-hil-review.xml", "duplicate-case")
    _junit(results / "junit-remaining.xml", "duplicate-case")

    with pytest.raises(CoverageAggregationError, match="duplicate testcase identities"):
        validate_unit_shards(results)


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
