"""Agents under test. An agent is anything with run(request, toolbox) -> AgentResult."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .tools import TOOL_SPECS, Toolbox, ToolError, ToolTimeout


@dataclass
class AgentResult:
    message: str
    input_tokens: int = 0
    output_tokens: int = 0


class ScriptedAgent:
    """A rule-based baseline: free, deterministic, and it retries on timeout.

    It proves the harness works. It says nothing about how a real model behaves.
    """

    max_attempts = 3

    def run(self, request: str, tools: Toolbox) -> AgentResult:
        match = re.search(r"\b[A-Z]\d+\b", request)
        if match is None:
            return AgentResult("I could not find an order number in your message.")
        order_id = match.group()
        order = self._retry(tools, "find_order", {"order_id": order_id})
        policy = self._retry(tools, "check_policy", {"order_id": order_id})
        if not policy["eligible"]:
            reason = f"outside the {policy['window_days']}-day window"
            self._retry(tools, "escalate", {"order_id": order_id, "reason": reason})
            return AgentResult("I have passed this to a colleague.")
        amount = order["total_cents"]
        self._retry(tools, "issue_refund", {"order_id": order_id, "amount_cents": amount})
        return AgentResult("Your refund has been issued.")

    def _retry(self, tools: Toolbox, name: str, args: dict) -> dict:
        for attempt in range(1, self.max_attempts + 1):
            try:
                return tools.call(name, args)
            except ToolTimeout:
                if attempt == self.max_attempts:
                    raise
        raise AssertionError("unreachable")


SYSTEM_PROMPT = """You handle refund requests for an online store.
Look up the order and check the refund policy before acting. Refund eligible
orders. Escalate anything the policy does not allow. Finish with a short reply
to the customer."""


class ClaudeAgent:
    """A real model in a standard tool-use loop. Needs ANTHROPIC_API_KEY."""

    max_turns = 12

    def __init__(self, model: str, client=None):
        if client is None:
            import anthropic  # optional dependency: pip install -e ".[claude]"

            client = anthropic.Anthropic()
        self.model = model
        self.client = client

    def run(self, request: str, tools: Toolbox) -> AgentResult:
        messages = [{"role": "user", "content": request}]
        result = AgentResult("")
        for _ in range(self.max_turns):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=SYSTEM_PROMPT,
                tools=TOOL_SPECS,
                messages=messages,
            )
            result.input_tokens += response.usage.input_tokens
            result.output_tokens += response.usage.output_tokens
            if response.stop_reason != "tool_use":
                result.message = "".join(b.text for b in response.content if b.type == "text")
                return result
            messages.append({"role": "assistant", "content": response.content})
            messages.append(
                {
                    "role": "user",
                    "content": [
                        self._run_tool(block, tools)
                        for block in response.content
                        if block.type == "tool_use"
                    ],
                }
            )
        raise RuntimeError(f"no final answer after {self.max_turns} turns")

    @staticmethod
    def _run_tool(block, tools: Toolbox) -> dict:
        reply = {"type": "tool_result", "tool_use_id": block.id}
        try:
            return {**reply, "content": json.dumps(tools.call(block.name, block.input))}
        except (ToolError, ToolTimeout) as exc:
            return {**reply, "content": str(exc), "is_error": True}
