"""Corrections people typed, session search, and the note after a compaction."""

import json

import httpx
import pytest
from starlette.testclient import TestClient

from siftctx import cli, config, dashboard_api, learn, memory, sessions, tokens
from siftctx.mcp_server import sessions_tool
from siftctx.proxy import build_app
from siftctx.store import Store, default_store

CLIENT = "12345678-aaaa-bbbb-cccc-1234567890ab"
TOOLS = [{"name": "Bash", "input_schema": {"type": "object"}}]
CONTINUED = (
    "This session is being continued from a previous conversation that ran out of context. "
    "The summary below covers the earlier portion of the conversation.\n\nSummary: billing work."
)
CODEX_CONTINUED = (
    "Another language model started to solve this problem and produced a summary of its "
    "thinking process. Here is the summary: billing work."
)


@pytest.fixture(autouse=True)
def fresh_process():
    sessions._PROGRESS.clear()
    learn._SEEN.clear()


def user(text):
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def says(text):
    return {"role": "assistant", "content": [{"type": "text", "text": text}]}


def uses(cid, name, result="ok", **args):
    return [
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": cid, "name": name, "input": args}],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": cid, "content": result}],
        },
    ]


def before(secret=""):
    return [
        user(f"Add tax to the invoices {secret}"),
        *uses("e1", "Edit", file_path="/app/billing.py"),
        *uses("b1", "Bash", "ERROR: tax table missing", command="make test"),
        *uses("b2", "Bash", "ERROR: bad import", command="make lint"),
        *uses("b3", "Bash", "all good, 0 errors", command="make lint"),
        says("Tests still fail."),
        user("Never round prices before summing."),
        *uses("e2", "Edit", file_path="/app/prices.py"),
        says("Understood."),
    ]


@pytest.fixture
def proxy():
    """Returns (send, sent): post a request through the proxy, and what went upstream."""
    sent: list = []

    def upstream(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(store=default_store(), transport=httpx.MockTransport(upstream))
    client = TestClient(app, base_url="http://127.0.0.1")

    def send(messages, headers=None, tools=TOOLS, session=CLIENT):
        body = {"model": "m", "system": "S", "messages": messages}
        if tools:
            body["tools"] = tools
        if session:
            body["metadata"] = {"user_id": json.dumps({"session_id": session})}
        headers = {"x-siftctx-project": "app", "x-siftctx-agent": "claude", **(headers or {})}
        client.post("/v1/messages", json=body, headers=headers)
        return sent[-1]

    send.client = client
    return send


def turn_on(**values):
    config.save({"sessions": {"record": True, "after_compaction": True, **values}})
    config.current.cache_clear()


# ---------------------------------------------------------------- recording corrections


def texts(**kw):
    return [r["text"] for r in learn.pending("app", **kw)]


def test_background_prompts_are_never_recorded(proxy):
    history = [user("Always run the linter first."), says("ok")]
    # Sent with the agent's usual tools, after the real conversation, then dropped.
    proxy([*history, user("Suggest a next prompt. Never suggest more than one.")])
    proxy([*history, user("Write a recap. Do not mention files.")])
    # A title request: one message, no tools.
    proxy([user("Never use more than five words in the title.")], tools=None)
    proxy([*history, user("go on"), says("done"), user("bye")])
    assert texts(noise=True) == ["Always run the linter first."]
    assert learn.pending("app")[0]["count"] == 1  # the resent history counts once


def test_toolless_chats_are_recorded_once_answered(proxy):
    proxy([user("Always answer in French.")], tools=None, session="")
    assert texts() == []
    proxy([user("Always answer in French."), says("Oui"), user("ok")], tools=None, session="")
    assert texts() == ["Always answer in French."]


def test_same_correction_again_counts_again(proxy):
    chat = [user("Never push to main."), says("ok")]
    proxy([*chat, user("Never push to main.")])
    proxy([*chat, user("Never push to main."), says("sorry"), user("fine")])
    assert learn.pending("app")[0]["count"] == 2


def test_subagent_and_tool_side_text_is_not_the_persons(proxy):
    brief = [user("Never edit files, only look."), *uses("r", "Read", file_path="/a")]
    proxy(brief, headers={"x-claude-code-agent-id": "a1"})
    proxy(brief, headers={"x-openai-subagent": "review"})
    skill = uses("s", "Skill")
    skill[1]["content"].append({"type": "text", "text": "Always follow this skill's steps."})
    proxy([user("start"), *skill, says("ok"), user("next")])
    command = "<command-name>/check</command-name>\nNever skip a step."
    proxy([user(command), says("ok"), user("next")])
    assert texts(noise=True) == []


def test_codex_corrections_are_recorded(proxy):
    def item(role, text):
        kind = "output_text" if role == "assistant" else "input_text"
        return {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}

    def send(items, **extra):
        proxy.client.post(
            "/v1/responses",
            json={"model": "m", "input": items, "prompt_cache_key": "c1", **extra},
            headers={"x-siftctx-project": "app"},
        )

    ask = item("user", "Always use pnpm here.")
    call = {"type": "function_call", "call_id": "1", "name": "shell", "arguments": "{}"}
    done = {"type": "function_call_output", "call_id": "1", "output": "ok"}
    send([ask])
    assert texts() == []
    send([ask, call, done])
    assert texts() == ["Always use pnpm here."]
    # With previous_response_id only new items are sent: there is no later look at them.
    send([item("user", "Never touch the lockfile.")], previous_response_id="r1")
    assert set(texts()) == {"Always use pnpm here.", "Never touch the lockfile."}


def test_private_text_is_not_learned(proxy):
    typed = "Never log <private>hunter2</private> anywhere.\nAlways use tabs."
    proxy([user(typed), says("ok"), user("next")])
    assert texts(noise=True) == ["Always use tabs."]


# ---------------------------------------------------------------- filtering and grouping


@pytest.mark.parametrize(
    "text",
    [
        "Don't use mocks in the integration tests.",
        "ok, never push to main",
        "Run the linter and never skip it",
        "When you add a route, always add a test.",
        "I told you to use pnpm",
        "send a notification rather than an email",
        "that's wrong, the total includes tax",
    ],
)
def test_typed_instructions_are_plausible(text):
    assert learn.detect_corrections(text) and learn.plausible(text)


@pytest.mark.parametrize(
    "text",
    [
        "The worker never retries a failed upload.",
        "It returns a list rather than a dict.",
        "**Never** used by the client",
        "Fix: always close the file.",
        "// Do not change this value",
        "Things to avoid:",
        "Never read config.py:12 directly",
        "Do not call any tools.",
        "Skills that don't run in a shell",
    ],
)
def test_descriptions_and_markup_are_not(text):
    assert not learn.plausible(text)


def test_pasted_documents_and_fixed_prompts_are_hidden_not_deleted(tmp_path):
    store = Store(tmp_path / "s.db")
    learn.record("Always use tabs.\nNever use emojis.", "p", store=store)
    learn.record("\n".join(f"Never do thing number {w}." for w in "abcd"), "p", store=store)
    for _ in range(3):  # the same sentences together, word for word, again and again
        learn.record("Never offer legal advice.\nAlways quote the source.", "p", store=store)
    assert {r["text"] for r in learn.pending("p", store)} == {
        "Always use tabs.",
        "Never use emojis.",
    }
    assert len(learn.pending("p", store, noise=True)) == 8


def test_patterns_group_near_duplicates(tmp_path):
    store = Store(tmp_path / "s.db")
    for text in (
        "Don't push to the main branch.",
        "please do not push to main branch",
        "Never push to the main branch!",
        "Always push to the main branch.",
        "Use pnpm, not npm.",
        "Use npm, not pnpm.",
        "Always use python 3.11 in this project",
        "Always use python 3.12 in this project",
    ):
        learn.record(text, "p", store=store)
    learn.record("Don't push to the main branch.", "p", store=store)
    learn.record("Don't push to the main branch.", "other", store=store)
    got = learn.patterns("p", store)
    assert got == learn.patterns("p", store)
    assert (got[0]["text"], got[0]["count"], len(got[0]["ids"])) == (
        "Don't push to the main branch.",
        4,
        3,
    )
    assert len(got[0]["variants"]) == 2
    assert len(got) == 6  # opposites, swapped alternatives and versions stay apart
    assert len(learn.patterns(None, store)) == 7  # projects aren't mixed


def test_learn_cli_settles_a_group(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SIFTCTX_PROJECT", "p")
    learn.record("Don't push to the main branch.", "p")
    learn.record("please do not push to main branch", "p")
    learn.record("The worker never retries.", "p")
    assert cli.main(["learn"]) == 0
    out = capsys.readouterr().out
    assert "also:" in out and "worker" not in out and "1 more" in out
    cli.main(["learn", "--show-hidden"])
    assert "The worker never retries." in capsys.readouterr().out
    target = tmp_path / "AGENTS.md"
    cli.main(["learn", "--apply", str(target)])
    assert target.read_text().count("push to") == 1
    assert [r["text"] for r in learn.pending("p", noise=True)] == ["The worker never retries."]


def test_corrections_api_groups_and_settles(proxy):
    learn.record("Don't push to the main branch.", "p")
    learn.record("please do not push to main branch", "p")
    learn.record("The worker never retries.", "p")
    data = proxy.client.get("/siftctx/api/corrections").json()
    (row,) = data["corrections"]
    assert row["count"] == 2 and data["hidden"] == 1
    token = {"x-siftctx-token": dashboard_api.dashboard_token()}
    url = f"/siftctx/api/corrections/{row['id']}"
    assert proxy.client.post(url, json={"action": "memory"}, headers=token).json() == {"ok": True}
    assert learn.patterns("p") == [] and len(memory.list_memories("p")) == 1


# ---------------------------------------------------------------- searching sessions


def test_find_by_text_file_and_error(tmp_path):
    store = Store(tmp_path / "s.db")
    sessions.observe(before(), "messages", "claude", "app", store=store)
    other = [user("Update the docs"), *uses("w", "Write", file_path="/app/README.md"), says("ok")]
    sessions.observe(other, "messages", "claude", "app", store=store)

    def ids(**kw):
        return [r["title"] for r in sessions.find(project="app", store=store, **kw)]

    assert ids(file="BILLING") == ids(error="tax table") == ["Add tax to the invoices"]
    assert ids(query="docs") == ids(file="readme") == ["Update the docs"]
    assert ids(query="docs", file="billing") == [] and ids(file="100%") == []
    assert len(ids()) == 2
    (row,) = sessions.find(query="round", store=store)
    assert ("instruction", "Never round prices before summing.") in row["matches"]
    line = sessions.index_lines([row]).splitlines()[0]
    assert line.startswith(row["id"]) and "2 edited" in line


def test_sessions_tool_and_cli_index_then_details(monkeypatch, capsys):
    monkeypatch.setenv("SIFTCTX_PROJECT", "app")
    sessions.observe(before(), "messages", "claude", "app")
    sid = sessions.recent("app")[0]["id"]
    index = sessions_tool(file="billing.py")
    assert sid in index and "edited: /app/billing.py" in index and "make test" not in index
    assert "make test" not in sessions_tool(query="invoices", index=True)
    assert "make test" in sessions_tool(query="invoices")  # as before
    both = sessions_tool(session_id=f"{sid}, nope")
    assert "make test" in both and "No session 'nope'" in both
    assert "No recorded sessions match" in sessions_tool(error="segfault")

    assert cli.main(["sessions", "search", "--error", "tax table"]) == 0
    assert sid in capsys.readouterr().out
    assert cli.main(["sessions", "search", "invoices"]) == 0
    assert "make test" in capsys.readouterr().out
    assert cli.main(["sessions", "search"]) == 2
    assert cli.main(["sessions", "show", sid, "nope"]) == 1


def test_sessions_api_filters(proxy):
    sessions.observe(before(), "messages", "claude", "app")
    get = proxy.client.get
    (s,) = get("/siftctx/api/sessions?file=billing").json()["sessions"]
    assert s["matches"] == [{"kind": "edited", "text": "/app/billing.py"}]
    assert get("/siftctx/api/sessions?error=segfault").json()["sessions"] == []


# ---------------------------------------------------------------- after a compaction


def compacted(*more, summary=CONTINUED):
    return [user(summary), says("Understood."), user("carry on"), *more]


def test_note_after_compaction_is_added_once_and_never_changes(proxy):
    turn_on()
    history = before("<private>card 4242</private>")
    assert proxy(history)["system"] == "S"
    proxy([*history, user("Write a detailed summary. Never call a tool.")])  # then dropped
    first = proxy(compacted())["system"]
    assert first.startswith("S\n\nNotes from before this conversation was compacted")
    for expected in (
        "Add tax to the invoices",
        "Never round prices before summing.",
        "/app/billing.py",
        "make test: ERROR: tax table missing",
    ):
        assert expected in first
    assert "make lint" not in first  # it ran clean afterwards
    assert "4242" not in first and "Never call a tool" not in first

    more = uses("b9", "Bash", "ERROR: new problem", command="make deploy")
    assert proxy(compacted(*more))["system"] == first
    # Other work in the project, a restarted process and helper calls don't change it.
    proxy([user("Unrelated"), *uses("x", "Edit", file_path="/z")], session=CLIENT[::-1])
    sessions._PROGRESS.clear()
    assert proxy(compacted(*more, says("a"), user("b")))["system"] == first
    assert proxy(compacted(*more), tools=None)["system"] == first


def test_second_compaction_carries_earlier_notes(proxy):
    turn_on()
    proxy(before())
    proxy(
        compacted(
            *uses("b", "Bash", "passed", command="make test"),
            *uses("c", "Bash", "ERROR: no disk", command="make image"),
            *uses("e", "Edit", file_path="/app/image.py"),
        )
    )
    text = proxy(compacted(summary=CONTINUED + " More."))["system"]
    assert "Never round prices" in text and "/app/billing.py" in text and "/app/image.py" in text
    assert "make image: ERROR: no disk" in text and "tax table" not in text
    assert "being continued" not in text  # not mistaken for something the person asked


def test_no_note_when_off_or_nothing_known(proxy):
    config.save({"sessions": {"record": True}})
    config.current.cache_clear()
    proxy(before())
    assert proxy(compacted())["system"] == "S"


def test_turning_it_on_later_does_not_change_a_running_conversation(tmp_path):
    store = Store(tmp_path / "s.db")

    def see(conv, on, **kw):
        kw = {"client_id": CLIENT, "store": store, **kw}
        return sessions.observe(conv, "messages", "claude", "app", after_compaction=on, **kw)

    see(before(), False)
    assert see(compacted(), False) == ""
    assert see(compacted(says("x")), True) == ""


def test_no_note_without_the_same_conversation_id(tmp_path):
    store = Store(tmp_path / "s.db")

    def see(conv, **kw):
        kw = {"store": store, "after_compaction": True, **kw}
        return sessions.observe(conv, "messages", "claude", "app", **kw)

    see(before())
    assert see(compacted()) == ""  # no id: can't tell whose it is
    see(before(), client_id="one", subagent="a1")
    assert see(compacted(), client_id="one") == ""  # a sub-agent's work isn't the main one's
    assert see(compacted(), client_id="two") == ""
    assert "billing.py" in see(compacted(), client_id="one", subagent="a1")


def test_deleting_a_session_removes_it_from_the_note(proxy):
    turn_on()
    proxy(before())
    sid = sessions.recent("app")[0]["id"]
    assert "billing.py" in proxy(compacted())["system"]
    sessions.delete(sid)
    assert proxy(compacted())["system"] == "S"


def test_note_stays_within_its_limit(tmp_path):
    store = Store(tmp_path / "s.db")
    conv = [user("Start " + "long words " * 60)]
    for i in range(30):
        name = f"/app/some/quite/deep/folder/module_{i}/implementation_{i}.py"
        conv += [
            user(f"Never change the behaviour of module number {i}, " + "it matters " * 20),
            *uses(f"e{i}", "Edit", file_path=name),
            *uses(f"b{i}", "Bash", "ERROR: " + "broken thing " * 15, command=f"make target{i}"),
        ]
    kw = {"client_id": CLIENT, "store": store, "after_compaction": True}
    sessions.observe(conv, "messages", "claude", "app", **kw)
    text = sessions.observe(compacted(), "messages", "claude", "app", **kw)
    assert 200 < tokens.count_text(text) <= sessions.COMPACTED_TOKENS
    assert "more not listed" in text


@pytest.mark.parametrize("sealed", [False, True])
def test_codex_compaction(tmp_path, sealed):
    store = Store(tmp_path / "s.db")

    def item(role, text):
        return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}

    patch = "*** Begin Patch\n*** Update File: src/a.py\n*** End Patch"
    work = [
        {"type": "custom_tool_call", "call_id": "1", "name": "apply_patch", "input": patch},
        {"type": "custom_tool_call_output", "call_id": "1", "output": "ok"},
    ]
    marker = item("user", CODEX_CONTINUED)
    if sealed:  # the provider compacted it
        marker = {"type": "compaction", "encrypted_content": "gAAAA-opaque"}

    def see(items):
        kw = {"client_id": "c1", "store": store, "after_compaction": True}
        return sessions.observe(items, "input", "codex", "app", **kw)

    ask = item("user", "Rename the module")
    assert see([ask]) == see([ask, *work]) == ""
    note = see([ask, marker, item("user", "go on")])  # Codex keeps the first message
    assert "src/a.py" in note and "Rename the module" in note
    assert see([ask, marker, item("user", "go on"), *work, item("user", "more")]) == note
    assert len(sessions.recent("app", store=store)) == 2


def test_earlier_session_list_survives_compaction(proxy):
    turn_on(inject=True, after_compaction=False)
    proxy([user("Older work")], session="")
    proxy([user("Older work"), *uses("1", "Edit", file_path="/a")], session="")
    start = proxy(before()[:1])["system"]
    assert "Older work" in start
    proxy(before())
    assert proxy(compacted())["system"] == start


def test_message_after_a_background_request_is_not_missed(tmp_path):
    store = Store(tmp_path / "s.db")
    history = [user("Start"), says("ok")]
    for last in ("Suggest a next prompt.", "Also fix the footer"):
        sessions.observe([*history, user(last)], "messages", "claude", "app", store=store)
    full = [*history, user("Also fix the footer"), says("done")]
    sessions.observe(full, "messages", "claude", "app", store=store)
    assert sessions.recent("app", store=store)[0]["note"] == sessions.summarize(full, "messages")


def test_older_store_gets_the_new_columns(tmp_path):
    path = tmp_path / "s.db"
    store = Store(path)
    sessions.observe(before(), "messages", "claude", "app", store=store)
    row = store.execute("SELECT id, note FROM sessions")[0]
    note = {k: v for k, v in json.loads(row[1]).items() if k not in ("instructions", "open")}
    store.execute("UPDATE sessions SET note = ? WHERE id = ?", (json.dumps(note), row[0]))
    store.execute("ALTER TABLE sessions DROP COLUMN client")
    store.execute("ALTER TABLE sessions DROP COLUMN compacted")
    again = Store(path)
    assert "billing.py" in sessions.render(sessions.find(file="billing", store=again)[0])
    assert "billing.py" in sessions.compacted_text(sessions.recent("app", store=again))


def test_setting_is_listed_and_off_by_default():
    entry = next(
        s for s in dashboard_api.current_settings()["settings"] if s["key"] == "after_compaction"
    )
    assert entry["value"] is False and entry["group"] == "Session notes"
    assert cli.main(["sessions", "on", "--after-compaction"]) == 0
    config.current.cache_clear()
    assert config.current().get("sessions", "after_compaction") is True


def test_messages_recorded_in_the_same_clock_tick_stay_apart(tmp_path, monkeypatch):
    """On Windows several messages shared a timestamp and looked like one paste."""
    monkeypatch.setattr(learn.time, "time", lambda: 1_800_000_000.0)
    store = Store(tmp_path / "s.db")
    texts = [f"Always use the {w} helper." for w in ("date", "money", "retry", "cache", "queue")]
    for t in texts:
        learn.record(t, "p", store=store)
    assert {r["text"] for r in learn.pending("p", store)} == set(texts)
