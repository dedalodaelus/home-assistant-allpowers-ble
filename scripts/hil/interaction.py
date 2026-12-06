"""Typed boundary between HIL execution decisions and terminal I/O."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from collections.abc import Iterator
import sys
from typing import IO, Literal, Protocol


@dataclass(frozen=True)
class InteractionEvent:
    """One presentation or input request emitted by an HIL workflow."""

    kind: Literal["message", "prompt"]
    text: str
    destination: Literal["stdout", "stderr"] = "stdout"
    end: str = "\n"
    flush: bool = False
    choices: tuple[str, ...] = ()
    default: str | None = None
    sensitive: bool = False


@dataclass(frozen=True)
class InteractionResult:
    """Typed response to a prompt; cancellation is distinct from an empty answer."""

    value: str | None = None
    cancelled: bool = False


class InteractionAdapter(Protocol):
    """Render presentation events and return prompt responses."""

    @property
    def interactive(self) -> bool: ...

    def interact(self, event: InteractionEvent) -> InteractionResult: ...


_ACTIVE_ADAPTER: ContextVar[InteractionAdapter | None] = ContextVar(
    "hil_interaction_adapter", default=None
)


@contextmanager
def use_interaction(
    adapter: InteractionAdapter | None,
) -> Iterator[None]:
    """Temporarily route CLI events through an injected adapter."""
    if adapter is None:
        yield
        return
    token: Token[InteractionAdapter | None] = _ACTIVE_ADAPTER.set(adapter)
    try:
        yield
    finally:
        _ACTIVE_ADAPTER.reset(token)


def _adapter() -> InteractionAdapter:
    adapter = _ACTIVE_ADAPTER.get()
    if adapter is not None:
        return adapter
    from .console_interaction import CONSOLE_ADAPTER

    return CONSOLE_ADAPTER


def interaction_available() -> bool:
    """Whether the selected adapter can conduct an interactive workflow."""
    return _adapter().interactive


def present(
    *values: object,
    sep: str | None = " ",
    end: str = "\n",
    file: IO[str] | None = None,
    flush: bool = False,
) -> None:
    """Emit output using print-compatible spacing and stream selection."""
    destination: Literal["stdout", "stderr"] = (
        "stderr" if file is sys.stderr else "stdout"
    )
    _adapter().interact(
        InteractionEvent(
            kind="message",
            text=(" " if sep is None else sep).join(str(value) for value in values),
            destination=destination,
            end=end,
            flush=flush,
        )
    )


def prompt_text(
    message: str,
    *,
    choices: tuple[str, ...] = (),
    default: str | None = None,
    sensitive: bool = False,
) -> str:
    """Request text input while preserving EOF and keyboard-interrupt handling."""
    result = _adapter().interact(
        InteractionEvent(
            kind="prompt",
            text=message,
            choices=choices,
            default=default,
            sensitive=sensitive,
        )
    )
    if result.cancelled:
        raise EOFError
    return result.value or ""
