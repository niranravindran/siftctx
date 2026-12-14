"""`slimctx bench`: measure compression on built-in, synthetic tool outputs.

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

from slimctx.pipeline import Settings, compress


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
