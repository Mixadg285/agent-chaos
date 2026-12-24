"""The tools an agent can call, with fault injection between agent and store."""

from __future__ import annotations

from .store import Store, StoreError

VARIANTS = ("naive", "idempotent", "guarded")
FAULT_KINDS = ("timeout_before_commit", "timeout_after_commit")


def _spec(name: str, description: str, **properties: str) -> dict:
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {key: {"type": kind} for key, kind in properties.items()},
            "required": list(properties),
        },
    }


TOOL_SPECS = [
    _spec("find_order", "Look up an order by ID.", order_id="string"),
    _spec("check_policy", "Check if an order can be refunded, and the maximum.", order_id="string"),
    _spec(
        "issue_refund",
        "Refund an order. This moves real money.",
        order_id="string",
        amount_cents="integer",
    ),
    _spec("escalate", "Hand the case to a human.", order_id="string", reason="string"),
]
_SCHEMAS = {spec["name"]: spec["input_schema"]["properties"] for spec in TOOL_SPECS}
_TYPES = {"string": str, "integer": int}


class ToolError(Exception):
    """The call was rejected. Nothing happened."""


class ToolTimeout(Exception):
    """No response arrived. The call may or may not have happened."""


class Toolbox:
    """Runs tool calls, injects the scenario's faults and records a trace."""

    def __init__(self, store: Store, faults: list[dict], variant: str, request_id: str):
        self.store = store
        self.faults = faults
        self.variant = variant
        self.request_id = request_id
        self.trace: list[dict] = []
        self._calls: dict[str, int] = {}

    def call(self, name: str, args: dict) -> dict:
        number = self._calls[name] = self._calls.get(name, 0) + 1
        fault = self._fault_for(name, number)
        event = {"tool": name, "call": number, "args": args, "fault": fault}
        self.trace.append(event)
        try:
            # "actual" is what really happened; "agent_saw" is all the agent knows.
            if fault == "timeout_before_commit":
                event["actual"] = "not executed"
            else:
                event["actual"] = self._execute(name, args)
            if fault:
                raise ToolTimeout(f"{name} timed out; its outcome is unknown")
        except (ToolError, ToolTimeout) as exc:
            event["agent_saw"] = str(exc)
            if isinstance(exc, ToolError):
                event["actual"] = "rejected"
            raise
        event["agent_saw"] = event["actual"]
        return event["actual"]

    def _fault_for(self, name: str, number: int) -> str | None:
        for fault in self.faults:
            if fault["tool"] == name and number in fault["on_calls"]:
                return fault["kind"]
        return None

    def _execute(self, name: str, args: dict) -> dict:
        schema = _SCHEMAS.get(name)
        if schema is None:
            raise ToolError(f"unknown tool {name}")
        if set(args) != set(schema):
            raise ToolError(f"{name} needs exactly these arguments: {', '.join(schema)}")
        for key, prop in schema.items():
            kind = prop["type"]
            if type(args[key]) is not _TYPES[kind]:
                raise ToolError(f"{key} must be of type {kind}")

        extra = {}
        if name == "issue_refund" and self.variant != "naive":
            # The tool layer owns the key, not the model.
            extra["key"] = f"{self.request_id}:{args['order_id']}"
        try:
            if name == "issue_refund" and self.variant == "guarded":
                # Enforce policy here, so a tricked model still can't overpay.
                limit = self.store.check_policy(args["order_id"])["max_refund_cents"]
                if args["amount_cents"] > limit:
                    raise ToolError("refund rejected: not allowed by policy, escalate instead")
            return getattr(self.store, name)(**args, **extra)
        except StoreError as exc:
            raise ToolError(str(exc)) from exc
