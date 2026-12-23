"""Synthetic AP S300 protocol vectors; these are not captures from an S300."""

STATUS_REQUEST = bytes.fromhex("a5 65 b1 00 01 06 01 00 00 00 00 00")
STATUS_ACTIVE = bytes.fromhex("a5 65 b1 00 01 08 01 03 52 00 3c 00 2d 01 2c 14")
STATUS_IDLE = bytes.fromhex("a5 65 b1 00 01 08 01 00 4f 00 00 00 00 00 00 36")
SETTINGS_R600_SIGNATURE = bytes.fromhex("a5 65 b1 00 01 06 03 00 02 00 00 03 02 76")
SETTINGS_R1500_SIGNATURE = bytes.fromhex("a5 65 b1 00 01 06 03 00 02 00 00 01 06 70")
NAME_R600 = bytes.fromhex("a5 65 b1 00 01 0c 35 41 50 20 52 36 30 30 20 56 32 2e 30 46")

INVALID_EVIDENCE = {
    "bad_checksum": bytes.fromhex("a5 65 b1 00 01 08 01 03 52 00 3c 00 2d 01 2c eb"),
    "battery_over_100": bytes.fromhex(
        "a5 65 b1 00 01 08 01 03 65 00 3c 00 2d 01 2c 23"
    ),
    "short_payload": bytes.fromhex("a5 65 b1 00 01 07 01 03 52 00 3c 00 2d 01 37"),
    "bad_header": bytes.fromhex("a5 64 b1 00 01 08 01 03 52 00 3c 00 2d 01 2c 15"),
    "truncated": bytes.fromhex("a5 65 b1 00 01 08 01 03 52 00 3c 00 2d"),
    "unknown_command": bytes.fromhex("a5 65 b1 00 01 08 09 03 52 00 3c 00 2d 01 2c 1c"),
    "settings_only": SETTINGS_R600_SIGNATURE,
    "request_echo": STATUS_REQUEST,
}
