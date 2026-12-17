"""Work that must not be repeated on every turn, and a generous time budget."""

import time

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


def test_request_json_round_trips_without_orjson_and_on_odd_values(monkeypatch):
    import json

    from siftctx import proxy

    for payload in ({"a": 2**70, "s": "x"}, {"s": "\ud83d cut emoji"}, {"s": "héllo"}):
        assert json.loads(proxy._dumps(payload)) == payload
    assert proxy._loads(b'{"s": "\\ud83d"}') == {"s": "\ud83d"}
    monkeypatch.setattr(proxy, "_orjson", None)
    assert json.loads(proxy._dumps({"s": "héllo", "n": 1})) == {"s": "héllo", "n": 1}
