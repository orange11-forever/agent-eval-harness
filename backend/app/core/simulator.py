"""Replay reproducible user personas one public message at a time."""

from __future__ import annotations

from collections.abc import Sequence
from time import perf_counter
from typing import Literal, Protocol

from pydantic import JsonValue

from .tracer import record_prompt, record_response, user_turn


class AgentSession(Protocol):
    async def respond(self, message: str) -> JsonValue:
        """Handle one user turn, retaining any conversation state on this session."""


class UserSimulator:
    """The script supplies each persona's behavior, including clarifications and follow-ups."""

    def __init__(
        self, persona: Literal["normal", "ambiguous", "boundary"], turns: Sequence[str]
    ):
        self.persona = persona
        self.turns = tuple(turns)

    async def converse(self, agent: AgentSession) -> JsonValue:
        output = None
        for number, message in enumerate(self.turns, start=1):
            with user_turn(number):
                record_prompt(message, actor=f"user:{self.persona}")
                started = perf_counter()
                reply = await agent.respond(message)
                output = record_response(
                    reply, duration_ms=(perf_counter() - started) * 1000
                )
        return output
