"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import cli as _cli


def _execute_output_suite(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    environment: dict[str, _cli.Any],
    output_dir: _cli.Path,
    run_id: str,
) -> int:
    from .outputs import _execute_output_suite as execute_suite

    return execute_suite(
        api, args, device, environment, output_dir, run_id, _cli._suite_services()
    )


def _execute_settings_write(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    output_dir: _cli.Path,
    run_id: str,
    scenario: _cli.Any,
    key: str,
    entity_id: str,
    target: str,
    expected_pre_state: str,
    generation: int,
    trace_name: str,
    on_update: _cli.Callable[[dict[str, _cli.Any]], None],
) -> dict[str, _cli.Any]:
    from .settings import _execute_settings_write as execute_write

    return execute_write(
        api,
        args,
        device,
        output_dir,
        run_id,
        scenario,
        key,
        entity_id,
        target,
        expected_pre_state,
        generation,
        trace_name,
        on_update,
        _cli._suite_services(),
    )


def _execute_settings_suite(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    output_dir: _cli.Path,
    run_id: str,
) -> int:
    from .settings import _execute_settings_suite as execute_suite

    return execute_suite(api, args, device, output_dir, run_id, _cli._suite_services())


def _execute_recovery_suite(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    output_dir: _cli.Path,
    run_id: str,
    resume_state: dict[str, _cli.Any] | None = None,
) -> int:
    from .recovery import _execute_recovery_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, _cli._suite_services(), resume_state
    )


def _execute_soak_suite(
    api: _cli.HAClient,
    args: _cli.argparse.Namespace,
    device: _cli.Device,
    output_dir: _cli.Path,
    run_id: str,
    resume_state: dict[str, _cli.Any] | None = None,
) -> int:
    from .soak import _execute_soak_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, _cli._suite_services(), resume_state
    )
