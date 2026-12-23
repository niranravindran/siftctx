"""Project detection, retrieval tracking, the quality benchmark and image speed."""

import json

from siftctx import bench, config, mcp_server, pipeline, proxy, sessions
from siftctx.store import Store


def _process(store, payload, project="", upstream="anthropic"):
    cfg = config.current()
    proxy.process_request(
        json.dumps(payload).encode(),
        pipeline.Settings(),
        store,
        cfg,
        agent="t",
        upstream=upstream,
        project=project,
    )
    return store.execute("SELECT project FROM request_log ORDER BY rowid DESC LIMIT 1")[0][0]


def test_project_read_from_claude_code_system_prompt(tmp_path):
    store = Store(tmp_path / "s.db")
    payload = {
        "model": "m",
        "system": [
            {"type": "text", "text": "# Env\n - Primary working directory: /home/me/shop\n"}
        ],
        "messages": [{"role": "user", "content": "hi"}],
    }
    assert _process(store, payload) == "shop"
    assert _process(store, payload, project="named") == "named"  # the header wins


def test_project_read_from_codex_environment_and_windows_paths():
    def item(text):
        return {"role": "user", "content": [{"type": "input_text", "text": text}]}

    env = "<environment_context>\n  <cwd>C:\\work\\api</cwd>\n</environment_context>"
    assert sessions.project_from_request({}, [item(env)]) == "api"
    later = [item(env), item("<cwd>/tmp/other</cwd>")]
    assert sessions.project_from_request({}, later) == "api"  # stable as the chat grows


def test_project_not_taken_from_tool_output_or_replies():
    text = "Working directory: /etc/evil"
    conv = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": text},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": text}]},
        {"type": "function_call_output", "call_id": "b", "output": text},
        {"role": "tool", "tool_call_id": "c", "content": text},
    ]
    assert sessions.project_from_request({}, conv) == ""


def test_project_does_not_change_after_the_first_turn():
    """A later message naming a folder switched memories and session notes mid-chat."""
    env = "<environment_context><cwd>/srv/build</cwd></environment_context>"
    first = [{"role": "user", "content": "fix it"}]
    later = [*first, {"role": "assistant", "content": "ok"}, {"role": "user", "content": env}]
    assert sessions.project_from_request({}, first) == ""
    assert sessions.project_from_request({}, later) == ""


def test_project_not_taken_from_pasted_text():
    line = "Working directory: /srv/build"
    paste = [{"role": "user", "content": f"CI log:\n{line}\n<cwd>/evil</cwd>"}]
    assert sessions.project_from_request({}, paste) == ""
    note = [{"role": "user", "content": f"<system-reminder>\n{line}\n</system-reminder>\nhi"}]
    assert sessions.project_from_request({}, note) == "build"
    assert sessions.project_from_request({}, [{"role": "developer", "content": line}]) == "build"
    for item in (
        {"role": "function", "name": "f", "content": line},
        {"type": "reasoning", "content": [{"type": "text", "text": "<cwd>/evil</cwd>"}]},
    ):
        assert sessions.project_from_request({}, [item]) == ""


def test_failed_retrieval_log_does_not_hide_newer_originals(tmp_path):
    import sqlite3
    import time

    path = tmp_path / "s.db"
    reader, proxy_store = Store(path), Store(path)
    ref = proxy_store.put("first original")
    lock = sqlite3.connect(path)
    lock.execute("BEGIN IMMEDIATE")
    started = time.perf_counter()
    assert "first original" in mcp_server.retrieve(ref, store=reader, by_agent=True)
    assert time.perf_counter() - started < 3  # doesn't wait the full 10 s for a statistic
    lock.rollback()
    lock.close()
    assert not reader._conn.in_transaction
    reader.get(ref)
    assert reader.get(proxy_store.put("second original")) == "second original"


def test_retrievals_counted_per_tool(tmp_path):
    store = Store(tmp_path / "s.db")
    log = "\n".join(f"line {i} ok" for i in range(3000))

    def turn(text, call_id):
        return [
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": {}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": call_id, "content": text}],
            },
        ]

    msgs = [{"role": "user", "content": "go"}, *turn(log, "a"), *turn(log + "\nmore", "b")]
    payload = {"model": "m", "messages": msgs}
    _process(store, payload)
    _process(store, payload)  # resent history isn't new output
    assert store.retrievals() == [{"name": "Bash", "outputs": 2, "fetched": 0, "percent": 0.0}]
    ref = store.execute("SELECT ref FROM item_log WHERE ref IS NOT NULL LIMIT 1")[0][0]
    mcp_server.retrieve(f" {ref}\n", store=store, by_agent=True)
    mcp_server.retrieve(ref, store=store)  # the CLI: a person, not an agent
    mcp_server.retrieve(ref, query="line 7", store=store, by_agent=True)
    mcp_server.retrieve(ref, offset=100, store=store, by_agent=True)  # a later page
    mcp_server.retrieve("missing", store=store, by_agent=True)
    assert store.execute("SELECT COUNT(*) FROM retrieval_log WHERE ref != ''") == [(2,)]
    assert store.retrievals()[0]["fetched"] == 1
    assert store.dashboard(0, 3600)["retrievals"][0]["percent"] == 50.0


def test_quality_benchmark_keeps_errors_and_asked_for_facts():
    for r in bench.run_quality(seeds=5):
        assert r["compressed"] == r["recoverable"] == 5, r
        assert r["errors_kept"] == r["asked_kept"] == 5, r


def test_png_encoding_skips_the_slow_optimize_pass(monkeypatch):
    """optimize=True held a request for over half a second on a large screenshot."""
    import base64
    import io

    from PIL import Image

    from siftctx import images

    buf = io.BytesIO()
    Image.new("RGB", (2400, 1600), (10, 20, 30)).save(buf, format="PNG")
    seen = []
    save = Image.Image.save
    monkeypatch.setattr(
        Image.Image, "save", lambda self, *a, **kw: (seen.append(kw), save(self, *a, **kw))[1]
    )
    assert images.shrink(base64.b64encode(buf.getvalue()).decode(), "image/png", 1568)
    assert seen and not any(kw.get("optimize") for kw in seen if kw.get("format") == "PNG")


def test_colour_check_uses_the_current_stdout(monkeypatch):
    """The stream was bound at import, so a replaced, closed stdout broke setup."""
    import io
    import sys

    from siftctx import ui

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(sys, "stdout", Terminal())
    assert ui.bold("x") != "x"
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert ui.bold("x") == "x"


def test_opening_the_store_does_not_need_the_write_lock(tmp_path):
    import sqlite3

    path = tmp_path / "s.db"
    Store(path)
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    try:
        assert Store(path).retrievals() == []  # would wait 10 s, then fail
    finally:
        writer.rollback()
        writer.close()
