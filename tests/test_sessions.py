"""Session notes: recorded from the conversation, injected once per session."""

import json
import sqlite3
import time

import httpx
from starlette.testclient import TestClient

from siftctx import config, sessions
from siftctx.cli import main
from siftctx.mcp_server import sessions_tool
from siftctx.pipeline import Settings, compress
from siftctx.proxy import build_app
from siftctx.store import Store, default_store


def claude_convo(extra_turns: int = 0, first: str = "Fix the refund total bug") -> list[dict]:
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "<system-reminder>today is Tuesday</system-reminder>"},
                {"type": "text", "text": first + " <private>token=abc123</private>"},
            ],
        },
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Looking."},
                {
                    "type": "tool_use",
                    "id": "r1",
                    "name": "Read",
                    "input": {"file_path": "/app/refunds.py"},
                },
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "r1",
                    "content": "def refund(): error_count = 0",
                }
            ],
        },
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "pytest -q"}}
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "b1",
                    "content": (
                        "....\nFAILED tests/test_orders.py::test_refund_total"
                        " - assert 90 == 100\n1 failed"
                    ),
                }
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "e1",
                    "name": "Edit",
                    "input": {"file_path": "/app/refunds.py", "old_string": "a", "new_string": "b"},
                }
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "e1", "content": "ok"}],
        },
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "Fixed: refunds now include tax."}],
        },
    ]
    for i in range(extra_turns):
        msgs.append({"role": "user", "content": [{"type": "text", "text": f"follow-up {i}"}]})
        msgs.append({"role": "assistant", "content": [{"type": "text", "text": f"answer {i}"}]})
    return msgs


def test_summarize_claude_conversation():
    note = sessions.summarize(claude_convo(), "messages")
    assert note["asks"] == ["Fix the refund total bug [private]"]  # reminder skipped
    assert note["read"] == ["/app/refunds.py"]
    assert note["edited"] == ["/app/refunds.py"]
    assert note["commands"] == ["pytest -q"]
    assert note["errors"] == [
        "FAILED tests/test_orders.py::test_refund_total - assert 90 == 100",
        "1 failed",
    ]
    assert note["last_answer"] == "Fixed: refunds now include tax."
    assert "abc123" not in json.dumps(note)  # <private> never stored
    # "error_count" in a Read result isn't an error line: only shell output counts.
    assert not any("error_count" in e for e in note["errors"])


def test_summarize_codex_responses():
    items = [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "add a retry"}],
        },
        {
            "type": "function_call",
            "call_id": "c1",
            "name": "shell",
            "arguments": json.dumps({"command": ["bash", "-lc", "npm test"]}),
        },
        {"type": "function_call_output", "call_id": "c1", "output": "Error: timeout after 5s"},
        {
            "type": "custom_tool_call",
            "call_id": "c2",
            "name": "apply_patch",
            "input": "*** Begin Patch\n*** Update File: src/http.ts\n@@\n*** End Patch",
        },
        {"type": "custom_tool_call_output", "call_id": "c2", "output": "Done"},
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Added a retry."}],
        },
    ]
    note = sessions.summarize(items, "input")
    assert note["commands"] == ["bash -lc npm test"]
    assert note["edited"] == ["src/http.ts"]
    assert note["errors"] == ["Error: timeout after 5s"]
    assert note["last_answer"] == "Added a retry."


def test_summarize_gemini_contents():
    contents = [
        {"role": "user", "parts": [{"text": "why is the build slow"}]},
        {
            "role": "model",
            "parts": [{"functionCall": {"name": "run_shell_command", "args": {"command": "make"}}}],
        },
        {
            "role": "user",
            "parts": [
                {
                    "functionResponse": {
                        "name": "run_shell_command",
                        "response": {"output": "warning: unused import"},
                    }
                }
            ],
        },
        {"role": "model", "parts": [{"text": "Caching is off."}]},
    ]
    note = sessions.summarize(contents, "contents")
    assert note["commands"] == ["make"]
    assert note["errors"] == ["warning: unused import"]
    assert note["last_answer"] == "Caching is off."


def test_session_key_stable_as_conversation_grows():
    a = sessions.session_key(claude_convo(), "messages", "claude", "app")
    b = sessions.session_key(claude_convo(extra_turns=3), "messages", "claude", "app")
    c = sessions.session_key(claude_convo(first="Something else"), "messages", "claude", "app")
    d = sessions.session_key(claude_convo(), "messages", "codex", "app")
    assert a == b and a != c and a != d


def first_turn(first: str) -> list[dict]:
    """The first request of a session: only the person's ask."""
    return claude_convo(first=first)[:1]


def start(store, first: str, project: str = "app") -> str:
    """Run a session: first turn (gets context), then a later turn with tool use."""
    ctx = sessions.observe(
        first_turn(first), "messages", "claude", project, store=store, inject=True
    )
    sessions.observe(
        claude_convo(first=first), "messages", "claude", project, store=store, inject=True
    )
    return ctx


def test_context_is_fixed_when_a_session_starts(tmp_path):
    store = Store(tmp_path / "s.db")
    assert start(store, "First task") == ""

    ctx = start(store, "Second task")
    assert "First task" in ctx and "Second task" not in ctx

    # More sessions happen; the second session's context doesn't change.
    start(store, "Third task")
    later = sessions.observe(
        claude_convo(2, first="Second task"), "messages", "claude", "app", store=store, inject=True
    )
    assert later == ctx

    # Other projects are separate.
    assert start(store, "Elsewhere", project="web") == ""


def test_no_context_mid_session_or_for_helper_calls(tmp_path):
    store = Store(tmp_path / "s.db")
    start(store, "First task")
    # Recording turned on while a session was already under way: no mid-session change.
    assert (
        sessions.observe(
            claude_convo(first="Already running"),
            "messages",
            "claude",
            "app",
            store=store,
            inject=True,
        )
        == ""
    )
    # A helper call (no tools offered, e.g. title generation) gets nothing.
    assert (
        sessions.observe(
            first_turn("Write a title"),
            "messages",
            "claude",
            "app",
            store=store,
            inject=True,
            has_tools=False,
        )
        == ""
    )


def test_cache_control_marker_does_not_change_the_session():
    turn1 = first_turn("Fix the bug")
    turn1[0]["content"][-1]["cache_control"] = {"type": "ephemeral"}
    turn2 = claude_convo(first="Fix the bug")
    turn2[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
    assert sessions.session_key(turn1, "messages", "claude", "app") == sessions.session_key(
        turn2, "messages", "claude", "app"
    )


def test_codex_sessions_sharing_agents_md_stay_separate():
    def convo(ask):
        return [
            {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": "<user_instructions>Use pnpm.</user_instructions>",
                    }
                ],
            },
            {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "<environment_context>cwd</environment_context>"}
                ],
            },
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": ask}]},
        ]

    a = sessions.session_key(convo("add retries"), "input", "codex", "app")
    b = sessions.session_key(convo("fix login"), "input", "codex", "app")
    assert a and b and a != b
    assert sessions.summarize(convo("add retries"), "input")["first_ask"] == "add retries"


def test_gemini_setup_preamble_is_not_the_session():
    def convo(ask):
        return [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            "This is the Gemini CLI. We are setting up the context."
                            " Today's date is Monday."
                        )
                    }
                ],
            },
            {"role": "model", "parts": [{"text": "Got it."}]},
            {"role": "user", "parts": [{"text": ask}]},
        ]

    assert sessions.session_key(convo("a"), "contents", "gemini", "p") != sessions.session_key(
        convo("b"), "contents", "gemini", "p"
    )
    assert sessions.summarize(convo("speed up build"), "contents")["first_ask"] == "speed up build"


def test_private_text_never_stored_in_any_shape(tmp_path):
    store = Store(tmp_path / "s.db")
    conv = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Do X <private>secret1"},
                {"type": "text", "text": "secret2</private> done"},
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "b",
                    "name": "Bash",
                    "input": {"command": "deploy <private>sk-live-123"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "b",
                    "content": (
                        "<private>\nERROR: password=hunter2\n</private>\nERROR: real failure"
                    ),
                }
            ],
        },
    ]
    sessions.observe(conv, "messages", "claude", "app", store=store)
    dump = json.dumps(store.execute("SELECT * FROM sessions")) + json.dumps(
        store.execute("SELECT * FROM sessions_fts")
    )
    for secret in ("secret1", "secret2", "sk-live-123", "hunter2"):
        assert secret not in dump
    assert "ERROR: real failure" in dump


def test_deleting_a_running_session_sticks(tmp_path):
    store = Store(tmp_path / "s.db")
    start(store, "Old task")
    ctx = start(store, "Live task")
    live = sessions.search("Live", "app", store=store)[0]["id"]
    assert sessions.delete(live, store=store)
    # Its next request: not re-recorded, same context (no mid-session prompt change).
    again = sessions.observe(
        claude_convo(1, first="Live task"), "messages", "claude", "app", store=store, inject=True
    )
    assert again == ctx
    assert sessions.search("Live", "app", store=store) == []
    assert [r["title"] for r in sessions.recent("app", store=store)] == ["Old task [private]"]


def test_deleted_session_is_removed_from_other_sessions_context(tmp_path):
    store = Store(tmp_path / "s.db")
    start(store, "Secret project plan")
    ctx = start(store, "Next task")
    assert "Secret project plan" in ctx
    old = sessions.search("Secret", "app", store=store)[0]["id"]
    sessions.delete(old, store=store)
    after = sessions.observe(
        claude_convo(1, first="Next task"), "messages", "claude", "app", store=store, inject=True
    )
    assert "Secret project plan" not in after


def test_codex_apply_patch_through_shell_counts_as_edit():
    items = [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "patch it"}],
        },
        {
            "type": "function_call",
            "call_id": "c",
            "name": "shell",
            "arguments": json.dumps(
                {
                    "command": [
                        "apply_patch",
                        "*** Begin Patch\n*** Update File: src/a.py\n*** End Patch",
                    ]
                }
            ),
        },
    ]
    note = sessions.summarize(items, "input")
    assert note["edited"] == ["src/a.py"] and note["commands"] == ["apply_patch"]


def test_odd_shapes_do_not_drop_the_note():
    conv = [
        {"role": "user", "content": "fix it"},
        {"role": "assistant", "tool_calls": ["not a dict"], "content": None},
        {"type": 5, "role": "user", "content": "and this"},
    ]
    assert sessions.summarize(conv, "messages")["asks"] == ["fix it", "and this"]


def test_trivial_requests_are_not_listed(tmp_path):
    store = Store(tmp_path / "s.db")
    one_line = [{"role": "user", "content": "Write a title for this chat"}]
    sessions.observe(one_line, "messages", "claude", "app", store=store)
    assert sessions.recent("app", store=store) == []
    sessions.observe(claude_convo(), "messages", "claude", "app", store=store)
    assert len(sessions.recent("app", store=store)) == 1


def test_search_show_delete(tmp_path):
    store = Store(tmp_path / "s.db")
    sessions.observe(claude_convo(), "messages", "claude", "app", store=store)
    hits = sessions.search("refund", "app", store=store)
    assert len(hits) == 1
    assert sessions.search("abc123", None, store=store) == []  # private text isn't indexed
    text = sessions.render(hits[0])
    assert "Edited: /app/refunds.py" in text and "pytest -q" in text
    assert sessions.delete(hits[0]["id"], store=store)
    assert sessions.search("refund", "app", store=store) == []


def test_sessions_tool_output_is_never_compressed():
    big = "\n".join(f"line {i} error maybe" for i in range(3000))
    msgs = [
        {"role": "user", "content": "what did we do"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c",
                    "type": "function",
                    "function": {"name": "mcp__siftctx__siftctx_sessions", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c", "content": big},
    ]
    assert not compress(msgs, Settings(reversible=False)).items


def _proxy(captured: list):
    def upstream(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    return TestClient(app, base_url="http://127.0.0.1")


def test_proxy_records_and_injects_once_per_session(monkeypatch):
    config.save({"sessions": {"record": True, "inject": True}})
    config.current.cache_clear()
    sent: list = []
    c = _proxy(sent)
    tools = [{"name": "Bash", "input_schema": {"type": "object"}}]

    def post(msgs):
        c.post("/v1/messages", json={"model": "m", "system": "S", "tools": tools, "messages": msgs})

    post(first_turn("Earlier work"))
    post(claude_convo(first="Earlier work"))
    post(first_turn("New work"))
    post(claude_convo(first="New work"))
    post(claude_convo(1, first="New work"))
    assert "Earlier sessions" not in sent[0]["system"]
    assert "Earlier work" in sent[2]["system"]
    assert sent[2]["system"] == sent[3]["system"] == sent[4]["system"]  # cache keeps hitting
    assert len(sessions.recent(None)) == 2


def test_context_still_sent_when_compression_fails(monkeypatch):
    config.save({"sessions": {"record": True, "inject": True}})
    config.current.cache_clear()
    sent: list = []
    c = _proxy(sent)
    tools = [{"name": "Bash", "input_schema": {"type": "object"}}]
    c.post(
        "/v1/messages",
        json={"model": "m", "system": "S", "tools": tools, "messages": first_turn("Earlier")},
    )
    c.post(
        "/v1/messages",
        json={
            "model": "m",
            "system": "S",
            "tools": tools,
            "messages": claude_convo(first="Earlier"),
        },
    )
    c.post(
        "/v1/messages",
        json={"model": "m", "system": "S", "tools": tools, "messages": first_turn("Now")},
    )

    def boom(*a, **k):
        raise RuntimeError("compressor bug")

    monkeypatch.setattr("siftctx.proxy.compress", boom)
    c.post(
        "/v1/messages",
        json={"model": "m", "system": "S", "tools": tools, "messages": claude_convo(first="Now")},
    )
    assert sent[3]["system"] == sent[2]["system"] and "Earlier" in sent[3]["system"]


def test_proxy_does_nothing_when_off():
    sent: list = []
    c = _proxy(sent)
    c.post("/v1/messages", json={"model": "m", "system": "S", "messages": claude_convo()})
    assert sent[0]["system"] == "S"
    assert sessions.recent(None) == []


def test_cli_on_off_and_mcp_tool(capsys, monkeypatch):
    monkeypatch.setenv("SIFTCTX_PROJECT", "app")
    assert main(["sessions", "on"]) == 0
    config.current.cache_clear()
    assert config.current().get("sessions", "record") is True
    assert config.current().get("sessions", "inject") is True
    sessions.observe(claude_convo(), "messages", "claude", "app")
    monkeypatch.setattr("siftctx.memory.current_project", lambda: "app")
    out = sessions_tool()
    assert "Fix the refund total bug" in out
    sid = sessions.recent("app")[0]["id"]
    assert "pytest -q" in sessions_tool(session_id=sid)
    assert main(["sessions", "off"]) == 0
    config.current.cache_clear()
    assert config.current().get("sessions", "record") is False


def test_dashboard_sessions_api():
    from siftctx import dashboard_api

    sessions.observe(claude_convo(), "messages", "claude", "app")
    c = _proxy([])
    data = c.get("/siftctx/api/sessions").json()
    assert data["recording"] is False
    (s,) = data["sessions"]
    assert s["title"].startswith("Fix the refund total bug") and s["edited"] == 1
    assert c.get("/siftctx/api/sessions?q=refund").json()["sessions"]
    assert c.delete(f"/siftctx/api/sessions/{s['id']}").status_code == 403  # needs the token
    token = {"x-siftctx-token": dashboard_api.dashboard_token()}
    assert c.delete(f"/siftctx/api/sessions/{s['id']}", headers=token).json() == {"deleted": True}
    other = TestClient(c.app, base_url="http://attacker.example")
    assert other.get("/siftctx/api/sessions").status_code == 403
    keys = {(x["section"], x["key"]) for x in dashboard_api.current_settings()["settings"]}
    assert {("sessions", "record"), ("sessions", "inject")} <= keys


def test_same_slash_command_sessions_stay_apart_with_client_ids():
    init = [
        {
            "role": "user",
            "content": "<command-name>/init</command-name>\nPlease analyze this codebase.",
        }
    ]
    a = sessions.session_key(init, "messages", "claude", "app", client_id="s1")
    b = sessions.session_key(init, "messages", "claude", "app", client_id="s2")
    assert a != b


def test_client_conversation_id_from_requests():
    uid = "user_abc_account_1111_session_12345678-aaaa-bbbb-cccc-1234567890ab"
    cid = sessions.client_conversation_id
    assert cid({"metadata": {"user_id": uid}}) == "12345678-aaaa-bbbb-cccc-1234567890ab"
    as_json = json.dumps({"session_id": "12345678-aaaa-bbbb-cccc-1234567890ab"})
    assert cid({"metadata": {"user_id": as_json}}) == "12345678-aaaa-bbbb-cccc-1234567890ab"
    assert cid({"prompt_cache_key": "conv-9"}) == "conv-9"
    assert cid({"model": "m"}) == ""


def test_helper_call_never_claims_a_session(tmp_path):
    store = Store(tmp_path / "s.db")
    start(store, "Old task")
    # A title request with the same first text arrives before the real first turn.
    assert (
        sessions.observe(
            first_turn("New task"),
            "messages",
            "claude",
            "app",
            store=store,
            inject=True,
            has_tools=False,
        )
        == ""
    )
    ctx = sessions.observe(
        first_turn("New task"), "messages", "claude", "app", store=store, inject=True
    )
    assert "Old task" in ctx


def test_unclosed_injected_looking_tag_keeps_the_ask():
    assert sessions.typed_text("use <ide_x> tag then more text") == "use <ide_x> tag then more text"
    assert sessions.typed_text("<system-reminder>x</system-reminder>do it") == "do it"


def test_incremental_note_matches_full_parse(tmp_path):
    store = Store(tmp_path / "s.db")
    full = claude_convo(3, first="Incremental")
    for n in range(1, len(full) + 1):
        sessions.observe(full[:n], "messages", "claude", "app", store=store)
    row = sessions.search("Incremental", "app", store=store)[0]
    assert row["note"] == sessions.summarize(full, "messages")


def test_older_database_without_deleted_column_still_records(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, project TEXT NOT NULL DEFAULT '',"
        " agent TEXT NOT NULL DEFAULT '', started REAL NOT NULL, updated REAL NOT NULL,"
        " title TEXT NOT NULL DEFAULT '', note TEXT NOT NULL,"
        " useful INTEGER NOT NULL DEFAULT 0, context TEXT NOT NULL DEFAULT '')"
    )
    now = time.time()
    conn.execute(
        "INSERT INTO sessions (id, project, started, updated, title, note, useful)"
        " VALUES ('old1', 'app', ?, ?, 'Earlier work', '{}', 1)",
        (now, now),
    )
    conn.commit()
    conn.close()

    store = Store(path)
    assert [r["id"] for r in sessions.recent("app", store=store)] == ["old1"]
    assert store.execute("SELECT deleted FROM sessions") == [(0,)]


def test_injected_tags_with_attributes_are_not_typed_text():
    reminder = '<system-reminder id="ab4d">\nbackground\n</system-reminder>'
    assert sessions.typed_text(reminder + "\nfix the login bug") == "fix the login bug"
    assert sessions.typed_text(reminder) == ""
    # Markup someone typed as part of a request stays.
    for typed in (
        'why is <a href="/x">this</a> broken',
        '<div class="card">why is this misaligned</div>',
        '<Button onClick="x">Save</Button>',
        '<div class="a">one</div> fix this <div>two</div>',
    ):
        assert sessions.typed_text(typed) == typed


def test_column_added_by_another_process_meanwhile_is_fine(tmp_path, monkeypatch):
    path = tmp_path / "s.db"
    Store(path)
    real = sqlite3.connect

    class Stale(sqlite3.Connection):
        """Sees the columns as they were before another process added them."""

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA table_info"):
                sql = "SELECT 0, '' WHERE 0"
            return super().execute(sql, *args)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, factory=Stale, **k))
    assert Store(path).execute("SELECT count(*) FROM sessions") == [(0,)]
