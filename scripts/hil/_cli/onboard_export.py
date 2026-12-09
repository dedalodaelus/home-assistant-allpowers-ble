"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from collections.abc import Callable

from . import common as _common
from .capture import _bronze_status_exchange
from .preflight import _cli_prompt, _shell_join, _shell_quote


@dataclass(frozen=True)
class OnboardExportServices:
    """Facade-owned operations required by the onboarding export flow."""

    assess_run_gate: Callable[..., list[dict[str, Any]]]
    write_report: Callable[[_common.Path], _common.Path]
    export_archive: Callable[..., _common.Path]
    onboard_import_review: Callable[..., bool]


def _stop_on_blockers(
    blockers: list[dict[str, Any]],
    output_dir: _common.Path,
    requested_tier: str,
    device: str | None,
    route: str,
    ha_url: str,
    output_root: _common.Path | None,
    resume_command: str | None,
) -> int:
    _common.present("\nTEST GATE: FAILED — onboarding stopped before export.")
    for blocker in blockers:
        _common.present(
            f"  {blocker['step_id']}: {blocker['outcome']} — "
            f"{blocker['reason']}\n    Evidence: {blocker['evidence']}"
        )
    _common.present(
        "No ZIP export prompt, import, review, or PR guidance was started. "
        "Private evidence remains local."
    )
    if resume_command is not None and requested_tier == "platinum":
        try:
            _, checkpoint = _common.load_scenario_checkpoint(output_dir)
        except _common.HAAPIError:
            checkpoint = None
        resumable = bool(
            isinstance(checkpoint, dict)
            and checkpoint.get("scenario_id") == "soak_24h_observation"
            and isinstance(checkpoint.get("steps"), list)
            and checkpoint["steps"]
            and not any(
                isinstance(step, dict) and step.get("outcome") == "pass"
                for step in checkpoint["steps"]
            )
        )
        if resumable:
            _common.present("To resume the existing Platinum soak, run:")
            _common.present(resume_command)
    rerun = ["python", "-m", "scripts.hil", "onboard"]
    if device:
        rerun.extend(("--device", device))
    rerun.extend(("--route", route))
    if ha_url:
        rerun.extend(("--ha-url", ha_url))
    if output_root is not None:
        rerun.extend(("--output-root", str(output_root.resolve())))
    doctor = ["python", "-m", "scripts.hil", "doctor"]
    if device:
        doctor.extend(("--device", device))
    doctor.extend(("--route", route))
    if ha_url:
        doctor.extend(("--ha-url", ha_url))
    _common.present(
        "\nTo diagnose and rerun after addressing the reported requirement:"
    )
    _common.present("  " + _shell_join(doctor))
    _common.present("  " + _shell_join(rerun))
    _common.present(
        "  python -m scripts.hil report " + _shell_quote(output_dir.resolve())
    )
    _common.present(
        "  python -m scripts.hil export " + _shell_quote(output_dir.resolve())
    )
    return 2


def _onboard_export(
    output_dir: _common.Path,
    run_result: int,
    *,
    requested_tier: str = "bronze",
    device: str | None = None,
    route: str = "auto",
    ha_url: str = "",
    output_root: _common.Path | None = None,
    resume_command: str | None = None,
    repo_root: _common.Path | None = None,
    services: OnboardExportServices,
) -> int:
    """Gate the run before offering a local privacy-reviewed export."""
    execution_path = output_dir / "tier-execution.json"
    blockers = services.assess_run_gate(
        output_dir,
        run_result=run_result,
        requested_tier=requested_tier,
        status_exchange=_bronze_status_exchange,
    )
    if execution_path.is_file():
        try:
            execution = _common.json.loads(execution_path.read_text(encoding="utf-8"))
        except OSError, _common.json.JSONDecodeError:
            execution = {}
        routes = (
            execution.get("verified_routes", []) if isinstance(execution, dict) else []
        )
        if isinstance(routes, list):
            observed = sorted(
                route for route in routes if route in {"local_adapter", "active_proxy"}
            )
            _common.present(
                "Observed connected BLE route:",
                ", ".join(observed) if observed else "unknown / not proven",
            )
    if blockers:
        return _stop_on_blockers(
            blockers,
            output_dir,
            requested_tier,
            device,
            route,
            ha_url,
            output_root,
            resume_command,
        )

    _common.present(
        "TEST GATE: PASS (eligible for explicit operator attestation or separate "
        "independent evidence review; not a hardware qualification)."
    )
    report_path = services.write_report(output_dir)
    report_path = report_path.resolve()
    _common.present("Report:", report_path)
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as ex:
        _common.present("Unable to display the generated public report:", ex)
        return 2
    _common.present("Report excerpt (generated from public/report.md):")
    excerpt = report_text[:12000]
    _common.present(excerpt)
    if len(report_text) > len(excerpt):
        _common.present("[report excerpt truncated]")
    _common.present(
        "The verified ZIP is an acquisition snapshot, not a qualification. "
        "Review and tier evaluation happen after explicit import."
    )
    if not (output_dir / "session.json").is_file():
        _common.present("No valid private run is available for export.")
        return 2
    try:
        export_choice = (
            _cli_prompt(
                "Review and create a privacy-safe evidence ZIP now? [y/N]: ",
                choices=("y", "yes", "n", "no"),
                default="n",
            )
            .strip()
            .casefold()
        )
    except EOFError, KeyboardInterrupt:
        return run_result or 2
    if export_choice not in {"y", "yes"}:
        _common.present("No archive created. The private run remains on this machine.")
        return 2
    try:
        services.export_archive(output_dir, confirmed=False)
    except _common.HAAPIError as ex:
        if str(ex) != "Export requires explicit confirmation":
            _common.present("The available run could not be exported:", ex)
            return run_result or 2
    try:
        confirmed = (
            _cli_prompt(
                "Type EXPORT after reviewing the ZIP contents to create it locally: ",
                choices=("EXPORT",),
            ).strip()
            == "EXPORT"
        )
    except EOFError, KeyboardInterrupt:
        return run_result or 2
    if not confirmed:
        _common.present("Export cancelled; no archive created.")
        return 2
    try:
        archive_path = services.export_archive(output_dir, confirmed=True)
        from ..evidence import verify_public_archive

        verify_public_archive(archive_path)
    except _common.HAAPIError as ex:
        _common.present("The reviewed archive could not be created or verified:", ex)
        return 2
    _common.present(
        "Privacy-safe HIL evidence archive written:", archive_path.resolve()
    )
    if services.onboard_import_review(
        archive_path, output_dir, requested_tier, repo_root=repo_root
    ):
        return 0
    return 2
