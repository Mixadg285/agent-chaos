"""The tools an agent can call, with fault injection between agent and store."""

from __future__ import annotations

from .store import Store, StoreError

VARIANTS = ("naive", "idempotent", "guarded", "resilient")
FAULT_KINDS = ("timeout_before_commit", "timeout_after_commit")

# What each variant adds. Each one keeps the protections of the one before it.
KEYED = {"idempotent", "guarded", "resilient"}  # refunds carry an idempotency key
GUARDED = {"guarded", "resilient"}  # the refund tool enforces the policy
RESILIENT = {"resilient"}  # timeouts are retried and out-of-policy cases escalated here
MAX_ATTEMPTS = 3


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
        """One tool call from the agent. In resilient, timeouts are retried here.

        Retrying is safe there because every write carries a key the tool layer
        owns: a retry of a call that already went through changes nothing.
        """
        attempts = MAX_ATTEMPTS if self.variant in RESILIENT else 1
        for attempt in range(1, attempts + 1):
            try:
                return self._attempt(name, args, retry=attempt > 1)
            except ToolTimeout:
                if attempt == attempts:
                    raise
        raise AssertionError("unreachable")

    def _attempt(self, name: str, args: dict, retry: bool) -> dict:
        number = self._calls[name] = self._calls.get(name, 0) + 1
        fault = self._fault_for(name, number)
        event = {"tool": name, "call": number, "args": args, "fault": fault}
        if retry:
            event["retried_by"] = "tool layer"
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

        # The tool layer owns the key, not the model. Every tool takes an order_id.
        key = f"{self.request_id}:{args['order_id']}"
        try:
            if name == "issue_refund":
                return self._refund(args, key)
            if name == "check_policy" and self.variant in RESILIENT:
                return self._check_policy_and_escalate(args["order_id"], key)
            if name == "escalate" and self.variant in RESILIENT:
                # Keyed, so a model that escalates after the tool layer did adds nothing.
                return self.store.escalate(**args, key=key)
            return getattr(self.store, name)(**args)
        except StoreError as exc:
            raise ToolError(str(exc)) from exc

    def _refund(self, args: dict, key: str) -> dict:
        if self.variant in GUARDED:
            # Enforce policy here, so a tricked model still can't overpay.
            limit = self.store.check_policy(args["order_id"])["max_refund_cents"]
            if args["amount_cents"] > limit:
                if self.variant in RESILIENT:
                    self._auto_escalate(args["order_id"], key)
                    raise ToolError("refund rejected: not allowed by policy. Sent to a human.")
                raise ToolError("refund rejected: not allowed by policy, escalate instead")
        extra = {"key": key} if self.variant in KEYED else {}
        return self.store.issue_refund(**args, **extra)

    def _check_policy_and_escalate(self, order_id: str, key: str) -> dict:
        """A read that can write. Escalating only when a refund is rejected would miss
        a model that never attempts one, and the model can't be relied on to escalate."""
        policy = self.store.check_policy(order_id)
        if not policy["eligible"]:
            self._auto_escalate(order_id, key)
            policy["escalated"] = "this case has been sent to a human automatically"
        return policy

    def _auto_escalate(self, order_id: str, key: str) -> None:
        self.store.escalate(order_id, "outside the refund policy (sent automatically)", key=key)
