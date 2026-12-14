import copy
import json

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
