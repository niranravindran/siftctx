"""Request inspector, limit run-out times and the APIs behind them."""

import json

from starlette.testclient import TestClient

from siftctx import limits, pipeline, proxy
from siftctx.config import current
from siftctx.dashboard_api import dashboard_token
from siftctx.store import default_store

HOUR = 3600


def _window(used, key="5h", reset=5 * HOUR):
    return {"key": key, "used": used, "reset": reset}


def test_run_out_time_follows_the_average_pace():
    # The 5-hour window began at 0. Half used after 2 hours: gone after 4.
    assert limits.runs_out(_window(0.5), seen=2 * HOUR) == 4 * HOUR
    assert limits.runs_out(_window(0.3), seen=2 * HOUR) is None  # lasts until the reset
    assert limits.runs_out(_window(0.5), seen=60) is None  # too early to say
    assert limits.runs_out(_window(0.05), seen=2 * HOUR) is None
    assert limits.runs_out(_window(1.0), seen=2 * HOUR) is None
    assert limits.runs_out(_window(0.5, reset=None), seen=2 * HOUR) is None


def test_run_out_time_reaches_alerts_and_their_text():
    limits.record(
        "claude",
        {
            "anthropic-ratelimit-unified-status": "allowed",
            "anthropic-ratelimit-unified-5h-utilization": "0.9",
            "anthropic-ratelimit-unified-5h-reset": str(5 * HOUR),
        },
        now=3 * HOUR,
    )
    (alert,) = limits.alerts(now=3 * HOUR + 1)
    assert round(alert["runs_out"]) == 12000
    assert "At this pace it runs out" in limits.alert_text(alert)[1]
    assert limits.alerts(now=6 * HOUR) == []  # after the reset


def _client():
    return TestClient(proxy.build_app(), base_url="http://127.0.0.1:8787")


def test_request_items_and_preview():
    text = "\n".join(f"line {i} ok" for i in range(3000)) + "\nERROR: boom"
    call = {"type": "tool_use", "id": "a", "name": "Bash", "input": {}}
    msgs = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": [call]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": text}]},
    ]
    store = default_store()
    proxy.process_request(
        json.dumps({"model": "m", "messages": msgs}).encode(),
        pipeline.Settings(),
        store,
        current(),
        agent="claude",
        upstream="anthropic",
    )
    recent = store.dashboard(0, HOUR)["recent"][0]
    client = _client()
    url = "/siftctx/api/request-items"
    # The time goes through JSON and back, as in the page.
    params = {"ts": json.dumps(recent["ts"]), "agent": recent["log_agent"]}
    (item,) = client.get(url, params=params).json()["items"]
    assert item["tool"] == "Bash" and item["before"] > item["after"] and item["ref"]
    assert client.get(url, params={"ts": "x"}).status_code == 400
    preview = f"/siftctx/api/originals/{item['ref']}/preview"
    assert client.get(preview).status_code == 403  # tool output needs the page token
    head = {"x-siftctx-token": dashboard_token()}
    got = client.get(preview, headers=head).json()
    assert got["found"] and not got["same"]
    assert "ERROR: boom" in got["text"] and len(got["text"]) < len(text)
    assert store.stats()["requests"] == 1  # a preview isn't a request


def test_run_out_time_already_past_is_not_shown():
    window = {
        "anthropic-ratelimit-unified-status": "allowed",
        "anthropic-ratelimit-unified-5h-utilization": "0.8",
        "anthropic-ratelimit-unified-5h-reset": str(5 * HOUR),
    }
    limits.record("claude", window, now=1.5 * HOUR)
    assert limits.latest("claude", now=1.6 * HOUR)["windows"][0]["runs_out"]
    assert limits.latest("claude", now=4.5 * HOUR)["windows"][0]["runs_out"] is None
