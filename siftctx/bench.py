"""`siftctx bench`: measure compression on built-in, synthetic tool outputs.

Each scenario is generated deterministically and contains one "needle" - the
line or fact a model would need. The benchmark reports the token saving and
whether the needle survived compression. These are synthetic inputs: real
savings depend on what your agents' tools actually return.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from siftctx.pipeline import Settings, compress


@dataclass
class Scenario:
    name: str
    question: str
    tool: str
    make: Callable[[random.Random], str]
    needle: str


def _build_log(r: random.Random) -> str:
    lines = []
    for i in range(5000):
        lines.append(
            f"2026-03-0{1 + i // 2000}T10:{(i // 60) % 60:02d}:{i % 60:02d}Z INFO "
            f"[worker-{r.randint(1, 8)}] compiled module_{r.randint(1, 400)}.ts "
            f"in {r.randint(5, 900)}ms"
        )
    lines[3712] = (
        "2026-03-02T11:01:52Z ERROR [worker-3] TS2345: Argument of type 'string' is not assignable"
    )
    return "\n".join(lines)


def _json_api(r: random.Random) -> str:
    rows = [
        {
            "id": i,
            "email": f"user{i}@example.com",
            "plan": r.choice(["free", "pro", "team"]),
            "status": "active",
            "last_login": f"2026-02-{r.randint(1, 28):02d}",
        }
        for i in range(800)
    ]
    rows[517]["status"] = "error: payment failed"
    return json.dumps(rows, indent=2)


def _grep(r: random.Random) -> str:
    out = []
    for i in range(1500):
        out.append(
            f"src/module_{i % 90}/file_{i}.py:{r.randint(1, 900)}:    "
            f"logger.debug('cache lookup', key=k{i})"
        )
    out[1203] = "src/billing/invoice.py:88:    total = apply_discount(subtotal, coupon)"
    return "\n".join(out)


def _source(r: random.Random) -> str:
    funcs = []
    for i in range(120):
        body = "\n".join(f"    value_{j} = compute_{j}(data, {r.randint(1, 99)})" for j in range(9))
        funcs.append(
            f'def handler_{i}(data):\n    """Handle case {i}."""\n{body}\n    return value_8\n'
        )
    funcs[77] = (
        'def parse_config(path):\n    """Read the config file."""\n'
        + "\n".join(f"    step_{j} = load(path, {j})" for j in range(9))
        + "\n    raise ConfigError('missing key: region')\n"
    )
    return "import os\nimport sys\n\n\n" + "\n\n".join(funcs)


def _prose(r: random.Random) -> str:
    filler = [
        "The team reviewed the quarterly roadmap and discussed hiring plans in detail.",
        "Several stakeholders asked for more frequent updates on the migration project.",
        "Documentation for the onboarding flow was refreshed with new screenshots.",
        "The design group shared early sketches for the settings page redesign.",
        "Support volume stayed roughly flat compared with the previous month.",
    ]
    paras = []
    for _ in range(40):
        paras.append(" ".join(r.choice(filler) for _ in range(5)))
    paras[29] = (
        "Retention fell to 81 percent after the pricing change, mostly among annual "
        "customers on the team plan."
    )
    return "\n\n".join(paras)


SCENARIOS = [
    Scenario("Build log (5,000 lines)", "Why did the build fail?", "Bash", _build_log, "TS2345"),
    Scenario(
        "JSON API response (800 rows)",
        "Which accounts have problems?",
        "http_get",
        _json_api,
        "payment failed",
    ),
    Scenario(
        "grep results (1,500 matches)",
        "Where is apply_discount called?",
        "grep",
        _grep,
        "apply_discount",
    ),
    Scenario(
        "Source file (120 functions)",
        "What raises ConfigError?",
        "cat",
        _source,
        "missing key: region",
    ),
    Scenario(
        "Long document (40 paragraphs)",
        "What happened to retention after the pricing change?",
        "WebFetch",
        _prose,
        "Retention fell",
    ),
]


def run(settings: Settings | None = None) -> list[dict]:
    settings = settings or Settings(reversible=False)
    results = []
    for sc in SCENARIOS:
        text = sc.make(random.Random(42))
        messages = [
            {"role": "user", "content": sc.question},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": sc.tool, "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "content": text},
        ]
        started = time.perf_counter()
        res = compress(messages, settings=settings)
        ms = (time.perf_counter() - started) * 1000
        out = res.messages[-1]["content"]
        results.append(
            {
                "scenario": sc.name,
                "tokens_before": res.tokens_before,
                "tokens_after": res.tokens_after,
                "saved_percent": round(100 * res.tokens_saved / res.tokens_before, 1),
                "needle_kept": sc.needle in out,
                "ms": round(ms, 1),
            }
        )
    return results


# ---------------------------------------------------------------- session


def _test_run(r: random.Random) -> str:
    lines = [f"tests/test_mod{r.randint(1, 60)}.py::test_case_{i} PASSED" for i in range(300)]
    lines[211] = "tests/test_orders.py::test_refund_total FAILED - assert 90 == 100"
    return "\n".join(lines) + "\n=== 1 failed, 299 passed in 41.2s ==="


def _session_messages(turns: int = 30) -> list[list[dict]]:
    """The request sent on each turn of a synthetic coding session (whole history each time).

    Each turn: the user asks something, the agent reads a source file or runs a
    command, and replies in prose. Sizes are kept to what agents typically see
    (a ~4k-token file read, a 600-line build log, 200 grep matches), and a
    ~15k-token system prompt rides along every time, as with real agents.
    """
    r = random.Random(7)

    def lines(text: str, start: int, end: int) -> str:
        return "\n".join(text.splitlines()[start:end])

    files = [lines(_source(random.Random(i)), 0, 300) for i in range(3)]
    tools = [
        ("Read", lambda i: files[i % 3]),
        ("Bash", lambda i: _test_run(random.Random(i))),
        ("Grep", lambda i: lines(_grep(random.Random(i)), 0, 200)),
        ("Edit", lambda i: "The file was updated successfully."),
        (
            "Bash",
            lambda i: lines(_build_log(random.Random(i)), 3300, 3900) if i % 10 == 4 else "ok",
        ),
    ]
    system = "You are a coding agent. " + " ".join(f"Rule {i}: be careful." for i in range(2500))
    msgs: list[dict] = [{"role": "system", "content": system}]
    requests = []
    for i in range(turns):
        name, make = tools[i % len(tools)]
        msgs.append({"role": "user", "content": f"Step {i}: keep going on the refund bug."})
        msgs.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"c{i}",
                        "type": "function",
                        "function": {"name": name, "arguments": "{}"},
                    }
                ],
            }
        )
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": make(i)})
        requests.append(list(msgs))
        reply = " ".join(
            r.choice(["Checked", "the", "refund", "path", "and", "tests"]) for _ in range(120)
        )
        msgs.append({"role": "assistant", "content": reply})
    return requests


def run_session(turns: int = 30) -> list[dict]:
    """Total tokens sent over a synthetic session, standard vs aggressive mode."""
    requests = _session_messages(turns)
    out = []
    for label, settings in (
        ("Standard", Settings(reversible=False)),
        ("Aggressive", Settings(reversible=False, aggressive=True)),
    ):
        before = after = tool_before = tool_after = 0
        for msgs in requests:
            res = compress(msgs, settings=settings)
            before += res.tokens_before
            after += res.tokens_after
            tool_before += sum(i.tokens_before for i in res.items)
            tool_after += sum(i.tokens_after for i in res.items)
        out.append(
            {
                "mode": label,
                "requests": len(requests),
                "tokens_before": before,
                "tokens_after": after,
                "percent_saved": round(100 * (before - after) / before, 1),
                "tool_percent_saved": (
                    round(100 * (tool_before - tool_after) / tool_before, 1) if tool_before else 0.0
                ),
            }
        )
    return out


def print_session(results: list[dict]) -> None:
    n = results[0]["requests"]
    print(f"Synthetic {n}-turn coding session; the whole conversation is resent every turn.\n")
    head = f"{'Mode':11} {'Tokens sent':>12} {'After':>12} {'All tokens':>11} {'Tool output':>12}"
    print(head)
    print("-" * len(head))
    for r in results:
        print(
            f"{r['mode']:11} {r['tokens_before']:>12,} {r['tokens_after']:>12,} "
            f"{-r['percent_saved']:>10.1f}% {-r['tool_percent_saved']:>11.1f}%"
        )
    if len(results) == 2 and results[0]["tokens_after"]:
        std, agg = results[0]["tokens_after"], results[1]["tokens_after"]
        print(f"\nAggressive mode sends {100 * (std - agg) / std:.0f}% fewer tokens than standard.")
    print(
        "This session is tool-heavy by design. In everyday use tool output is a smaller\n"
        "share of what agents send, so overall savings are lower: `siftctx stats` shows yours.\n"
        "Tool output = only the results Siftctx compressed."
    )


def print_table(results: list[dict]) -> None:
    head = (
        f"{'Scenario':34} {'Before':>8} {'After':>8} {'Saved':>7}  {'Key info kept':13} {'Time':>8}"
    )
    print(head)
    print("-" * len(head))
    for r in results:
        print(
            f"{r['scenario']:34} {r['tokens_before']:>8,} {r['tokens_after']:>8,} "
            f"{r['saved_percent']:>6.1f}%  {'yes' if r['needle_kept'] else 'NO':13} "
            f"{r['ms']:>6.1f}ms"
        )
    print("\nSynthetic inputs; real savings depend on your tools' output.")
