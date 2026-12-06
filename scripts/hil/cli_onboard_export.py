"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import cli as _cli


def _onboard_export(
    output_dir: _cli.Path,
    run_result: int,
    *,
    requested_tier: str = "bronze",
    device: str | None = None,
    route: str = "auto",
    ha_url: str = "",
    output_root: _cli.Path | None = None,
    resume_command: str | None = None,
    repo_root: _cli.Path | None = None,
) -> int:
    """Gate the run before offering a local privacy-reviewed export."""
    execution_path = output_dir / "tier-execution.json"
    blockers = _cli.assess_run_gate(
        output_dir,
        run_result=run_result,
        requested_tier=requested_tier,
        status_exchange=_cli._bronze_status_exchange,
    )
    if execution_path.is_file():
        try:
            execution = _cli.json.loads(execution_path.read_text(encoding="utf-8"))
        except OSError, _cli.json.JSONDecodeError:
            execution = {}
        routes = (
            execution.get("verified_routes", []) if isinstance(execution, dict) else []
        )
        if isinstance(routes, list):
            observed = sorted(
                route for route in routes if route in {"local_adapter", "active_proxy"}
            )
            _cli.present(
                "Observed connected BLE route:",
                ", ".join(observed) if observed else "unknown / not proven",
            )
    if blockers:
        _cli.present("\nTEST GATE: FAILED — onboarding stopped before export.")
        for blocker in blockers:
            _cli.present(
                f"  {blocker['step_id']}: {blocker['outcome']} — "
                f"{blocker['reason']}\n    Evidence: {blocker['evidence']}"
            )
        _cli.present(
            "No ZIP export prompt, import, review, or PR guidance was started. "
            "Private evidence remains local."
        )
        if resume_command is not None and requested_tier == "platinum":
            try:
                _, checkpoint = _cli.load_scenario_checkpoint(output_dir)
            except _cli.HAAPIError:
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
                _cli.present("To resume the existing Platinum soak, run:")
                _cli.present(resume_command)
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
        _cli.present(
            "\nTo diagnose and rerun after addressing the reported requirement:"
        )
        _cli.present("  " + _cli._shell_join(doctor))
        _cli.present("  " + _cli._shell_join(rerun))
        _cli.present(
            "  python -m scripts.hil report " + _cli._shell_quote(output_dir.resolve())
        )
        _cli.present(
            "  python -m scripts.hil export " + _cli._shell_quote(output_dir.resolve())
        )
        return 2

    _cli.present(
        "TEST GATE: PASS (eligible for explicit operator attestation or separate "
        "independent evidence review; not a hardware qualification)."
    )
    report_path = _cli.write_report(output_dir)
    report_path = report_path.resolve()
    _cli.present("Report:", report_path)
    try:
        report_text = report_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as ex:
        _cli.present("Unable to display the generated public report:", ex)
        return 2
    _cli.present("Report excerpt (generated from public/report.md):")
    excerpt = report_text[:12000]
    _cli.present(excerpt)
    if len(report_text) > len(excerpt):
        _cli.present("[report excerpt truncated]")
    _cli.present(
        "The verified ZIP is an acquisition snapshot, not a qualification. "
        "Review and tier evaluation happen after explicit import."
    )
    if not (output_dir / "session.json").is_file():
        _cli.present("No valid private run is available for export.")
        return 2
    try:
        export_choice = (
            _cli._cli_prompt(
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
        _cli.present("No archive created. The private run remains on this machine.")
        return 2
    try:
        _cli.export_archive(output_dir, confirmed=False)
    except _cli.HAAPIError as ex:
        if str(ex) != "Export requires explicit confirmation":
            _cli.present("The available run could not be exported:", ex)
            return run_result or 2
    try:
        confirmed = (
            _cli._cli_prompt(
                "Type EXPORT after reviewing the ZIP contents to create it locally: ",
                choices=("EXPORT",),
            ).strip()
            == "EXPORT"
        )
    except EOFError, KeyboardInterrupt:
        return run_result or 2
    if not confirmed:
        _cli.present("Export cancelled; no archive created.")
        return 2
    try:
        archive_path = _cli.export_archive(output_dir, confirmed=True)
        from .evidence import verify_public_archive

        verify_public_archive(archive_path)
    except _cli.HAAPIError as ex:
        _cli.present("The reviewed archive could not be created or verified:", ex)
        return 2
    _cli.present("Privacy-safe HIL evidence archive written:", archive_path.resolve())
    if _cli._onboard_import_review(
        archive_path, output_dir, requested_tier, repo_root=repo_root
    ):
        return 0
    return 2
