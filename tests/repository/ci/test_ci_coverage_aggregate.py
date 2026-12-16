"""Tests for shard evidence validation and global coverage enforcement."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from coverage import Coverage
from scripts.repository.ci.ci_job_aggregate import (
    CoverageAggregationError,
    combine_unit_coverage,
    main,
    validate_unit_shards,
    write_coverage_metadata,
)


def test_job_result_gate_does_not_require_coverage_to_be_installed() -> None:
    root = Path(__file__).parents[3]
    script = """
import sys
from importlib.abc import MetaPathFinder

class BlockCoverage(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "coverage" or fullname.startswith("coverage."):
            raise ModuleNotFoundError("coverage intentionally unavailable")
        return None

sys.meta_path.insert(0, BlockCoverage())
from scripts.repository.ci.ci_job_aggregate import main
raise SystemExit(main([
    "quality=success",
    "short_validation=success",
    "unit_tests=success",
    "real_ha_tests=success",
    "release_validation=success",
]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        capture_output=True,
        check=False,
        text=True,
    )

    assert result.returncode == 0, result.stderr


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


def _coverage_data(
    data_file: Path, source: Path, *functions: str, branch: bool = True
) -> None:
    coverage = Coverage(
        data_file=str(data_file), branch=branch, source=[str(source.parent)]
    )
    coverage.start()
    namespace: dict[str, object] = {}
    exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), namespace)
    for function in functions:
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
        f"[tool.coverage.run]\nbranch = true\nsource = ['{source_dir}']\n"
        "[tool.coverage.report]\nfail_under = 100\nprecision = 1\n",
        encoding="utf-8",
    )
    results = _results_dir(tmp_path / "results")
    return source, config, results


def _record_coverage_metadata(results: Path, config: Path) -> None:
    for shard in ("hil-review", "remaining"):
        write_coverage_metadata(
            results / f".coverage.{shard}",
            results / f".coverage-metadata.{shard}.json",
            config_file=config,
        )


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
    _record_coverage_metadata(results, config)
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
    _record_coverage_metadata(results, config)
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
    _record_coverage_metadata(results, config)
    output = tmp_path / "coverage.xml"

    percentage = combine_unit_coverage(results, output, config_file=config)

    assert percentage == 100.0
    assert output.is_file()
    assert "<coverage" in output.read_text(encoding="utf-8")


def test_combined_shard_coverage_below_threshold_fails(tmp_path: Path) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first")
    _coverage_data(results / ".coverage.remaining", source, "first")
    _record_coverage_metadata(results, config)

    with pytest.raises(CoverageAggregationError, match="fail-under=100"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_missing_branch_fails_even_when_every_line_is_hit(tmp_path: Path) -> None:
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    source = source_dir / "sample.py"
    source.write_text(
        "choice = bool(int('1'))\ndef choose():\n    if choice:\n        return True\n",
        encoding="utf-8",
    )
    config = tmp_path / "pyproject.toml"
    config.write_text(
        f"[tool.coverage.run]\nbranch = true\nsource = ['{source_dir}']\n"
        "[tool.coverage.report]\nfail_under = 100\nprecision = 1\n",
        encoding="utf-8",
    )
    results = _results_dir(tmp_path / "results")
    for shard in ("hil-review", "remaining"):
        _coverage_data(results / f".coverage.{shard}", source, "choose")
    _record_coverage_metadata(results, config)

    with pytest.raises(CoverageAggregationError, match="Branch coverage failure"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_line_only_shard_is_rejected_even_with_matching_metadata(
    tmp_path: Path,
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first", "second")
    _coverage_data(results / ".coverage.remaining", source, "first", "second")
    _record_coverage_metadata(results, config)
    _coverage_cases = (("hil-review", "test_review"), ("remaining", "test_rest"))
    for shard, test_name in _coverage_cases:
        _junit(results / f"junit-{shard}.xml", test_name)

    shard_file = results / ".coverage.hil-review"
    shard_file.unlink()
    _coverage_data(shard_file, source, "first", "second", branch=False)

    with pytest.raises(CoverageAggregationError, match="no branch arcs"):
        write_coverage_metadata(
            shard_file,
            results / ".coverage-metadata.hil-review.json",
            config_file=config,
        )
    with pytest.raises(CoverageAggregationError, match="no branch arcs"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_corrupt_shard_fails_even_when_other_shard_is_fully_covered(
    tmp_path: Path,
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first", "second")
    _coverage_data(results / ".coverage.remaining", source, "first", "second")
    _record_coverage_metadata(results, config)
    (results / ".coverage.remaining").write_bytes(b"not a coverage database")

    with pytest.raises(
        CoverageAggregationError, match="Invalid coverage shard database"
    ):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_shard_metadata_mismatch_and_missing_metadata_fail_closed(
    tmp_path: Path,
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first", "second")
    _coverage_data(results / ".coverage.remaining", source, "first", "second")
    _record_coverage_metadata(results, config)
    metadata_file = results / ".coverage-metadata.remaining.json"
    metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    metadata["coverage_version"] = "0.0"
    metadata_file.write_text(json.dumps(metadata), encoding="utf-8")

    with pytest.raises(CoverageAggregationError, match="version or configuration"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)

    _record_coverage_metadata(results, config)
    config.write_text(
        config.read_text(encoding="utf-8") + "\n# changed after shard creation\n",
        encoding="utf-8",
    )
    with pytest.raises(CoverageAggregationError, match="version or configuration"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)

    _record_coverage_metadata(results, config)
    metadata_file.unlink()
    with pytest.raises(
        CoverageAggregationError, match="Missing or invalid coverage shard metadata"
    ):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_missing_coverage_database_fails_closed_during_aggregation(
    tmp_path: Path,
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first", "second")
    _coverage_data(results / ".coverage.remaining", source, "first", "second")
    _record_coverage_metadata(results, config)
    (results / ".coverage.remaining").unlink()

    with pytest.raises(CoverageAggregationError, match="Missing unit shard artifact"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        ("branch = false\nfail_under = 100", "require branch coverage"),
        ("branch = true\nfail_under = 99", "require 100%"),
    ],
)
def test_weakened_coverage_policy_fails_closed(
    tmp_path: Path, policy: str, message: str
) -> None:
    source, config, results = _coverage_fixture(tmp_path)
    _coverage_data(results / ".coverage.hil-review", source, "first", "second")
    _coverage_data(results / ".coverage.remaining", source, "first", "second")
    config.write_text(
        f"[tool.coverage.run]\n{policy.splitlines()[0]}\n"
        f"source = ['{source.parent}']\n[tool.coverage.report]\n"
        f"{policy.splitlines()[1]}\nprecision = 1\n",
        encoding="utf-8",
    )
    _record_coverage_metadata(results, config)

    with pytest.raises(CoverageAggregationError, match=message):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)


def test_near_hundred_line_coverage_does_not_pass_when_display_rounds_up(
    tmp_path: Path,
) -> None:
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    source = source_dir / "sample.py"
    assignments = "\n".join(f"    value = {index}" for index in range(1999))
    source.write_text(
        f"def covered():\n{assignments}\ndef missed():\n    return True\n",
        encoding="utf-8",
    )
    config = tmp_path / "pyproject.toml"
    config.write_text(
        f"[tool.coverage.run]\nbranch = true\nsource = ['{source_dir}']\n"
        "[tool.coverage.report]\nfail_under = 100\nprecision = 1\n",
        encoding="utf-8",
    )
    results = _results_dir(tmp_path / "results")
    for shard in ("hil-review", "remaining"):
        _coverage_data(results / f".coverage.{shard}", source, "covered")
    _record_coverage_metadata(results, config)

    with pytest.raises(CoverageAggregationError, match="fail-under=100"):
        combine_unit_coverage(results, tmp_path / "coverage.xml", config_file=config)
