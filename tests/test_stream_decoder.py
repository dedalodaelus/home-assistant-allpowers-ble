"""Tests for incremental notification recovery."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from custom_components.allpowers_ble.protocol import (
    NotificationStreamDecoder,
    SettingsData,
    StatusData,
    UnknownPacket,
)


def test_fragmented_frame(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()

    assert decoder.feed(status_frame[:3]) == []
    assert decoder.feed(status_frame[3:9]) == []
    packets = decoder.feed(status_frame[9:])

    assert len(packets) == 1
    assert isinstance(packets[0], StatusData)
    assert decoder.buffered_bytes == 0


def test_concatenated_frames(status_frame: bytes, settings_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()

    packets = decoder.feed(status_frame + settings_frame)

    assert [type(packet) for packet in packets] == [StatusData, SettingsData]


def test_leading_noise_is_ignored(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()

    packets = decoder.feed(b"\x00\xffnoise" + status_frame)

    assert len(packets) == 1
    assert decoder.buffered_bytes == 0


def test_partial_header_survives_between_feeds(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()

    assert decoder.feed(b"garbage\xa5") == []
    packets = decoder.feed(status_frame[1:])

    assert len(packets) == 1


def test_single_header_byte_is_retained_without_discard() -> None:
    decoder = NotificationStreamDecoder()

    assert decoder.feed(b"\xa5") == []
    assert decoder.buffered_bytes == 1
    assert decoder.discarded_bytes == 0


def test_invalid_checksum_is_discarded_and_next_frame_recovers(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid = bytearray(status_frame)
    invalid[-1] ^= 1

    packets = decoder.feed(invalid + settings_frame)

    assert len(packets) == 1
    assert isinstance(packets[0], SettingsData)
    assert decoder.discarded_frames == 1


def test_invalid_payload_is_discarded(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_battery = notification_builder(
        0x01,
        bytes((0, 255, 0, 0, 0, 0, 0, 0)),
    )

    packets = decoder.feed(invalid_battery + status_frame)

    assert len(packets) == 1
    assert decoder.discarded_frames == 1


def test_oversized_payload_length_resynchronizes(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes((0xA5, 0x65, 0, 0, 0, 200, 1))

    packets = decoder.feed(invalid_prefix + status_frame)

    assert len(packets) == 1
    assert decoder.discarded_frames == 1


def test_incomplete_admissible_length_recovers_after_two_valid_frames(
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")

    assert decoder.feed(invalid_prefix + status_frame) == []
    assert decoder.buffered_bytes == len(invalid_prefix) + len(status_frame)

    packets = decoder.feed(settings_frame)

    assert [type(packet) for packet in packets] == [StatusData, SettingsData]
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == len(invalid_prefix)
    assert decoder.discarded_frames == 1


def test_incomplete_admissible_length_recovers_two_split_status_frames(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    first_status = bytes.fromhex("A5 65 B1 00 01 08 01 00 32 00 64 00 32 00 78 65")
    second_status = notification_builder(
        0x01,
        bytes((0x03, 62, 0, 155, 0, 44, 0, 90)),
    )
    split = len(second_status) // 2

    first_feed = decoder.feed(invalid_prefix + first_status + second_status[:split])
    assert first_feed == []
    assert decoder.buffered_bytes == len(invalid_prefix) + len(first_status) + split
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0

    recovered = decoder.feed(second_status[split:])
    assert recovered == [
        StatusData(
            dc_enabled=False,
            ac_enabled=False,
            light_enabled=False,
            battery_percent=50,
            input_power_w=100,
            output_power_w=50,
            remaining_minutes=120,
            raw_flags=0,
        ),
        StatusData(
            dc_enabled=True,
            ac_enabled=True,
            light_enabled=False,
            battery_percent=62,
            input_power_w=155,
            output_power_w=44,
            remaining_minutes=90,
            raw_flags=0x03,
        ),
    ]
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == len(invalid_prefix)
    assert decoder.discarded_frames == 1

    next_status = notification_builder(
        0x01,
        bytes((0x10, 41, 0, 75, 0, 25, 0, 60)),
    )
    assert decoder.feed(next_status) == [
        StatusData(
            dc_enabled=False,
            ac_enabled=False,
            light_enabled=True,
            battery_percent=41,
            input_power_w=75,
            output_power_w=25,
            remaining_minutes=60,
            raw_flags=0x10,
        )
    ]
    assert decoder.discarded_bytes == len(invalid_prefix)
    assert decoder.discarded_frames == 1


@pytest.mark.parametrize("invalid_kind", ["checksum", "payload"])
def test_invalid_lookahead_cannot_confirm_early_recovery(
    invalid_kind: str,
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    if invalid_kind == "checksum":
        invalid_candidate = bytearray(status_frame)
        invalid_candidate[-1] ^= 1
        invalid_lookahead = bytes(invalid_candidate)
    else:
        invalid_lookahead = notification_builder(
            0x01,
            bytes((0x13, 101, 0, 44, 0, 22, 0, 90)),
        )

    data = invalid_prefix + status_frame + invalid_lookahead
    assert decoder.feed(data) == []
    assert decoder.buffered_bytes == len(data)
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0


def test_incomplete_extended_payload_with_one_embedded_frame_is_preserved(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    payload = status_frame + bytes(128 - len(status_frame))
    outer_frame = notification_builder(0x99, payload)
    embedded_frame_end = 7 + len(status_frame)

    assert decoder.feed(outer_frame[:embedded_frame_end]) == []
    assert decoder.buffered_bytes == embedded_frame_end

    packets = decoder.feed(outer_frame[embedded_frame_end:])

    assert len(packets) == 1
    assert isinstance(packets[0], UnknownPacket)
    assert packets[0].payload == payload
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0


def test_fragmented_extended_status_does_not_promote_embedded_packets(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    outer_status = bytes((0x00, 50, 0, 0, 0, 0, 0, 120))
    payload = (outer_status + status_frame + settings_frame).ljust(128, b"\x00")
    outer_frame = notification_builder(0x01, payload)
    cut = 7 + len(outer_status) + len(status_frame) + len(settings_frame)

    whole = NotificationStreamDecoder().feed(outer_frame)
    assert len(whole) == 1
    assert isinstance(whole[0], StatusData)
    assert whole[0].battery_percent == 50

    decoder = NotificationStreamDecoder()
    assert decoder.feed(outer_frame[:cut]) == []
    packets = decoder.feed(outer_frame[cut:])

    assert packets == whole
    assert decoder.discarded_frames == 0
    assert decoder.discarded_bytes == 0


def test_recovery_preserves_later_plausible_extended_status(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
    settings_frame: bytes,
) -> None:
    prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    outer_status = bytes((0x00, 50, 0, 0, 0, 0, 0, 120))
    payload = (outer_status + status_frame + settings_frame).ljust(128, b"\x00")
    outer = notification_builder(0x01, payload)
    cut = 7 + len(outer_status) + len(status_frame) + len(settings_frame)

    expected = NotificationStreamDecoder().feed(outer)
    assert len(expected) == 1
    assert isinstance(expected[0], StatusData)
    assert expected[0].battery_percent == 50
    assert NotificationStreamDecoder().feed(prefix + outer) == expected

    decoder = NotificationStreamDecoder()
    assert decoder.feed(prefix + outer[:cut]) == []
    assert decoder.buffered_bytes == len(prefix) + cut

    packets = decoder.feed(outer[cut:])
    assert packets == expected
    assert decoder.discarded_frames == 1
    assert decoder.discarded_bytes == len(prefix)
    assert decoder.buffered_bytes == 0


def test_recovery_does_not_skip_complete_candidate_for_later_pair(
    notification_builder: Callable[[int, bytes], bytes],
    status_frame: bytes,
) -> None:
    prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    later_statuses = [
        notification_builder(0x01, bytes((0x00, battery, 0, 10, 0, 5, 0, 30)))
        for battery in (62, 41)
    ]
    noise = b"\xff" * 5
    data = prefix + status_frame + noise + later_statuses[0] + later_statuses[1]
    assert len(data) < 136

    decoder = NotificationStreamDecoder()
    assert decoder.feed(data) == []
    assert decoder.buffered_bytes == len(data)

    packets = decoder.feed(bytes(136 - len(data)))
    assert len(packets) == 3
    assert all(isinstance(packet, StatusData) for packet in packets)
    assert [
        packet.battery_percent for packet in packets if isinstance(packet, StatusData)
    ] == [
        73,
        62,
        41,
    ]
    assert decoder.discarded_frames == 1
    assert decoder.discarded_bytes == len(prefix) + len(noise) + 136 - len(data)
    assert decoder.buffered_bytes == 0


def test_incomplete_candidate_ignores_non_frame_after_embedded_frame(
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    data = invalid_prefix + status_frame + bytes(8)

    assert decoder.feed(data) == []
    assert decoder.buffered_bytes == len(data)
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0


def test_incomplete_candidate_recovers_at_declared_length(
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    declared_length = 8 + 128
    padding = bytes(declared_length - len(invalid_prefix) - len(status_frame))

    packets = decoder.feed(invalid_prefix + status_frame + padding)

    assert len(packets) == 1
    assert isinstance(packets[0], StatusData)
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == len(invalid_prefix) + len(padding)
    assert decoder.discarded_frames == 1


def test_incomplete_candidate_ignores_oversized_and_truncated_candidates() -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    oversized_candidate = bytes.fromhex("A5 65 00 00 00 C8 01")
    truncated_candidate = bytes.fromhex("A5 65 00 00 00 80 01")
    data = invalid_prefix + oversized_candidate + truncated_candidate

    assert decoder.feed(data) == []
    assert decoder.buffered_bytes == len(data)
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0


@pytest.mark.parametrize(
    "candidate_kind", ["partial_header", "short_status", "short_settings"]
)
def test_incomplete_lookahead_rejects_nonviable_candidates(
    candidate_kind: str,
    settings_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    filler = bytes((0, 255, 0, 0, 0, 0, 0))
    if candidate_kind == "partial_header":
        candidate = b"\xa5\x65"
    elif candidate_kind == "short_status":
        candidate = bytes.fromhex("A5 65 00 00 00 07 01")
    else:
        invalid_candidate = bytearray(settings_frame[:7])
        invalid_candidate[5] = 5
        candidate = bytes(invalid_candidate)

    data = invalid_prefix + filler + candidate

    assert decoder.feed(data) == []
    assert decoder.buffered_bytes == len(data)
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0


def test_recovery_skips_complete_invalid_candidate_for_valid_pair(
    status_frame: bytes,
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    invalid_candidate = bytearray(status_frame)
    invalid_candidate[-1] ^= 1
    later_frames = status_frame + status_frame

    packets = decoder.feed(invalid_prefix + invalid_candidate + later_frames)

    assert [type(packet) for packet in packets] == [StatusData, StatusData]
    assert decoder.discarded_bytes == len(invalid_prefix) + len(invalid_candidate)
    assert decoder.discarded_frames == 1


def test_recovery_skips_incomplete_invalid_status_candidate_for_valid_pair(
    notification_builder: Callable[[int, bytes], bytes],
) -> None:
    decoder = NotificationStreamDecoder()
    invalid_prefix = bytes.fromhex("A5 65 00 00 00 80 01")
    candidate = bytes.fromhex("A5 65 00 00 00 80 01") + bytes(
        (0, 101, 0, 0, 0, 0, 0, 0)
    )
    later_frames = b"".join(
        notification_builder(0x01, bytes((0, battery, 0, 10, 0, 5, 0, 30)))
        for battery in (62, 41)
    )

    packets = decoder.feed(invalid_prefix + candidate + later_frames)

    assert [
        packet.battery_percent for packet in packets if isinstance(packet, StatusData)
    ] == [
        62,
        41,
    ]
    assert decoder.discarded_bytes == len(invalid_prefix) + len(candidate)
    assert decoder.discarded_frames == 1


def test_no_header_clears_buffer() -> None:
    decoder = NotificationStreamDecoder()

    assert decoder.feed(b"not a frame") == []
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == len(b"not a frame")


def test_oversized_noise_chunk_is_bounded_and_recovers(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()
    oversized_noise = b"\x01" * 10_000

    assert decoder.feed(oversized_noise) == []
    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == len(oversized_noise)

    packets = decoder.feed(status_frame)

    assert len(packets) == 1
    assert isinstance(packets[0], StatusData)


def test_buffer_limit_drops_oldest_bytes_and_recovers(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()
    partial_header = status_frame[:1]

    decoder.feed((b"\xff" * 5000) + partial_header)
    assert decoder.buffered_bytes <= 4096
    assert decoder.discarded_bytes > 0

    packets = decoder.feed(status_frame[1:])

    assert len(packets) == 1
    assert isinstance(packets[0], StatusData)


def test_feed_overflow_trims_oldest_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    decoder = NotificationStreamDecoder()
    decoder._buffer.extend(b"\x00" * 4096)

    monkeypatch.setattr(NotificationStreamDecoder, "_drain_buffer", lambda _self: [])

    assert decoder.feed(b"\x01") == []
    assert decoder.buffered_bytes == 4096
    assert decoder.discarded_bytes == 1


def test_reset(status_frame: bytes) -> None:
    decoder = NotificationStreamDecoder()
    decoder.feed(status_frame[:4])
    decoder.feed(b"noise")

    decoder.reset()

    assert decoder.buffered_bytes == 0
    assert decoder.discarded_bytes == 0
    assert decoder.discarded_frames == 0
