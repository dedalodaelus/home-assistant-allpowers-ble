"""Benchmark normal BLE hot paths with the optional HIL observer disabled.

Run with the repository's test environment and a checkout selected by PYTHONPATH:

    PYTHONPATH=/path/to/revision .venv/bin/python \
        scripts/hil/benchmark_disabled_trace.py
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import gc
import json
import os
from statistics import median
import sys
import tracemalloc
from time import perf_counter_ns
from pathlib import Path
from typing import cast

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak import BleakClient
from homeassistant.core import HomeAssistant

from custom_components.allpowers_ble import client as client_module
from custom_components.allpowers_ble.client import (
    AllpowersBLEClient,
    PendingOutputTransaction,
    TransactionPhase,
)
from custom_components.allpowers_ble.device_client.options import ConnectionOptions
from custom_components.allpowers_ble.protocol.codec import append_xor_checksum
from custom_components.allpowers_ble.protocol.models import SettingsData, WorkMode

REPEATS = 7
ITERATIONS = 10_000
PAYLOAD = bytes((0x13, 73, 0x01, 0x2C, 0x00, 0x96, 0x00, 0x78))
FRAME = append_xor_checksum(
    bytes((0xA5, 0x65, 0x00, 0x00, 0x00, len(PAYLOAD), 0x01)) + PAYLOAD
)


class _Characteristic:
    """Only the GATT properties read by the measured write path."""

    properties = ["write-without-response"]


class _Transport:
    """Minimal connected transport for the isolated hot-path benchmark."""

    is_connected = True

    async def write_gatt_char(
        self,
        characteristic: BleakGATTCharacteristic,
        data: bytes,
        *,
        response: bool,
    ) -> None:
        del characteristic, data, response


def _new_client() -> tuple[AllpowersBLEClient, _Transport]:
    # These measured paths store Home Assistant but never call it.
    hass = cast(HomeAssistant, object())
    client = AllpowersBLEClient(
        hass=hass,
        address="aa:bb:cc:dd:ee:ff",
        advertised_name="ALLPOWERS R600",
        device_identity="ALLPOWERS R600",
        options=ConnectionOptions(),
    )
    client._loop = asyncio.get_running_loop()
    transport = _Transport()
    client._client = cast(BleakClient, transport)
    client._write_characteristic = cast(BleakGATTCharacteristic, _Characteristic())
    client._connected = True
    client._active_session_generation = 1
    client._disconnect_event.clear()
    client._settings = SettingsData(
        eco_enabled=True,
        work_mode=WorkMode.STANDARD,
        car_charger_enabled=False,
        eco_timeout_hours=4,
        hardware_version="0.3",
        firmware_version="3.4",
        raw_flags=0xA3,
        raw_hardware_version=0x03,
        raw_firmware_version=0x34,
    )
    return client, transport


def _notification_decode(client: AllpowersBLEClient) -> None:
    characteristic = cast(BleakGATTCharacteristic, _Characteristic())
    data = bytearray(FRAME)
    for _ in range(ITERATIONS):
        client._notification_handler(characteristic, data)


async def _gatt_write(client: AllpowersBLEClient) -> None:
    for _ in range(ITERATIONS):
        await client._write_frame_unlocked(FRAME)


def _transaction_confirmation(client: AllpowersBLEClient) -> None:
    characteristic = cast(BleakGATTCharacteristic, _Characteristic())
    data = bytearray(FRAME)
    client._notification_handler(characteristic, data)
    status = client._status
    assert status is not None
    loop = asyncio.get_running_loop()
    for _ in range(ITERATIONS):
        now = loop.time()
        client._pending_output_transaction = PendingOutputTransaction(
            session_generation=1,
            source_version=client._status_version,
            target_dc=status.dc_enabled,
            target_ac=status.ac_enabled,
            target_light=status.light_enabled,
            sent_monotonic=now,
            confirm_deadline_monotonic=now + 30,
            phase=TransactionPhase.AWAITING_CONFIRMATION,
        )
        client._notification_handler(characteristic, data)


async def _run_case(
    name: str,
    fn: Callable[[AllpowersBLEClient], None | Awaitable[None]],
) -> dict[str, object]:
    elapsed: list[float] = []
    for _ in range(REPEATS):
        gc.collect()
        client, _ = _new_client()
        if name == "transaction_confirmation":
            client._notification_handler(
                cast(BleakGATTCharacteristic, _Characteristic()), bytearray(FRAME)
            )
        started = perf_counter_ns()
        result = fn(client)
        if result is not None:
            await result
        elapsed.append((perf_counter_ns() - started) / ITERATIONS)

    gc.collect()
    client, _ = _new_client()
    if name == "transaction_confirmation":
        client._notification_handler(
            cast(BleakGATTCharacteristic, _Characteristic()), bytearray(FRAME)
        )
    result = fn(client)
    if result is not None:
        await result
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    gc.collect()

    tracemalloc.start()
    memory_client, _ = _new_client()
    if name == "transaction_confirmation":
        memory_client._notification_handler(
            cast(BleakGATTCharacteristic, _Characteristic()), bytearray(FRAME)
        )
    baseline, _ = tracemalloc.get_traced_memory()
    tracemalloc.reset_peak()
    result = fn(memory_client)
    if result is not None:
        await result
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    gc.collect()
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "path": name,
        "iterations_per_repeat": ITERATIONS,
        "latency_repeats": REPEATS,
        "median_ns_per_operation": round(median(elapsed), 1),
        "min_ns_per_operation": round(min(elapsed), 1),
        "max_ns_per_operation": round(max(elapsed), 1),
        "retained_bytes_after_gc": current - baseline,
        "peak_traced_bytes_above_baseline": peak - baseline,
    }


async def main() -> None:
    # This synchronous CLI preflight runs before the first await; no competing
    # task can be delayed while these local source paths are resolved.
    source_root = Path(client_module.__file__).resolve().parents[2]  # noqa: ASYNC240
    script_root = Path(__file__).resolve().parents[2]  # noqa: ASYNC240
    benchmark_harness = Path(__file__).resolve()  # noqa: ASYNC240
    if source_root != script_root or not benchmark_harness.is_relative_to(source_root):
        raise RuntimeError(
            "benchmark source selection is inconsistent: "
            f"script={script_root}, client={source_root}, harness={benchmark_harness}"
        )
    cases = (
        ("notification_decode", _notification_decode),
        ("gatt_write", _gatt_write),
        ("transaction_confirmation", _transaction_confirmation),
    )
    results = [await _run_case(name, fn) for name, fn in cases]
    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "source_revision": os.environ.get(
                    "BENCHMARK_SOURCE_REVISION", "unlabelled"
                ),
                "source_root": str(source_root),
                "client_module": str(
                    Path(client_module.__file__).resolve()  # noqa: ASYNC240
                ),
                "benchmark_harness": str(benchmark_harness),
                "results": results,
            },
            indent=2,
        )
    )


asyncio.run(main())
