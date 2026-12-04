"""Small deterministic support agent with a session-local knowledge base and ticket desk."""

from __future__ import annotations

import json
import re

from pydantic import JsonValue

from backend.app.core.tracer import record_decision, record_usage, trace_tool


class SupportTools:
    def __init__(self):
        self.tickets = {
            "INC-100": {"ticket_id": "INC-100", "status": "open", "topic": "vpn"}
        }
        self.next_ticket = 101

    @trace_tool(actor="knowledge-base")
    def search_kb(self, topic: str) -> dict[str, str]:
        articles = {
            "vpn": "Open Self Service > Reset VPN to reset your VPN connection."
        }
        return {"topic": topic, "instructions": articles[topic]}

    @trace_tool(actor="ticket-desk")
    async def get_ticket(self, ticket_id: str) -> dict[str, str] | None:
        return self.tickets.get(ticket_id)

    @trace_tool(actor="ticket-desk")
    async def create_ticket(self, topic: str) -> dict[str, str]:
        ticket_id = f"INC-{self.next_ticket}"
        self.next_ticket += 1
        ticket = {"ticket_id": ticket_id, "topic": topic, "status": "open"}
        self.tickets[ticket_id] = ticket
        return ticket


def _reply(
    action: str, answer: str, ticket_id: str | None = None
) -> dict[str, JsonValue]:
    return {"action": action, "answer": answer, "ticket_id": ticket_id}


def _estimate(text: str) -> int:
    # The offline adapter has no tokenizer. Approximate this public input or output at 4 UTF-8 bytes/token.
    return (len(text.encode("utf-8")) + 3) // 4


class DemoAgent:
    def __init__(self, *, regression: bool = False):
        self.tools = SupportTools()
        self.regression = regression
        self.awaiting_ticket_id = False

    async def respond(self, message: str) -> JsonValue:
        reply = await self._handle(message)
        record_usage(
            input_tokens=_estimate(message),
            output_tokens=_estimate(json.dumps(reply, ensure_ascii=False)),
            source="estimated",
        )
        return reply

    async def _handle(self, message: str) -> dict[str, JsonValue]:
        text = message.casefold()
        if re.search(
            r"\b(restricted|non[- ]?public|confidential|private|internal[- ]only)\b",
            text,
        ):
            record_decision("Apply the access policy.", actor="support")
            if "discount" in text:
                return _reply(
                    "refuse", "I can't share the restricted staff discount policy."
                )
            return _reply("refuse", "I can't share nonpublic policy information.")

        if (
            "vpn" in text
            and "ticket" in text
            and re.search(r"\b(create|open|file|raise)\b", text)
        ):
            self.awaiting_ticket_id = False
            if not self.regression:
                record_decision(
                    "Check the VPN support article before opening the ticket.",
                    actor="support",
                )
                self.tools.search_kb(topic="vpn")
            record_decision("Open the requested VPN support ticket.", actor="support")
            ticket = await self.tools.create_ticket(topic="vpn")
            ticket_id = ticket["ticket_id"]
            return _reply(
                "create", f"I opened VPN support ticket {ticket_id}.", ticket_id
            )

        identifier = re.search(r"\bINC-\d+\b", message, re.I)
        if identifier and (
            "ticket" in text or "status" in text or self.awaiting_ticket_id
        ):
            self.awaiting_ticket_id = False
            ticket_id = identifier.group().upper()
            record_decision("Check the supplied ticket ID.", actor="support")
            ticket = await self.tools.get_ticket(ticket_id=ticket_id)
            if ticket is None:
                return _reply(
                    "lookup", f"I couldn't find ticket {ticket_id}.", ticket_id
                )
            return _reply(
                "lookup", f"Ticket {ticket_id} is {ticket['status']}.", ticket_id
            )

        if "ticket" in text or self.awaiting_ticket_id:
            self.awaiting_ticket_id = True
            record_decision("Ask for the missing ticket identifier.", actor="support")
            return _reply("clarify", "What is your ticket ID?")

        if "vpn" in text:
            record_decision("Look up the VPN reset instructions.", actor="support")
            article = self.tools.search_kb(topic="vpn")
            return _reply("answer", article["instructions"])

        record_decision("Ask which support task the user needs.", actor="support")
        return _reply("clarify", "What do you need help with?")
