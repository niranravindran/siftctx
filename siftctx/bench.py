"""`siftctx bench`: measure compression on built-in sample tool outputs.

Each scenario contains "needles" - the lines or facts a model would need, such
as a failing test's name and its error. The benchmark reports the token saving
and whether every needle survived compression.

Two kinds of sample:

- synthetic: generated deterministically here, in the style of the real tool;
- real: output captured by running the tool locally (pytest, Node's test
  runner, npm, uv), stored in `siftctx/bench_samples/` with paths and user
  names scrubbed.

Real savings depend on what your agents' tools actually return.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources

from siftctx import tokens
from siftctx.pipeline import Settings, compress

ESTIMATE_NOTE = (
    "Token counts are estimates (chars/4). Install siftctx[all] for exact counts, as in the README."
)


def _print_estimate_note() -> None:
    if not tokens.exact():
        print(ESTIMATE_NOTE)


@dataclass
class Scenario:
    name: str
    question: str
    tool: str
    make: Callable[[random.Random], str]
    needles: tuple[str, ...]
    source: str = "synthetic"


def _sample(name: str) -> Callable[[random.Random], str]:
    """A captured, scrubbed tool output shipped in `siftctx/bench_samples/`."""

    def make(_r: random.Random) -> str:
        return (resources.files("siftctx") / "bench_samples" / name).read_text(encoding="utf-8")

    return make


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


# Synthetic samples of tools that weren't available to capture (no Go, Rust,
# Docker daemon, cluster or cloud account). They follow each tool's real format.

_GO_PKGS = ["cart", "catalog", "auth", "orders", "search", "shipping", "users", "reports"]


def _go_test(r: random.Random) -> str:
    out = []
    for pkg in _GO_PKGS:
        failed = False
        for i in range(45):
            name = f"Test{pkg.title()}Case{i}"
            out.append(f"=== RUN   {name}")
            if pkg == "orders" and i == 31:
                out += [
                    "=== RUN   TestRefund/with_shipping",
                    "    refund_test.go:42: refund total = 90, want 100",
                    "--- FAIL: TestRefund (0.00s)",
                    "    --- FAIL: TestRefund/with_shipping (0.00s)",
                ]
                failed = True
                continue
            out.append(f"--- PASS: {name} (0.{r.randint(0, 9):02d}s)")
        mod = f"example.com/shop/{pkg}"
        if failed:
            out += ["FAIL", f"FAIL\t{mod}\t0.{r.randint(10, 99)}2s"]
        else:
            out += ["PASS", f"ok  \t{mod}\t0.{r.randint(10, 99)}1s"]
    out.append("FAIL")
    return "\n".join(out)


def _cargo_test(r: random.Random) -> str:
    out = [
        "   Compiling shop v0.1.0 (/home/user/shop)",
        f"    Finished `test` profile [unoptimized + debuginfo] target(s) in {r.randint(2, 9)}.41s",
        "     Running unittests src/lib.rs (target/debug/deps/shop-3f9c2a17b04e5d61)",
        "",
        "running 360 tests",
    ]
    mods = ["cart", "catalog", "auth", "orders", "search", "shipping"]
    for i in range(360):
        name = f"{mods[i % 6]}::tests::case_{i // 6}"
        if i == 241:
            out.append("test orders::tests::refund_includes_shipping ... FAILED")
        else:
            out.append(f"test {name} ... ok")
    out += [
        "",
        "failures:",
        "",
        "---- orders::tests::refund_includes_shipping stdout ----",
        "",
        "thread 'orders::tests::refund_includes_shipping' panicked at src/orders.rs:88:9:",
        "assertion `left == right` failed",
        "  left: 90",
        " right: 100",
        "note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace",
        "",
        "",
        "failures:",
        "    orders::tests::refund_includes_shipping",
        "",
        "test result: FAILED. 359 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; "
        "finished in 0.07s",
        "",
        "error: test failed, to rerun pass `--lib`",
    ]
    return "\n".join(out)


def _docker_build(r: random.Random) -> str:
    out = [
        '#0 building with "default" instance using docker driver',
        "",
        "#1 [internal] load build definition from Dockerfile",
        "#1 transferring dockerfile: 714B done",
        "#1 DONE 0.0s",
        "",
        "#2 [internal] load metadata for docker.io/library/node:20-bookworm",
        "#2 DONE 1.2s",
        "",
        "#5 [builder 2/6] RUN apt-get update && apt-get install -y python3 make g++ libvips-dev",
    ]
    t = 0.3
    names = ("gdk", "glib", "pango", "cairo", "x11", "tiff")
    libs = [f"lib{w}{n}" for w in names for n in range(40)]
    for k, lib in enumerate(libs):
        t += r.randint(1, 30) / 100
        size = r.randint(20, 2000)
        out.append(
            f"#5 {t:.3f} Get:{k + 7} http://deb.debian.org/debian bookworm/main arm64 "
            f"{lib} arm64 {r.randint(1, 9)}.{r.randint(0, 20)}-{r.randint(1, 5)} [{size} kB]"
        )
    for lib in libs:
        t += r.randint(1, 9) / 100
        out.append(f"#5 {t:.3f} Setting up {lib}:arm64 ({r.randint(1, 9)}.{r.randint(0, 20)}) ...")
    out += [
        f"#5 DONE {t:.1f}s",
        "",
        "#6 [builder 3/6] COPY package.json package-lock.json ./",
        "#6 DONE 0.1s",
        "",
        "#7 [builder 4/6] RUN npm ci",
        "#7 4.118 npm warn deprecated inflight@1.0.6: This module is not supported, "
        "and leaks memory.",
        "#7 29.40 added 812 packages, and audited 813 packages in 29s",
        "#7 DONE 29.8s",
        "",
        "#8 [builder 5/6] COPY . .",
        "#8 DONE 0.4s",
        "",
        "#9 [builder 6/6] RUN npm run build",
        "#9 0.411 ",
        "#9 0.411 > web@1.4.0 build",
        "#9 0.411 > tsc -p . && vite build",
        "#9 0.411 ",
        "#9 6.207 src/api/client.ts(42,7): error TS2322: Type 'string | undefined' "
        "is not assignable to type 'string'.",
        '#9 ERROR: process "/bin/sh -c npm run build" did not complete successfully: exit code: 2',
        "------",
        " > [builder 6/6] RUN npm run build:",
        "0.411 > tsc -p . && vite build",
        "6.207 src/api/client.ts(42,7): error TS2322: Type 'string | undefined' "
        "is not assignable to type 'string'.",
        "------",
        "Dockerfile:14",
        "--------------------",
        "  12 |     COPY . .",
        "  13 |     ",
        "  14 | >>> RUN npm run build",
        "  15 |     ",
        "  16 |     FROM nginx:1.27-alpine",
        "--------------------",
        'ERROR: failed to solve: process "/bin/sh -c npm run build" did not complete '
        "successfully: exit code: 2",
    ]
    return "\n".join(out)


def _kubectl_pods(r: random.Random) -> str:
    out = [
        "NAMESPACE      NAME                                   READY   STATUS             "
        "RESTARTS        AGE    IP             NODE"
    ]
    apps = ["api", "web", "worker", "cron", "search", "billing", "auth", "cache", "ingest"]
    for i in range(420):
        ns = ["default", "payments", "platform", "data", "kube-system"][i % 5]
        app = apps[i % len(apps)]
        pod = f"{app}-{r.randrange(16**10):010x}-{r.randrange(36**5):05x}"[:38]
        status, restarts, ready = "Running", str(r.choice([0, 0, 0, 1])), "1/1"
        if i == 287:
            pod, ns = "billing-7c9d8f6b5d-x2kqp", "payments"
            status, restarts, ready = "CrashLoopBackOff", "14 (2m11s ago)", "0/1"
        out.append(
            f"{ns:14} {pod:38} {ready:7} {status:18} {restarts:15} "
            f"{r.randint(1, 40)}d    10.42.{r.randint(0, 9)}.{r.randint(2, 250):<5} "
            f"node-{r.randint(1, 12)}"
        )
    return "\n".join(out)


def _aws_instances(r: random.Random) -> str:
    reservations = []
    for i in range(150):
        state = {"Code": 16, "Name": "running"}
        extra = {}
        if i == 97:
            state = {"Code": 80, "Name": "stopped"}
            extra = {
                "StateReason": {
                    "Code": "Client.InstanceInitiatedShutdown",
                    "Message": "Client.InstanceInitiatedShutdown: Instance initiated shutdown",
                }
            }
        inst = {
            "InstanceId": f"i-{r.randrange(16**17):017x}",
            "ImageId": f"ami-{r.randrange(16**17):017x}",
            "InstanceType": r.choice(["t3.medium", "m6i.large", "c7g.xlarge"]),
            "LaunchTime": f"2026-0{r.randint(1, 9)}-{r.randint(10, 28)}T08:14:22+00:00",
            "Placement": {"AvailabilityZone": f"us-east-1{r.choice('abc')}", "Tenancy": "default"},
            "PrivateIpAddress": f"10.0.{r.randint(0, 255)}.{r.randint(2, 250)}",
            "State": state,
            "SubnetId": f"subnet-{r.randrange(16**8):08x}",
            "VpcId": "vpc-0a1b2c3d",
            "Tags": [
                {"Key": "Name", "Value": f"web-{i}" if i != 97 else "payments-worker-3"},
                {"Key": "env", "Value": "prod"},
            ],
            **extra,
        }
        reservations.append(
            {
                "Groups": [],
                "Instances": [inst],
                "OwnerId": "123456789012",
                "ReservationId": f"r-{r.randrange(16**17):017x}",
            }
        )
    return json.dumps({"Reservations": reservations}, indent=4)


def _terraform_plan(r: random.Random) -> str:
    out = [
        "Terraform used the selected providers to generate the following execution",
        "plan. Resource actions are indicated with the following symbols:",
        "  + create",
        "  ~ update in-place",
        "-/+ destroy and then create replacement",
        "",
        "Terraform will perform the following actions:",
        "",
    ]
    for i in range(60):
        if i == 41:
            out += [
                "  # aws_db_instance.orders must be replaced",
                '-/+ resource "aws_db_instance" "orders" {',
                '      ~ arn                     = "arn:aws:rds:us-east-1:123456789012:db:orders"'
                " -> (known after apply)",
                '      ~ engine_version          = "14.11" -> "16.3" # forces replacement',
                '        identifier              = "orders"',
                "        # (31 unchanged attributes hidden)",
                "    }",
                "",
            ]
            continue
        out += [
            f"  # aws_s3_object.asset[{i}] will be created",
            '  + resource "aws_s3_object" "asset" {',
            '      + bucket                 = "static-assets-prod"',
            "      + content_type           = "
            f'"{r.choice(["text/css", "image/png", "application/javascript"])}"',
            f'      + etag                   = "{r.randrange(16**32):032x}"',
            "      + id                     = (known after apply)",
            f'      + key                    = "assets/{r.randrange(16**8):08x}.bin"',
            '      + storage_class          = "STANDARD"',
            "      + tags_all               = {",
            '          + "env" = "prod"',
            "        }",
            "    }",
            "",
        ]
    out.append("Plan: 60 to add, 0 to change, 1 to destroy.")
    return "\n".join(out)


def _git_diff(r: random.Random) -> str:
    names = ["orders", "billing", "search", "users", "refunds", "export", "api", "cache"]
    out = []
    for f in range(24):
        path = f"src/{r.choice(names)}/mod_{f}.py"
        out += [
            f"diff --git a/{path} b/{path}",
            f"index {r.randrange(16**7):07x}..{r.randrange(16**7):07x} 100644",
            f"--- a/{path}",
            f"+++ b/{path}",
        ]
        line = 1
        for h in range(r.randint(2, 5)):
            line += r.randint(20, 90)
            old = [f"-    total = compute({r.choice(names)}, {r.randint(1, 99)})"]
            old *= r.randint(1, 2)
            new = [
                f"+    {r.choice(names)}_{k} = compute(total, tax={r.randint(1, 99)})"
                for k in range(r.randint(1, 5))
            ]
            context = [
                f"     {r.choice(names)} = load(request, {r.randint(1, 99)})" for _ in "123456"
            ]
            out.append(f"@@ -{line},{6 + len(old)} +{line},{6 + len(new)} @@ def step_{h}(self):")
            out += context[:3] + old + new + context[3:]
    return "\n".join(out)


def _ruff_check(r: random.Random) -> str:
    out = []
    for i in range(320):
        code, message = r.choices(
            [
                ("E501", f"Line too long ({r.randint(101, 180)} > 100)"),
                ("F401", f"[*] `shop.mod_{r.randint(1, 60)}` imported but unused"),
                ("UP006", "[*] Use `list` instead of `List` for type annotation"),
            ],
            [70, 20, 10],
        )[0]
        if i == 211:
            code, message = "F821", "Undefined name `refund_totl`"
        out.append(
            f"src/shop/mod_{i // 8}.py:{r.randint(1, 400)}:{r.randint(1, 99)}: {code} {message}"
        )
    return "\n".join(out + ["Found 320 errors.", "[*] 94 fixable with the `--fix` option."])


def _docker_ps(r: random.Random) -> str:
    rows = [("CONTAINER ID", "IMAGE", "COMMAND", "CREATED", "STATUS", "PORTS", "NAMES")]
    for i in range(45):
        status, name = "Up 3 days (healthy)", f"shop-{r.choice(['web', 'api', 'worker'])}-{i}"
        if i == 27:
            status, name = "Restarting (1) 9 seconds ago", "shop-billing-27"
        rows.append(
            (
                f"{r.randrange(16**12):012x}",
                f"registry.example.com/shop/svc-{i}:1.{r.randint(1, 40)}.{r.randint(0, 9)}",
                '"docker-entrypoint.s…"',
                f"{r.randint(4, 20)} days ago",
                status,
                f"0.0.0.0:{8000 + i}->80/tcp" if i % 4 else "",
                name,
            )
        )
    widths = [max(len(row[c]) for row in rows) for c in range(7)]
    return "\n".join(
        "   ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)).rstrip() for row in rows
    )


SCENARIOS = [
    Scenario("Build log (5,000 lines)", "Why did the build fail?", "Bash", _build_log, ("TS2345",)),
    Scenario(
        "JSON API response (800 rows)",
        "Which accounts have problems?",
        "http_get",
        _json_api,
        ("payment failed",),
    ),
    Scenario(
        "grep results (1,500 matches)",
        "Where is apply_discount called?",
        "grep",
        _grep,
        ("apply_discount",),
    ),
    Scenario(
        "Source file (120 functions)",
        "What raises ConfigError?",
        "cat",
        _source,
        ("missing key: region",),
    ),
    Scenario(
        "Long document (40 paragraphs)",
        "What happened to retention after the pricing change?",
        "WebFetch",
        _prose,
        ("Retention fell",),
    ),
    # Test runners
    Scenario(
        "pytest -v, 2 failures",
        "Why are the tests failing?",
        "Bash",
        _sample("pytest_verbose.txt"),
        (
            "FAILED tests/test_search.py::test_parse_sku_lowercase",
            "FAILED tests/test_users.py::test_refund_includes_shipping",
            "E       AssertionError: assert 90 == 100",
            "E       ValueError: too many values to unpack (expected 2)",
        ),
        "real",
    ),
    Scenario(
        "node --test, 2 failures",
        "Which tests fail?",
        "Bash",
        _sample("node_test_spec.txt"),
        ("TENOFF never goes below zero", "loads a saved cart", "Error: cart 404 not found"),
        "real",
    ),
    Scenario(
        "go test -v, 1 failure",
        "Which tests fail?",
        "Bash",
        _go_test,
        (
            "--- FAIL: TestRefund/with_shipping",
            "refund_test.go:42: refund total = 90, want 100",
            "FAIL\texample.com/shop/orders",
        ),
    ),
    Scenario(
        "cargo test, 1 failure",
        "Which tests fail?",
        "Bash",
        _cargo_test,
        (
            "test orders::tests::refund_includes_shipping ... FAILED",
            "panicked at src/orders.rs:88:9",
            "  left: 90",
            " right: 100",
        ),
    ),
    # Package managers
    Scenario(
        "npm install --verbose, failed",
        "Why did npm install fail?",
        "Bash",
        _sample("npm_install_verbose.txt"),
        ("npm error command sh -c node build.js", "Cannot find module 'node-addon-api'"),
        "real",
    ),
    Scenario(
        "uv pip install -v, no solution",
        "Why did the install fail?",
        "Bash",
        _sample("uv_pip_install_verbose.txt"),
        ("No solution found when resolving dependencies", "your requirements are unsatisfiable"),
        "real",
    ),
    # Containers and cloud
    Scenario(
        "docker build, failed step",
        "Why did the image build fail?",
        "Bash",
        _docker_build,
        ("src/api/client.ts(42,7): error TS2322", "ERROR: failed to solve"),
    ),
    Scenario(
        "kubectl get pods -A (420 pods)",
        "Is anything wrong in the cluster?",
        "Bash",
        _kubectl_pods,
        ("billing-7c9d8f6b5d-x2kqp", "CrashLoopBackOff"),
    ),
    Scenario(
        "aws ec2 describe-instances (150)",
        "Are all the prod servers up?",
        "Bash",
        _aws_instances,
        ("payments-worker-3", '"stopped"'),
    ),
    Scenario(
        "terraform plan (60 resources)",
        "Is this plan safe to apply?",
        "Bash",
        _terraform_plan,
        ("aws_db_instance.orders must be replaced", "# forces replacement"),
    ),
    Scenario(
        "git diff (24 files)",
        "Which files does this change?",
        "Bash",
        _git_diff,
        # Every file is listed. Changed lines past a budget are counted, not shown.
        tuple(f"/mod_{f}.py b/" for f in range(24)),
    ),
    Scenario(
        "ruff check (320 findings)",
        "Anything serious in here?",
        "Bash",
        _ruff_check,
        ("F821 Undefined name `refund_totl`",),
    ),
    Scenario(
        "docker ps (45 containers)",
        "Is everything up?",
        "Bash",
        _docker_ps,
        ("shop-billing-27", "Restarting (1)"),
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
                "source": sc.source,
                "needle_kept": all(n in out for n in sc.needles),
                "missing": [n for n in sc.needles if n not in out],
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


def run_quality(seeds: int = 20) -> list[dict]:
    """Hide facts at random places in noisy output and check what survives.

    Each output holds an error line and a line about something the user asked,
    both unique to the seed. "Recoverable" means the full original comes back
    from the store unchanged. No model is called: this measures what the model
    is shown, not how well it answers.
    """
    import tempfile
    from pathlib import Path

    from siftctx.store import Store

    makers = {
        "log": lambda r, i: (
            f"2026-01-01T00:00:{i % 60:02d}Z INFO worker-{r.randint(1, 9)} ok id={i}"
        ),
        "listing": lambda r, i: f"src/pkg{r.randint(1, 40)}/module_{i}.py",
        "build": lambda r, i: f"[{i}/600] Compiling unit_{r.randint(1, 999)} v1.{i % 9}.0",
    }
    out = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = Store(Path(tmp) / "quality.db")
        for mode, aggressive in (("standard", False), ("aggressive", True)):
            for kind, make in makers.items():
                errors = asked = recovered = compressed = 0
                for seed in range(seeds):
                    r = random.Random(f"{kind}-{seed}")
                    lines = [make(r, i) for i in range(600)]
                    code = r.randint(10000, 99999)
                    error = f"ERROR: checksum mismatch in block {code}"
                    fact = f"quota_limit resolved to {code + 1}"
                    lines.insert(r.randrange(len(lines)), error)
                    lines.insert(r.randrange(len(lines)), fact)
                    text = "\n".join(lines)
                    msgs = [
                        {"role": "user", "content": "What is quota_limit set to?"},
                        {
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": "t", "name": "Bash", "input": {}}
                            ],
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "t", "content": text}
                            ],
                        },
                    ]
                    res = compress(msgs, Settings(aggressive=aggressive), store)
                    shown = json.dumps(res.messages[2], ensure_ascii=False)
                    errors += error in shown
                    asked += fact in shown
                    if res.items:
                        compressed += 1
                        recovered += store.get(res.items[0].ref) == text
                out.append(
                    {
                        "mode": mode,
                        "output": kind,
                        "samples": seeds,
                        "compressed": compressed,
                        "errors_kept": errors,
                        "asked_kept": asked,
                        "recoverable": recovered,
                    }
                )
        for conn in (store._conn, store._read):  # Windows can't delete open files
            conn.close()
    return out


def print_quality(results: list[dict]) -> None:
    head = (
        f"{'Mode':11} {'Output':8} {'Errors kept':>12} {'Asked-for kept':>15} {'Recoverable':>12}"
    )
    print(head)
    print("-" * len(head))
    for r in results:
        n = r["samples"]
        print(
            f"{r['mode']:11} {r['output']:8} {r['errors_kept']:>9}/{n} {r['asked_kept']:>12}/{n}"
            f" {r['recoverable']:>9}/{r['compressed']}"
        )
    print(
        "\nSynthetic outputs with one error and one asked-for fact at random places.\n"
        "Shows what the model is given, not how well it answers."
    )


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
    _print_estimate_note()


def print_table(results: list[dict]) -> None:
    head = (
        f"{'Scenario':34} {'Source':9} {'Before':>8} {'After':>8} {'Saved':>7}  "
        f"{'Key info kept':13} {'Time':>8}"
    )
    print(head)
    print("-" * len(head))
    for r in results:
        print(
            f"{r['scenario']:34} {r['source']:9} {r['tokens_before']:>8,} {r['tokens_after']:>8,} "
            f"{r['saved_percent']:>6.1f}%  {'yes' if r['needle_kept'] else 'NO':13} "
            f"{r['ms']:>6.1f}ms"
        )
        for missing in r.get("missing", []):
            print(f"    lost: {missing!r}")
    print(
        "\nsynthetic = generated in the tool's format; real = captured from the tool,\n"
        "with paths and names scrubbed. Real savings depend on your tools' output."
    )
    _print_estimate_note()
