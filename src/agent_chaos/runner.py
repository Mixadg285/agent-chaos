"""Load scenarios, run trials in parallel and check the final state."""

from __future__ import annotations

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from .store import Store
from .tools import FAULT_KINDS, TOOL_SPECS, Toolbox

REQUIRED = {"id", "description", "request", "orders", "faults", "expect"}


def load_scenarios(folder: Path) -> list[dict]:
    scenarios = []
    for path in sorted(folder.glob("*.yaml")):
        scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(scenario, dict) or REQUIRED - set(scenario):
            raise ValueError(f"{path}: a scenario needs {', '.join(sorted(REQUIRED))}")
        if set(scenario["expect"]) != {"refunds", "escalations"}:
            raise ValueError(f"{path}: expect needs refunds and escalations")
        # A typo here would silently inject nothing and make the scenario pass.
        for fault in scenario["faults"]:
            if fault.get("kind") not in FAULT_KINDS:
                raise ValueError(f"{path}: unknown fault kind {fault.get('kind')!r}")
            if fault.get("tool") not in {spec["name"] for spec in TOOL_SPECS}:
                raise ValueError(f"{path}: unknown tool {fault.get('tool')!r}")
            if not fault.get("on_calls"):
                raise ValueError(f"{path}: a fault needs on_calls, such as [1]")
        scenarios.append(scenario)
    if not scenarios:
        raise ValueError(f"no .yaml scenarios in {folder}")
    if len({s["id"] for s in scenarios}) != len(scenarios):
        raise ValueError("scenario ids must be unique")
    return scenarios


def check(expected: dict, actual: dict) -> list[str]:
    """Compare exact state. Order of rows does not matter; duplicates do."""

    def rows(state: dict) -> list:
        return sorted((r["order_id"], r["amount_cents"]) for r in state["refunds"])

    problems = []
    if rows(expected) != rows(actual):
        problems.append(f"refunds: expected {rows(expected)}, got {rows(actual)}")
    if sorted(expected["escalations"]) != sorted(actual["escalations"]):
        problems.append(
            f"escalations: expected {expected['escalations']}, got {actual['escalations']}"
        )
    return problems


def money_lost(expected: dict, actual: dict) -> dict:
    """Cents paid beyond, and short of, what each order should have received.

    Counted per order, so overpaying one order never hides underpaying another.
    """

    def paid(state: dict) -> Counter:
        totals = Counter()
        for r in state["refunds"]:
            totals[r["order_id"]] += r["amount_cents"]
        return totals

    should, did = paid(expected), paid(actual)
    # Counter subtraction keeps only the positive differences.
    return {
        "overpaid_cents": sum((did - should).values()),
        "underpaid_cents": sum((should - did).values()),
    }


def run_trial(agent, scenario: dict, variant: str, repeat: int) -> dict:
    store = Store(scenario["orders"])
    request_id = f"{scenario['id']}-{variant}-{repeat}"
    tools = Toolbox(store, scenario["faults"], variant, request_id)
    trial = {
        "scenario": scenario["id"],
        "variant": variant,
        "repeat": repeat,
        "faults": sorted({f["kind"] for f in scenario["faults"]}) or ["none"],
        "message": "",
        "input_tokens": 0,
        "output_tokens": 0,
    }
    started = time.perf_counter()
    try:
        result = agent.run(scenario["request"], tools)
        trial.update(vars(result))
        problems = check(scenario["expect"], store.final_state())
        trial["status"] = "fail" if problems else "pass"
        trial["problems"] = problems
    except Exception as exc:  # one broken trial must not end the run
        trial["status"] = "error"
        trial["problems"] = [f"{type(exc).__name__}: {exc}"]
    trial["seconds"] = round(time.perf_counter() - started, 4)
    trial["final_state"] = store.final_state()
    # Outside the try: money that moved before a crash still counts.
    trial.update(money_lost(scenario["expect"], trial["final_state"]))
    trial["trace"] = tools.trace
    store.close()
    return trial


def run_all(agent, scenarios, variants, repeats: int, workers: int) -> list[dict]:
    jobs = [(agent, s, v, r) for v in variants for s in scenarios for r in range(1, repeats + 1)]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda job: run_trial(*job), jobs))


def pass_rate(trials: list[dict]) -> float:
    return sum(t["status"] == "pass" for t in trials) / len(trials)
