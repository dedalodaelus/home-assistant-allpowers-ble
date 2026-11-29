"""Tests for incremental notification recovery."""

from __future__ import annotations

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
    notification_builder,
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


def test_incomplete_extended_payload_with_one_embedded_frame_is_preserved(
    notification_builder,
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


def test_feed_overflow_trims_oldest_bytes(monkeypatch) -> None:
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
