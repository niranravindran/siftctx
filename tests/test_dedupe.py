"""Repeated file reads become a pointer to the earlier copy; duplicate tool definitions go."""

import copy
import json

import httpx
from starlette.testclient import TestClient

from siftctx import config
from siftctx.mcp_server import retrieve
from siftctx.pipeline import Settings, compress, compress_contents, compress_input, dedupe_tools
from siftctx.proxy import build_app
from siftctx.store import Store, default_store
from tests.test_features import py_source

PATH = "/repo/src/config.py"


def source() -> str:
    return py_source(80)  # contains "raise ConfigError('missing region')"


def anthropic(calls: list[tuple[str, dict, str]]) -> list[dict]:
    """One tool call per (tool, input, output), Anthropic Messages format."""
    msgs: list[dict] = [{"role": "user", "content": [{"type": "text", "text": "Fix the config"}]}]
    for i, (tool, args, output) in enumerate(calls):
        msgs.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"t{i}", "name": tool, "input": args}],
            }
        )
        msgs.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": output}],
            }
        )
    return msgs


def result(msgs: list[dict], i: int):
    return msgs[2 + 2 * i]["content"][0]["content"]


def read(path=PATH, text=None):
    return ("Read", {"file_path": path}, source() if text is None else text)


# ---------------------------------------------------------------- reads, per format


def test_anthropic_repeated_read_points_to_earlier_copy(tmp_path):
    store = Store(tmp_path / "s.db")
    msgs = anthropic([read(), ("Bash", {"command": "pytest"}, "ok"), read()])
    r = compress(msgs, store=store)
    assert result(r.messages, 0) == source()  # the earlier copy is never touched
    later = result(r.messages, 2)
    assert later.startswith("[siftctx ref=") and f"earlier read of {PATH} above" in later
    # The needle is still in the request (earlier copy) and the original is retrievable.
    assert "missing region" in json.dumps(r.messages)
    item = next(i for i in r.items if i.kind == "repeat_read")
    assert item.tool == "Read" and item.tokens_after < item.tokens_before
    assert store.get(item.ref) == source()


def test_openai_chat_repeated_read():
    def call(i, name, args):
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"c{i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }

    msgs = [
        {"role": "user", "content": "Fix the config"},
        call(0, "read_file", {"path": PATH}),
        {"role": "tool", "tool_call_id": "c0", "content": source()},
        call(1, "read_file", {"path": PATH}),
        {"role": "tool", "tool_call_id": "c1", "content": source()},
    ]
    out = compress(msgs).messages
    assert out[2]["content"] == source()
    assert out[4]["content"].startswith("[siftctx ref=")
    assert "missing region" in "\n".join(m["content"] or "" for m in out)


def test_responses_repeated_read():
    items = [{"type": "message", "role": "user", "content": "Fix the config"}]
    for i in range(2):
        items.append(
            {
                "type": "function_call",
                "call_id": f"c{i}",
                "name": "read_file",
                "arguments": json.dumps({"path": PATH}),
            }
        )
        items.append({"type": "function_call_output", "call_id": f"c{i}", "output": source()})
    out = compress_input(items).messages
    assert out[2]["output"] == source()
    assert out[4]["output"].startswith("[siftctx ref=")


def test_gemini_repeated_read_without_call_ids():
    contents = [{"role": "user", "parts": [{"text": "Fix the config"}]}]
    for _ in range(2):
        contents.append(
            {
                "role": "model",
                "parts": [{"functionCall": {"name": "read_file", "args": {"absolute_path": PATH}}}],
            }
        )
        contents.append(
            {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": "read_file",
                            "response": {"output": source()},
                        }
                    }
                ],
            }
        )
    out = compress_contents(contents).messages
    first = out[2]["parts"][0]["functionResponse"]["response"]
    later = out[4]["parts"][0]["functionResponse"]["response"]
    assert first == {"output": source()}
    assert set(later) == {"output"} and later["output"].startswith("[siftctx ref=")


def blocks(cache_control=None):
    block = {"type": "text", "text": source()}
    if cache_control:
        block["cache_control"] = cache_control
    return [block]


def test_repeated_read_keeps_cache_control_on_the_marker_block():
    ephemeral = {"type": "ephemeral"}
    msgs = anthropic([read(text=blocks(ephemeral)), read(text=blocks(ephemeral))])
    out = compress(msgs).messages
    assert result(out, 0) == blocks(ephemeral)
    later = result(out, 1)
    assert isinstance(later, list) and len(later) == 1
    assert later[0]["cache_control"] == ephemeral and later[0]["type"] == "text"
    assert is_pointer(later[0]["text"])


def test_repeated_read_matches_on_text_not_block_fields():
    """The same file text with a cache breakpoint on only one copy is still a repeat."""
    msgs = anthropic([read(text=blocks()), read(text=blocks({"type": "ephemeral"}))])
    later = result(compress(msgs).messages, 1)
    assert is_pointer(later[0]["text"]) and later[0]["cache_control"] == {"type": "ephemeral"}


# ---------------------------------------------------------------- when reads are kept


def is_pointer(value) -> bool:
    return isinstance(value, str) and value.startswith("[siftctx ref=") and "earlier read" in value


def test_edit_in_between_keeps_later_read():
    edit = ("Edit", {"file_path": PATH, "old_string": "a", "new_string": "b"}, "updated")
    out = compress(anthropic([read(), edit, read()])).messages
    assert result(out, 2) == source()
    # Without the edit, the same reads are deduplicated.
    bash = ("Bash", {"command": "pytest"}, "ok")
    assert is_pointer(result(compress(anthropic([read(), bash, read()])).messages, 2))


def test_edit_without_a_path_keeps_later_read():
    """An edit whose target can't be seen counts as touching every file."""
    out = compress(anthropic([read(), ("apply_patch", {}, "done"), read()])).messages
    assert result(out, 2) == source()
    other = ("apply_patch", {"path": "/repo/other.py"}, "done")
    assert is_pointer(result(compress(anthropic([read(), other, read()])).messages, 2))


def test_edit_of_another_file_still_dedupes():
    edit = ("Edit", {"file_path": "/repo/src/other.py"}, "updated")
    out = compress(anthropic([read(), edit, read()])).messages
    assert is_pointer(result(out, 2))


def test_changed_content_or_other_path_kept():
    changed = source().replace("missing region", "missing zone")
    out = compress(anthropic([read(), read(text=changed), read("/repo/b.py"), read()])).messages
    assert result(out, 1) == changed
    assert result(out, 2) == source()
    assert is_pointer(result(out, 3))  # the unchanged re-read of PATH still dedupes


def test_earlier_copy_compressed_keeps_later_read(tmp_path):
    """Aggressive mode: the first read is stale and compressed, so the later one stays whole."""
    store = Store(tmp_path / "s.db")
    settings = Settings(aggressive=True, keep_fresh=2)
    bash = ("Bash", {"command": "ls"}, "ok")
    out = compress(anthropic([read(), bash, bash, bash, read()]), settings, store=store).messages
    assert result(out, 0).startswith("[siftctx ref=")  # stale read compressed
    assert result(out, 4) == source()  # so the later read is kept exact
    # Within `keep_fresh` of each other the later read points back instead.
    near = Settings(aggressive=True, keep_fresh=4)
    out = compress(anthropic([read(), bash, bash, bash, read()]), near, store=store).messages
    assert result(out, 0) == source() and is_pointer(result(out, 4))


def test_earlier_copy_cleared_by_client_keeps_later_read():
    cleared = "[Old tool result content cleared]"
    out = compress(anthropic([read(text=cleared), read(), read()])).messages
    assert result(out, 0) == cleared and result(out, 1) == source()
    assert is_pointer(result(out, 2))  # points to the full copy, not the cleared one


def test_protect_recent_and_switch_off_keep_later_read():
    msgs = anthropic([read(), read()])
    assert result(compress(msgs, Settings(protect_recent=1)).messages, 1) == source()
    assert result(compress(msgs, Settings(dedupe_reads=False)).messages, 1) == source()
    assert is_pointer(result(compress(msgs, Settings()).messages, 1))


def test_small_reads_left_alone():
    small = "x = 1\n"
    b = "/repo/b.py"
    out = compress(anthropic([read(text=small), read(text=small), read(b), read(b)])).messages
    assert result(out, 1) == small
    assert is_pointer(result(out, 3))


# ---------------------------------------------------------------- determinism and caching


def test_repeated_read_deterministic():
    msgs = anthropic([read(), read()])
    snapshot = copy.deepcopy(msgs)
    a = compress(msgs).messages
    b = compress(copy.deepcopy(snapshot)).messages
    assert a == b and msgs == snapshot  # same output, input untouched
    assert is_pointer(result(a, 1))


def test_each_result_changes_at_most_once_as_session_grows(tmp_path):
    """Standard and aggressive: no result flips back and forth over turns."""
    store = Store(tmp_path / "s.db")
    bash = ("Bash", {"command": "ls"}, "ok")
    calls = [read(), bash, read()] + [bash] * 12 + [read()]
    for settings in (Settings(), Settings(aggressive=True, keep_fresh=3)):
        history: dict[int, list[str]] = {}
        for n in range(1, len(calls) + 1):
            out = compress(anthropic(calls[:n]), settings, store=store).messages
            for i in range(n):
                seen = history.setdefault(i, [])
                text = json.dumps(result(out, i))
                if not seen or seen[-1] != text:
                    seen.append(text)
        assert all(len(v) <= 2 for v in history.values()), settings
        # The first read is never replaced by a pointer; the second is.
        assert json.loads(history[2][-1]).startswith("[siftctx ref=")


def test_aggressive_pinned_earlier_copy_stays_verbatim(tmp_path):
    """Once a later read points to it, the earlier copy is not compressed when it goes stale."""
    store = Store(tmp_path / "s.db")
    settings = Settings(aggressive=True, keep_fresh=2)
    bash = ("Bash", {"command": "ls"}, "ok")
    out = compress(anthropic([read(), bash, read()] + [bash] * 6), settings, store=store)
    assert result(out.messages, 0) == source()
    assert result(out.messages, 2).startswith("[siftctx ref=")


def test_settings_switches_in_config_and_cache_key():
    cfg = type("C", (), {"compression": {"dedupe_reads": False, "dedupe_tools": False}})()
    s = Settings.from_config(cfg)
    assert not s.dedupe_reads and not s.dedupe_tools and not s.share_tool_descriptions
    keys = {
        Settings().cache_key(),
        Settings(dedupe_reads=False).cache_key(),
        Settings(dedupe_tools=False).cache_key(),
        Settings(share_tool_descriptions=True).cache_key(),
    }
    assert len(keys) == 4


def test_retrieve_returns_repeated_read():
    r = compress(anthropic([read(), read()]))
    ref = next(i.ref for i in r.items if i.kind == "repeat_read")
    assert default_store().get(ref) == source()
    assert "missing region" in retrieve(ref, "ConfigError")


# ---------------------------------------------------------------- tool definitions

LONG = "Run a query against the project database and return rows. " * 12


def test_exact_duplicate_tools_dropped_anthropic_and_responses():
    a = {"name": "query", "description": LONG, "input_schema": {"type": "object"}}
    b = {"name": "list", "description": "List things.", "input_schema": {"type": "object"}}
    new, before, after = dedupe_tools([a, b, copy.deepcopy(a)])
    assert new == [a, b] and after < before
    resp = {"type": "function", "name": "query", "description": LONG, "parameters": {}}
    assert dedupe_tools([resp, copy.deepcopy(resp)])[0] == [resp]


def test_exact_duplicate_tools_dropped_openai_chat_and_gemini():
    fn = {"type": "function", "function": {"name": "q", "description": LONG, "parameters": {}}}
    assert dedupe_tools([fn, copy.deepcopy(fn)])[0] == [fn]
    decl = {"name": "q", "description": LONG, "parameters": {}}
    other = {"name": "r", "description": "R.", "parameters": {}}
    tools = [{"functionDeclarations": [decl, other]}, {"functionDeclarations": [dict(decl)]}]
    assert dedupe_tools(tools)[0] == [{"functionDeclarations": [decl, other]}]


def test_gemini_tool_left_without_declarations_drops_the_empty_list():
    """Gemini rejects an empty functionDeclarations; the tool's other keys stay."""
    decl = {"name": "q", "description": LONG, "parameters": {}}
    tools = [
        {"functionDeclarations": [decl]},
        {"functionDeclarations": [dict(decl)], "googleSearch": {}},
    ]
    new = dedupe_tools(tools)[0]
    assert new == [{"functionDeclarations": [decl]}, {"googleSearch": {}}]
    assert tools[1]["functionDeclarations"] == [decl]  # input untouched


def test_tools_without_duplicates_untouched_and_switch_off():
    a = {"name": "query", "description": LONG, "input_schema": {"type": "object"}}
    b = {"name": "other", "description": LONG, "input_schema": {"type": "object"}}
    assert dedupe_tools([a, b]) is None  # same description, different tool: kept by default
    assert dedupe_tools([a, copy.deepcopy(a)], Settings(dedupe_tools=False)) is None
    assert dedupe_tools(None) is None


def test_shared_descriptions_opt_in_and_deterministic():
    a = {"name": "query", "description": LONG, "input_schema": {"type": "object"}}
    b = {"name": "other", "description": LONG, "input_schema": {"type": "object"}}
    short = {"name": "s", "description": "Short.", "input_schema": {}}
    dup_short = {"name": "t", "description": "Short.", "input_schema": {}}
    settings = Settings(share_tool_descriptions=True)
    tools = [a, b, short, dup_short]
    new, _, _ = dedupe_tools(tools, settings)
    assert new[0] == a and new[2:] == [short, dup_short]  # short descriptions left alone
    assert new[1]["description"] == "Same description as the query tool."
    assert tools[1]["description"] == LONG  # input not mutated
    assert dedupe_tools(copy.deepcopy(tools), settings)[0] == new


def test_proxy_drops_duplicate_tool_definitions():
    seen = {}

    def upstream(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    app = build_app(
        store=default_store(), transport=httpx.MockTransport(upstream), cfg=config.Config()
    )
    client = TestClient(app, base_url="http://127.0.0.1")
    tool = {"name": "query", "description": LONG, "input_schema": {"type": "object"}}
    body = {
        "model": "c",
        "tools": [tool, copy.deepcopy(tool)],
        "messages": [{"role": "user", "content": "hi"}],
    }
    client.post("/v1/messages", json=body, headers={"anthropic-version": "1"})
    assert seen["body"]["tools"] == [tool]
