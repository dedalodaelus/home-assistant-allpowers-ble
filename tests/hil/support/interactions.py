"""Scripted terminal adapter for end-to-end HIL workflows."""

from __future__ import annotations

import builtins
from collections.abc import Callable
import sys

from scripts.hil.interaction import InteractionEvent, InteractionResult


class CallbackInteractionAdapter:
    """Drive prompts from a script while rendering messages like the console."""

    interactive = True

    def __init__(
        self,
        answer: Callable[[InteractionEvent], str | InteractionResult],
        *,
        render_messages: bool = True,
    ) -> None:
        self.answer = answer
        self.render_messages = render_messages
        self.events: list[InteractionEvent] = []

    def interact(self, event: InteractionEvent) -> InteractionResult:
        self.events.append(event)
        if event.kind == "message":
            if self.render_messages:
                stream = sys.stderr if event.destination == "stderr" else sys.stdout
                builtins.print(
                    event.text, end=event.end, file=stream, flush=event.flush
                )
            return InteractionResult()
        answer = self.answer(event)
        return (
            answer
            if isinstance(answer, InteractionResult)
            else InteractionResult(value=answer)
        )
