"""Work that must not be repeated on every turn, and a generous time budget."""

import json
import time

import pytest

from siftctx import bench, images, pipeline
from siftctx.pipeline import Settings, compress
from tests.test_features import png_b64


def _screenshot_turn(data):
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": data},
                },
                {"type": "text", "text": "what is wrong here?"},
            ],
        }
    ]


def test_a_screenshot_in_the_history_is_shrunk_once(monkeypatch):
    monkeypatch.setattr(pipeline, "_IMAGE_CACHE", pipeline._LRU(16))
    calls = []
    real = images.shrink
    monkeypatch.setattr(images, "shrink", lambda *a, **k: calls.append(1) or real(*a, **k))
    msgs = _screenshot_turn(png_b64(3000, 2000))
    first = compress(msgs)
    second = compress(msgs)  # the agent resends the whole conversation
    assert len(calls) == 1
    assert first.messages == second.messages  # same bytes, so the prompt cache hits
    assert not first.items[0].repeat and second.items[0].repeat


def test_counting_pass_leaves_the_input_alone():
    msgs = bench._session_messages(4)[-1]
    snapshot = repr(msgs)
    compress(msgs)
    assert repr(msgs) == snapshot


def test_session_compresses_within_budget():
    # ~270k tokens on the last turn; about 0.6 s on a laptop. The bound leaves
    # room for slow CI machines but fails if every turn redoes all the work.
    requests = bench._session_messages(60)
    settings = Settings()
    pipeline._CACHE.data.clear()
    started = time.perf_counter()
    for msgs in requests:
        compress(msgs, settings=settings)
    assert time.perf_counter() - started < 3


def test_dashboard_reads_do_not_wait_for_the_writer(tmp_path):
    import threading

    from siftctx.store import Store

    store = Store(tmp_path / "s.db")
    done = threading.Event()
    reader = threading.Thread(target=lambda: (store.dashboard(0, 3600), done.set()))
    with store._lock:  # the proxy is in the middle of a write
        reader.start()
        ok = done.wait(2)
    reader.join()
    assert ok, "dashboard query blocked behind the proxy's write lock"
    assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_tool_results_without_content_are_left_as_they_are():
    msgs = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "x", "name": "Bash"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x"}]},
        {"role": "tool", "tool_call_id": "y"},
    ]
    out = compress(msgs).messages
    assert "content" not in msgs[1]["content"][0] and "content" not in msgs[2]
    assert "content" not in out[1]["content"][0] and "content" not in out[2]


def test_request_json_round_trips_on_odd_values():
    from siftctx import proxy

    for payload in ({"a": 2**70, "s": "x"}, {"s": "\ud83d cut emoji"}, {"s": "héllo", "n": 1}):
        assert json.loads(proxy._dumps(payload)) == payload
    assert proxy._loads(b'{"s": "\\ud83d"}') == {"s": "\ud83d"}
    # Compact UTF-8, so a rewritten request is never larger than it needs to be.
    assert proxy._dumps({"s": "héllo", "n": [1, 2]}) == '{"s":"héllo","n":[1,2]}'.encode()


@pytest.mark.parametrize(
    "extra", [b"1e999", b"-1e999", b"NaN", b"[" * 100_000 + b"]" * 100_000], ids=lambda b: b[:6]
)
def test_a_body_we_cannot_write_back_is_forwarded_unchanged(tmp_path, extra):
    from siftctx import config, proxy
    from siftctx.pipeline import Settings
    from siftctx.store import Store

    log = "\n".join(f"2026-01-01 10:00:{i % 60:02d} INFO worker {i} finished" for i in range(800))
    messages = json.dumps([{"role": "tool", "tool_call_id": "c", "content": log}]).encode()
    body = b'{"model":"m","messages":' + messages + b',"x":' + extra + b"}"
    store = Store(tmp_path / "s.db")
    out = proxy.process_request(
        body, Settings(), store, config.Config(), agent="t", upstream="openai"
    )
    assert out == body
    # The same request without the odd value is compressed.
    fine = b'{"model":"m","messages":' + messages + b"}"
    out = proxy.process_request(
        fine, Settings(), store, config.Config(), agent="t", upstream="openai"
    )
    assert len(out) < len(fine) / 2


def test_requests_never_go_through_orjson():
    """orjson can corrupt memory on crafted requests (CVE-2026-120506, CVE-2026-111186)."""
    import subprocess
    import sys

    code = """
import sys, types
fake = types.ModuleType("orjson")
def boom(*a, **k):
    raise SystemExit("orjson was used")
fake.loads = fake.dumps = boom
sys.modules["orjson"] = fake
from siftctx import proxy
assert proxy._loads(proxy._dumps({"a": [["x", 1]]})) == {"a": [["x", 1]]}
"""
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
