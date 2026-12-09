"""Console renderer/input adapter for the typed HIL interaction contract."""

from __future__ import annotations

import builtins
import getpass
import sys
from typing import IO

from .interaction import InteractionAdapter, InteractionEvent, InteractionResult


class ConsoleInteractionAdapter:
    """Preserve the existing terminal output and prompt behavior."""

    @property
    def interactive(self) -> bool:
        return sys.stdin.isatty()

    def interact(self, event: InteractionEvent) -> InteractionResult:
        if event.kind == "message":
            stream: IO[str] = (
                sys.stderr if event.destination == "stderr" else sys.stdout
            )
            builtins.print(event.text, end=event.end, file=stream, flush=event.flush)
            return InteractionResult()
        if event.sensitive:
            return InteractionResult(getpass.getpass(event.text))
        return InteractionResult(builtins.input(event.text))


CONSOLE_ADAPTER: InteractionAdapter = ConsoleInteractionAdapter()
