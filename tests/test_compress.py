import copy
import json
import re

from siftctx import compress
from siftctx.mcp_server import retrieve
from siftctx.store import default_store


def big_log():
    lines = [f"2026-12-14T10:00:{i % 60:02d}Z INFO step {i} ok id=0x{i:08x}" for i in range(3000)]
    lines[2200] = "2026-12-14T10:36:40Z FATAL disk full on /dev/sda1"
    return "\n".join(lines)


def openai_msgs(tool_output, question="What failed?", tool="logs"):
    return [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": question},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": tool, "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": tool_output},
    ]


def anthropic_msgs(tool_output, tool="Bash"):
    return [
        {"role": "user", "content": [{"type": "text", "text": "Why did the build fail?"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "t1", "name": tool, "input": {"command": "make"}}
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": tool_output}],
        },
    ]


def test_log_compresses_and_keeps_fatal():
    r = compress(openai_msgs(big_log()))
    out = r.messages[-1]["content"]
    assert "FATAL disk full" in out
    assert r.tokens_after < r.tokens_before * 0.2
    assert len(r.items) == 1 and r.items[0].kind == "lines"


def test_input_not_mutated_and_other_messages_untouched():
    msgs = openai_msgs(big_log())
    snapshot = copy.deepcopy(msgs)
    r = compress(msgs)
    assert msgs == snapshot
    assert r.messages[:3] == snapshot[:3]


def test_deterministic_for_prompt_cache():
    a = compress(openai_msgs(big_log())).messages
    b = compress(openai_msgs(big_log())).messages
    assert a == b


def test_older_results_stable_when_conversation_grows():
    first = openai_msgs(big_log())
    r1 = compress(first)
    later = first + [
        {"role": "assistant", "content": "The disk is full."},
        {"role": "user", "content": "Now check the network timeout config"},
    ]
    r2 = compress(later)
    assert r2.messages[3] == r1.messages[3]


def test_json_array_keeps_errors_and_shape():
    rows = [{"id": i, "status": "ok", "latency_ms": i % 50} for i in range(500)]
    rows[321]["status"] = "error: upstream refused"
    r = compress(openai_msgs(json.dumps(rows, indent=2)))
    out = r.messages[-1]["content"]
    body = json.loads(out.split("\n", 1)[1])
    assert any(isinstance(x, dict) and x["id"] == 321 for x in body)
    assert "items omitted" in out and "item keys: id, status, latency_ms" in out
    assert r.tokens_saved > 0


def test_small_output_untouched():
    r = compress(openai_msgs("all good"))
    assert r.messages[-1]["content"] == "all good"
    assert r.items == [] and r.tokens_saved == 0


def test_anthropic_tool_result_compressed():
    r = compress(anthropic_msgs(big_log()))
    out = r.messages[-1]["content"][0]["content"]
    assert out.startswith("[siftctx ref=") and "FATAL" in out


def test_anthropic_block_list_content():
    r = compress(anthropic_msgs([{"type": "text", "text": big_log()}]))
    assert "FATAL" in r.messages[-1]["content"][0]["content"][0]["text"]
    assert len(r.items) == 1


def test_protected_read_tool_untouched():
    content = big_log()
    r = compress(anthropic_msgs(content, tool="Read"))
    assert r.messages[-1]["content"][0]["content"] == content


def test_retrieve_tool_output_never_recompressed():
    content = big_log()
    r = compress(anthropic_msgs(content, tool="mcp__siftctx__siftctx_retrieve"))
    assert r.messages[-1]["content"][0]["content"] == content


def test_reversible_roundtrip():
    log = big_log()
    r = compress(openai_msgs(log))
    ref = r.items[0].ref
    assert default_store().get(ref) == log
    assert "FATAL disk full" in retrieve(ref, "disk")
    first = retrieve(ref)
    assert "offset=60000" in first and log[:100] in first
    assert retrieve(ref, offset=len(log) - 50).endswith(log[-50:])


def test_query_terms_keep_relevant_lines():
    lines = [f"INFO worker {i} heartbeat" for i in range(2000)]
    lines[1500] = "INFO billing reconciliation finished for account 77"
    r = compress(openai_msgs("\n".join(lines), question="Did the billing reconciliation run?"))
    assert "billing reconciliation finished" in r.messages[-1]["content"]


def test_code_below_threshold_untouched():
    code = "\n".join(f"def f{i}(x):\n    return x + {i}\n" for i in range(150))
    r = compress(openai_msgs(code, tool="cat"))
    assert r.messages[-1]["content"] == code


# ---------------------------------------------------------------- real-world tool output


def _out(text, question):
    r = compress(openai_msgs(text, question=question, tool="Bash"))
    assert r.items, "expected the output to be compressed"
    return r.messages[-1]["content"]


def test_exception_lines_kept_when_question_matches_every_line():
    # pytest -v: "tests" (from the question) matches every PASSED line, which
    # used to fill the important-line budget before the traceback was reached.
    lines = [
        f"tests/test_m{i % 16}.py::test_case[{i}] PASSED{' ' * 20}[{i % 100:3d}%]"
        for i in range(400)
    ]
    lines += [
        "=================================== FAILURES ===================================",
        "__________________________ test_parse_sku_lowercase ___________________________",
        "    def parse_sku(s):",
        '>       prefix, num = s.split("-")',
        "E       ValueError: too many values to unpack (expected 2)",
        "",
        "shop.py:13: ValueError",
    ]
    lines += [f"filler {i}" for i in range(20)]
    out = _out("\n".join(lines), "Why are the tests failing?")
    assert "E       ValueError: too many values to unpack (expected 2)" in out


def test_tabular_output_with_many_columns_is_lines_not_prose():
    from siftctx.compressors import kind_of

    rows = [
        f"default        api-{i:08x}-abcde   1/1     Running            0               "
        f"{i % 40}d    10.42.{i % 9}.{i % 250:<5} node-{i % 12}"
        for i in range(300)
    ]
    rows[211] = rows[211].replace("1/1     Running           ", "0/1     CrashLoopBackOff  ")
    text = "NAMESPACE      NAME   READY   STATUS   RESTARTS   AGE   IP   NODE\n" + "\n".join(rows)
    assert kind_of(text) == "lines"
    out = _out(text, "Is anything wrong in the cluster?")
    assert "CrashLoopBackOff" in out and f"api-{211:08x}" in out


def test_verbose_installer_log_is_lines_and_keeps_errors():
    from siftctx.compressors import kind_of

    lines = [
        f"npm http fetch GET 200 https://registry.npmjs.org/pkg-{i} {i % 900}ms (cache miss)"
        for i in range(400)
    ]
    lines[300] = "npm error Error: Cannot find module 'node-addon-api'"
    text = "\n".join(lines)
    assert kind_of(text) == "lines"
    assert "Cannot find module 'node-addon-api'" in _out(text, "What happened?")


def test_resolver_and_cluster_failures_kept_without_error_words():
    lines = [f"DEBUG Selecting: pkg{i}==1.{i}.0 [compatible]" for i in range(600)]
    lines[500] = "  × No solution found when resolving dependencies:"
    lines[510] = "      your requirements are unsatisfiable."
    lines[520] = "thread 'orders::tests::refund' panicked at src/orders.rs:88:9:"
    lines[530] = "payments   billing-7c9d8f6b5d-x2kqp   0/1   OOMKilled   3   2d"
    lines[540] = "  ✖ TENOFF never goes below zero (1.46ms)"
    out = _out("\n".join(lines), "What happened?")
    for needle in (
        "No solution found",
        "unsatisfiable",
        "panicked at src/orders.rs",
        "OOMKilled",
        "TENOFF never goes below zero",
    ):
        assert needle in out, needle


def test_terraform_replacement_kept():
    blocks = []
    for i in range(80):
        blocks += [
            f"  # aws_s3_object.asset[{i}] will be created",
            '  + resource "aws_s3_object" "asset" {',
            f'      + key    = "assets/{i:08x}.bin"',
            "    }",
            "",
        ]
    blocks[300:300] = [
        "  # aws_db_instance.orders must be replaced",
        '-/+ resource "aws_db_instance" "orders" {',
        '      ~ engine_version = "14.11" -> "16.3" # forces replacement',
        "    }",
    ]
    out = _out("\n".join(blocks), "Looks good?")
    assert "aws_db_instance.orders must be replaced" in out
    assert "# forces replacement" in out


def test_json_list_keeps_outlier_item_when_question_matches_every_item():
    items = [
        {"InstanceId": f"i-{i:017x}", "State": {"Name": "running"}, "Tags": [{"Value": "prod"}]}
        for i in range(150)
    ]
    items[97]["State"]["Name"] = "stopped"
    text = json.dumps({"Reservations": [{"Instances": [x]} for x in items]}, indent=2)
    out = _out(text, "Are all the prod servers up?")
    assert f"i-{97:017x}" in out and '"stopped"' in out


def test_json_list_keeps_asked_item_when_many_items_are_odd():
    """Many items lacking a common field must not push out the one the user asked about."""
    items = [{"id": f"svc-{i:04d}", "zone": "eu-west-1a", "owner": "core"} for i in range(600)]
    odd = range(10, 600, 50)  # 12 odd ones out (no owner), more than the cap of 10
    for i in odd:
        del items[i]["owner"]
    items[580]["id"] = "billing-gateway"
    out = _out(json.dumps(items, indent=2), "Where does billing-gateway run?")
    assert "billing-gateway" in out
    # The odd ones out still get some room.
    assert sum(f'"svc-{i:04d}"' in out for i in odd) >= 1


def test_bench_samples_have_no_personal_details():
    from importlib import resources

    for f in (resources.files("siftctx") / "bench_samples").iterdir():
        text = f.read_text(encoding="utf-8")
        for bad in ("/Users/", "/private/", "C:\\Users"):
            assert bad not in text, (f.name, bad)
        emails = set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", text))
        assert all(e.rsplit("@", 1)[1] == "example.com" for e in emails), (f.name, emails)
