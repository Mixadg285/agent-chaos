# agent-chaos

Chaos testing for AI agents. It runs an agent through scenarios, breaks its
tools on purpose, and checks the final database state with plain code.

## The first failure it catches

An agent issues a refund. The refund succeeds, but the response is lost. The
agent sees a timeout, retries, and the customer is paid twice.

| Scenario | naive tools | idempotent tools |
| --- | --- | --- |
| No fault | pass | pass |
| Timeout after the refund commits | **fail: refunded twice** | pass |
| Timeout before the refund commits | pass | pass |
| Order outside the refund policy | pass | pass |

These results come from the scripted baseline agent, which always retries on
timeout. They show that the harness works, not how any real model behaves.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
agent-chaos          # runs both variants; no API key needed
pytest
```

Open `runs/latest/report.html` for pass rates and traces. The raw data is in
`runs/latest/trials.jsonl`.

To test a real model (this costs money):

```bash
pip install -e ".[claude]"
export ANTHROPIC_API_KEY=...
agent-chaos --agent claude --repeats 10
```

## How it works

```
scenario.yaml -> runner -> agent -> toolbox (faults injected here) -> store
                    |                                                   |
                    +--------- checker compares the final state <-------+
```

| File | Job |
| --- | --- |
| `store.py` | Orders, refunds and escalations in SQLite, one database per trial |
| `tools.py` | Tool definitions, fault injection, trace recording |
| `agents.py` | The scripted baseline and a Claude tool-use loop |
| `runner.py` | Loads scenarios, runs trials in parallel, checks results |
| `report.py` | The HTML report |

Each trace step records both what really happened and what the agent saw.

## Design decisions

- **Exact state checks, no AI judge.** "Refunded exactly once" is a database
  fact, so code can decide it.
- **The tool layer owns the idempotency key.** A model could invent a new key
  when it retries, which would defeat the protection.
- **One refund per order per customer request.** The key is request + order, so
  a retry with a different amount is rejected. The cost: one request cannot
  issue two partial refunds on the same order.
- **"Never retry" is not a fix.** The timeout-before-commit scenario fails any
  agent that gives up.
- **SQLite for now.** It needs no setup and gives each trial a clean database.
  Postgres becomes worthwhile when testing concurrent agents on shared data.

## Add a scenario

Copy a file in `scenarios/`, give it a new `id`, and edit the orders, faults and
expected final state. Fault kinds: `timeout_before_commit`,
`timeout_after_commit`. `on_calls: [1]` means the first call to that tool.

## Roadmap

- [ ] Faults: stale reads, prompt injection in order notes
- [ ] Grow to 20 scenarios
- [ ] Results from real models, with confidence intervals
- [ ] Web trace viewer
