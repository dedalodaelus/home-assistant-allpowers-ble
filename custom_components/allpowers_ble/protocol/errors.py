"""Protocol-specific exceptions."""

from typing import Literal

StateRejectionReason = Literal[
    "revoked",
    "disconnected",
    "confirmation_pending",
    "confirmation_timed_out",
    "ambiguous_state",
    "stale_telemetry",
    "semantic_validation",
    "unsupported_capability",
]


class ProtocolError(ValueError):
    """Base exception for malformed or unsupported protocol data."""


class FrameTooShortError(ProtocolError):
    """Raised when a frame cannot contain the required envelope."""


class InvalidHeaderError(ProtocolError):
    """Raised when the protocol header is invalid."""


class InvalidLengthError(ProtocolError):
    """Raised when the encoded and actual frame lengths differ."""


class InvalidChecksumError(ProtocolError):
    """Raised when the XOR checksum is invalid."""


class InvalidPayloadError(ProtocolError):
    """Raised when a command payload is malformed."""


class StateUnavailableError(RuntimeError):
    """Raised when a safe write cannot be built from a fresh state snapshot."""

    def __init__(
        self, *args: object, reason: StateRejectionReason | None = None
    ) -> None:
        super().__init__(*args)
        self.reason = reason
