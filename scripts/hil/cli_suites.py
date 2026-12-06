"""Extracted HIL CLI implementation helpers."""

from __future__ import annotations

from . import cli_common as _common
from .cli_capture import _suite_services


def _execute_output_suite(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    environment: dict[str, _common.Any],
    output_dir: _common.Path,
    run_id: str,
    *,
    suite_services_factory: _common.Callable[
        [], _common.SuiteServices
    ] = _suite_services,
) -> int:
    from .outputs import _execute_output_suite as execute_suite

    return execute_suite(
        api, args, device, environment, output_dir, run_id, suite_services_factory()
    )


def _execute_settings_write(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    output_dir: _common.Path,
    run_id: str,
    scenario: _common.Any,
    key: str,
    entity_id: str,
    target: str,
    expected_pre_state: str,
    generation: int,
    trace_name: str,
    on_update: _common.Callable[[dict[str, _common.Any]], None],
    *,
    suite_services_factory: _common.Callable[
        [], _common.SuiteServices
    ] = _suite_services,
) -> dict[str, _common.Any]:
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
        suite_services_factory(),
    )


def _execute_settings_suite(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    output_dir: _common.Path,
    run_id: str,
    *,
    suite_services_factory: _common.Callable[
        [], _common.SuiteServices
    ] = _suite_services,
) -> int:
    from .settings import _execute_settings_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, suite_services_factory()
    )


def _execute_recovery_suite(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    output_dir: _common.Path,
    run_id: str,
    resume_state: dict[str, _common.Any] | None = None,
    *,
    suite_services_factory: _common.Callable[
        [], _common.SuiteServices
    ] = _suite_services,
) -> int:
    from .recovery import _execute_recovery_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, suite_services_factory(), resume_state
    )


def _execute_soak_suite(
    api: _common.HAClient,
    args: _common.argparse.Namespace,
    device: _common.Device,
    output_dir: _common.Path,
    run_id: str,
    resume_state: dict[str, _common.Any] | None = None,
    *,
    suite_services_factory: _common.Callable[
        [], _common.SuiteServices
    ] = _suite_services,
) -> int:
    from .soak import _execute_soak_suite as execute_suite

    return execute_suite(
        api, args, device, output_dir, run_id, suite_services_factory(), resume_state
    )
