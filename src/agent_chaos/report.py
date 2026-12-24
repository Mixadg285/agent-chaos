"""Write one self-contained HTML report."""

from __future__ import annotations

import json
from html import escape

from .runner import pass_rate

STYLE = """
:root { color-scheme: light dark; }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 60rem; margin: 2rem auto; padding: 0 1rem; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; margin: 1rem 0 2rem; }
th, td { text-align: left; padding: .5rem .75rem; border-bottom: 1px solid #8886; }
details { border: 1px solid #8886; border-radius: 6px; padding: .5rem .75rem; margin: .5rem 0; }
summary { cursor: pointer; }
pre { overflow-x: auto; font-size: .85rem; }
.pass { color: light-dark(#176b3a, #6fd39a); }
.fail, .error { color: light-dark(#b3261e, #ff9b92); font-weight: 600; }
"""

MONEY = {
    "overpaid_cents": "Wrongly paid out",
    "underpaid_cents": "Owed but not paid",
}


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def _summary(trials: list[dict], variants: list[str]) -> str:
    """Pass rate next to money, per variant. Equal pass rates can hide unequal damage."""
    groups = [[t for t in trials if t["variant"] == v] for v in variants]
    # Each row is a list of (text, is_bad) cells, one per variant.
    rows = {"Pass rate": [(f"{pass_rate(g):.0%}", pass_rate(g) < 1) for g in groups]}
    for key, label in MONEY.items():
        totals = [sum(t[key] for t in g) for g in groups]
        rows[label] = [(dollars(cents), cents > 0) for cents in totals]

    head = "".join(f"<th>{escape(v)}</th>" for v in variants)
    body = ""
    for name, cells in rows.items():
        body += f"<tr><td>{escape(name)}</td>"
        body += "".join(f'<td class="{"fail" if bad else "pass"}">{text}</td>' for text, bad in cells)
        body += "</tr>"
    return f'<div class="scroll"><table><tr><th></th>{head}</tr>{body}</table></div>'


def _rates(trials: list[dict], variants: list[str], label: str, groups: dict) -> str:
    """One pass-rate table. groups maps a row name to a test on a trial."""
    head = "".join(f"<th>{escape(v)}</th>" for v in variants)
    body = ""
    for name, belongs in groups.items():
        body += f"<tr><td>{escape(name)}</td>"
        for variant in variants:
            cell = [t for t in trials if t["variant"] == variant and belongs(t)]
            passed = sum(t["status"] == "pass" for t in cell)
            css = "pass" if passed == len(cell) else "fail"
            body += f'<td class="{css}">{passed}/{len(cell)} ({pass_rate(cell):.0%})</td>'
        body += "</tr>"
    return (
        f'<div class="scroll"><table><tr><th>{escape(label)}</th>{head}</tr>{body}</table></div>'
    )


def render(trials: list[dict], agent_name: str) -> str:
    variants = list(dict.fromkeys(t["variant"] for t in trials))
    kinds = list(dict.fromkeys(k for t in trials for k in t["faults"]))
    names = list(dict.fromkeys(t["scenario"] for t in trials))
    by_fault = {k: (lambda t, k=k: k in t["faults"]) for k in kinds}
    by_scenario = {n: (lambda t, n=n: t["scenario"] == n) for n in names}
    tokens = sum(t["input_tokens"] + t["output_tokens"] for t in trials)

    traces = ""
    for t in sorted(trials, key=lambda t: t["status"] == "pass"):
        title = f"{t['variant']} / {t['scenario']} / run {t['repeat']}"
        problems = "".join(f"<p>{escape(p)}</p>" for p in t["problems"])
        problems += "".join(
            f"<p>{label}: {dollars(t[key])}</p>" for key, label in MONEY.items() if t[key]
        )
        traces += (
            f'<details><summary><span class="{t["status"]}">{t["status"].upper()}</span> '
            f"{escape(title)}</summary>{problems}<p>Agent said: {escape(t['message'] or '-')}</p>"
            f"<pre>{escape(json.dumps(t['trace'], indent=2))}</pre></details>"
        )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent reliability report</title><style>{STYLE}</style></head><body>
<h1>Agent reliability report</h1>
<p>Agent: {escape(agent_name)}. {len(trials)} trials, {tokens:,} tokens.</p>
<h2>Summary</h2>
<p>Pass rate counts trials. The money rows count refunds paid beyond what each
scenario expects, and refunds a customer was owed but did not get.</p>
{_summary(trials, variants)}
<h2>Pass rate by fault</h2>{_rates(trials, variants, "Fault", by_fault)}
<h2>Pass rate by scenario</h2>{_rates(trials, variants, "Scenario", by_scenario)}
<h2>Traces</h2>{traces}
</body></html>
"""
