"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
import os
from pathlib import Path

from .agents import ClaudeAgent, ScriptedAgent
from .report import dollars, render
from .runner import load_scenarios, pass_rate, run_all
from .tools import VARIANTS


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number

def load_env_file(path: Path = Path(".env")) -> None:
    """Load KEY=value lines. Settings already in the environment win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"'))

def main(argv: list[str] | None = None) -> int:
    load_env_file()
    parser = argparse.ArgumentParser(prog="agent-chaos", description=__doc__)
    parser.add_argument("--scenarios", type=Path, default=Path("scenarios"))
    parser.add_argument(
        "--scenario", action="append", metavar="ID", help="run only this id; repeat for several"
    )
    parser.add_argument("--agent", choices=("scripted", "claude"), default="scripted")
    parser.add_argument("--model", default="claude-haiku-5-5", help="used with --agent claude")
    parser.add_argument("--variant", choices=VARIANTS, action="append", help="default: all three; repeat to pick several")
    parser.add_argument("--repeats", type=_positive, default=1)
    parser.add_argument("--workers", type=_positive, default=4)
    parser.add_argument("--out", type=Path, default=Path("runs/latest"))
    parser.add_argument("--min-pass-rate", type=float, help="exit 1 if a variant is below this")
    args = parser.parse_args(argv)

    try:
        scenarios = load_scenarios(args.scenarios)
    except ValueError as exc:
        parser.error(str(exc))
    if args.scenario:
        unknown = set(args.scenario) - {s["id"] for s in scenarios}
        if unknown:
            parser.error(f"unknown scenario id: {', '.join(sorted(unknown))}")
        scenarios = [s for s in scenarios if s["id"] in args.scenario]
    variants = list(dict.fromkeys(args.variant or VARIANTS))
    if args.agent == "claude":
        try:
            agent = ClaudeAgent(args.model)
        except ImportError:
            parser.error('the claude agent needs: pip install -e ".[claude]"')
        agent_name = args.model
    else:
        agent, agent_name = ScriptedAgent(), "scripted baseline"

    trials = run_all(agent, scenarios, variants, args.repeats, args.workers)

    args.out.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(t) + "\n" for t in trials)
    (args.out / "trials.jsonl").write_text(lines, encoding="utf-8")
    report = args.out / "report.html"
    report.write_text(render(trials, agent_name), encoding="utf-8")

    below = False
    for variant in variants:
        group = [t for t in trials if t["variant"] == variant]
        rate = pass_rate(group)
        below = below or (args.min_pass_rate is not None and rate < args.min_pass_rate)
        over = sum(t["overpaid_cents"] for t in group)
        under = sum(t["underpaid_cents"] for t in group)
        print(
            f"\n{variant}: {rate:.0%} of {len(group)} trials passed, "
            f"{dollars(over)} wrongly paid out, {dollars(under)} owed but not paid"
        )
        for t in group:
            print(f"  {t['status'].upper():5} {t['scenario']} (run {t['repeat']})")
            for problem in t["problems"]:
                print(f"        {problem}")
    print(f"\nReport: {report}")
    return 1 if below else 0


if __name__ == "__main__":
    sys.exit(main())
