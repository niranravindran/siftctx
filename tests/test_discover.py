"""`siftctx discover`: what is recorded about results left alone, and the report."""

import json

import pytest

from siftctx import config, discover, proxy
from siftctx import store as store_mod
from siftctx.cli import main
from siftctx.pipeline import Settings, compress
from siftctx.store import Store, default_store, ref_for


def _msgs(*results):
    out = [{"role": "user", "content": "go"}]
    for i, (tool, text) in enumerate(results):
        fn = {"name": tool, "arguments": json.dumps({"file_path": f"/f{i}"})}
        out.append(
            {
                "role": "assistant",
                "tool_calls": [{"id": f"c{i}", "type": "function", "function": fn}],
            }
        )
        out.append({"role": "tool", "tool_call_id": f"c{i}", "content": text})
    return out


def _words(seed, n=900):
    return "\n".join(f"{seed} item{i} {i * 7919 % 1000}" for i in range(n // 5))


def _send(store, msgs, settings=None):
    res = compress(msgs, settings or Settings(), store)
    store.record("claude", "openai", "m", res, project="shop")
    return res


def _rows(store):
    return {(r["tool"], r["reason"]): r for r in store.discover()["rows"]}


# Few enough lines that everything is kept: compressing saves nothing.
INCOMPRESSIBLE = "\n".join(
    f"{i} " + " ".join(f"w{i * j}x" for j in range(1, 30)) for i in range(25)
)


def test_reasons_are_recorded_once_per_output(tmp_path):
    store = Store(tmp_path / "s.db")
    msgs = _msgs(
        ("Read", _words("read")),
        ("Edit", _words("edit")),
        ("Bash", _words("short", 250)),
        ("Bash", INCOMPRESSIBLE),
        ("Bash", "tiny"),
    )
    for _ in range(3):
        _send(store, msgs)
    rows = _rows(store)
    assert set(rows) == {
        ("Read", "protected"),
        ("Edit", "protected"),
        ("Bash", "below_threshold"),
        ("Bash", "saved_little"),
    }
    assert all(r["outputs"] == 1 for r in rows.values())
    assert store.discover()["tokens"] == sum(r["tokens"] for r in rows.values())
    again = Store(tmp_path / "s.db")  # after a restart
    _send(again, msgs)
    assert _rows(again) == rows
    json.dumps(again.discover())


def test_no_content_is_stored(tmp_path):
    store = Store(tmp_path / "s.db")
    text = _words("secret")
    _send(store, _msgs(("Read", text)))
    assert store.get(ref_for(text)) is None
    row = store.execute("SELECT * FROM left_log")[0]
    assert "secret" not in str(row) and row[0] == ref_for(text)


def test_recent_results_leave_the_report_once_compressed(tmp_path):
    store = Store(tmp_path / "s.db")
    settings = Settings(protect_recent=1)
    log = "\n".join(f"line {i} of the log" for i in range(400))
    _send(store, _msgs(("Bash", log)), settings)
    assert _rows(store)[("Bash", "recent")]["setting"] == "compression.protect_recent"
    _send(store, _msgs(("Bash", log), ("Bash", "ok")), settings)
    assert _rows(store) == {}


def test_repeated_read_still_counts_its_first_copy(tmp_path):
    store = Store(tmp_path / "s.db")
    msgs = _msgs(("Read", _words("same")), ("Read", _words("same")))
    msgs[3]["tool_calls"][0]["function"]["arguments"] = msgs[1]["tool_calls"][0]["function"][
        "arguments"
    ]
    res = _send(store, msgs)
    assert [i.kind for i in res.items] == ["repeat_read"]
    assert _rows(store)[("Read", "protected")]["outputs"] == 1


def test_poorly_compressed_results_are_reported(tmp_path):
    store = Store(tmp_path / "s.db")
    text = INCOMPRESSIBLE + "\n" + "\n".join(f"filler {i} " + "x y z " * 9 for i in range(20))
    for _ in range(2):
        res = _send(store, _msgs(("Bash", text)))
    assert res.tokens_after > res.tokens_before / 2 and res.items
    row = _rows(store)[("Bash", "compressed_little")]
    assert row["outputs"] == 1 and row["tokens"] == res.items[0].tokens_after


def test_advice_never_suggests_compressing_edits():
    for tool in ("Edit", "Write", "mcp__fs__edit_file", "apply_patch", "NotebookEdit"):
        for reason in discover.REASONS:
            assert discover.advice(tool, reason, "")["setting"] is None
    assert discover.advice("Read", "protected", "file")["setting"] == "compression.aggressive"
    assert discover.advice("Read", "recent", "file")["setting"] == "compression.keep_fresh"
    assert discover.advice("mcp__siftctx__siftctx_retrieve", "protected", "")["setting"] is None
    assert discover.advice("Bash", "below_threshold", "code")["setting"].endswith("code_min_tokens")


def test_history_is_logged_over_several_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "LEFT_PER_REQUEST", 4)
    store = Store(tmp_path / "s.db")
    msgs = _msgs(*[("Read", _words(f"r{i}")) for i in range(10)])
    for expected in (4, 8, 10, 10):
        _send(store, msgs)
        assert _rows(store)[("Read", "protected")]["outputs"] == expected


def test_history_already_seen_costs_no_writes(tmp_path):
    store = Store(tmp_path / "s.db")
    msgs = _msgs(*[("Read", _words(f"r{i}")) for i in range(10)])
    _send(store, msgs)
    res = compress(msgs, Settings(), store)
    assert len(res.left) == 10 and store._new_left(res.left) == {}


def test_lone_surrogates_do_not_break_the_request(tmp_path):
    body = json.dumps({"model": "m", "messages": _msgs(("Read", "\ud800 x" * 400))}).encode()
    store = Store(tmp_path / "s.db")
    cfg = config.Config()
    out = proxy.process_request(body, Settings(dedupe_reads=False), store, cfg, "t", "openai")
    assert json.loads(out) == json.loads(body)


@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_command(flag, capsys):
    main(["discover"])
    assert "Nothing recorded yet" in capsys.readouterr().out
    _send(default_store(), _msgs(("Read", _words("a")), ("Edit", _words("b"))))
    assert main(["discover", "--days", "7", *flag]) == 0
    out = capsys.readouterr().out
    if flag:
        assert {r["tool"] for r in json.loads(out)["rows"]} == {"Read", "Edit"}
    else:
        assert "compression.aggressive" in out and "for Read\n" in out and "each distinct" in out


def _client(store, host="127.0.0.1"):
    from starlette.testclient import TestClient

    return TestClient(proxy.build_app(store=store), base_url=f"http://{host}")


def test_dashboard_discover(tmp_path):
    store = Store(tmp_path / "s.db")
    _send(store, _msgs(("Read", _words("a")), ("Edit", _words("b"))))
    url = "/siftctx/api/discover"
    data = _client(store).get(url).json()
    assert data["tokens"] == store.discover()["tokens"] > 0
    why = {r["tool"]: (r["why"], r["setting"]) for r in data["rows"]}
    assert why["Read"] == ("never compressed", "compression.aggressive")
    assert why["Edit"] == ("never compressed", None)
    assert _client(store).get(url + "?since=99999999999").json()["rows"] == []
    for bad in ("x", "nan", "inf"):
        assert _client(store).get(f"{url}?since={bad}").status_code == 400
    assert _client(store, "evil.example").get(url).status_code == 403


def test_dashboard_rules(tmp_path):
    store = Store(tmp_path / "s.db")
    url = "/siftctx/api/rules"
    assert _client(store).get(url).json() == {"rules": [], "problems": []}
    config.config_path().write_text(
        '[[rules]]\ntool = "Bash"\ndrop = ["^ok"]\n[[rules]]\ntool = "Read"\n', encoding="utf-8"
    )
    config.current.cache_clear()
    data = _client(store).get(url).json()
    assert data["rules"] == [{"tool": "Bash", "command": "", "keep": [], "drop": ["^ok"]}]
    assert data["problems"] == ["rule 2 ignored: it needs keep or drop"]
    assert _client(store, "evil.example").get(url).status_code == 403
