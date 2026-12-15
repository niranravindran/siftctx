"""Aggressive mode: lower thresholds, tighter limits for stale results, old reads."""

from siftctx.pipeline import Settings, compress
from siftctx.store import Store
from tests.test_compress import big_log
from tests.test_features import py_source


def conversation(results: list[tuple[str, str]]) -> list[dict]:
    """An Anthropic conversation with one tool call per (tool name, output) pair."""
    msgs: list[dict] = [{"role": "user", "content": [{"type": "text", "text": "Fix the build"}]}]
    for i, (tool, output) in enumerate(results):
        msgs.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": f"t{i}", "name": tool, "input": {}}],
            }
        )
        msgs.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": output}],
            }
        )
    return msgs


def result_text(msgs: list[dict], i: int) -> str:
    return msgs[2 + 2 * i]["content"][0]["content"]


def medium_output() -> str:
    return "\n".join(f"line {i} of moderately sized output with words" for i in range(25))


def test_aggressive_compresses_results_standard_mode_leaves(tmp_path):
    store = Store(tmp_path / "s.db")
    msgs = conversation([("Bash", medium_output())])
    assert not compress(msgs, store=store).items
    assert compress(msgs, Settings(aggressive=True), store=store).items


def test_old_reads_compressed_recent_reads_and_edits_kept(tmp_path):
    store = Store(tmp_path / "s.db")
    source = py_source(80)
    results = [("Read", source), ("Edit", source)] + [("Bash", "ok")] * 3 + [("Read", source)]
    msgs = conversation(results)
    settings = Settings(aggressive=True, keep_fresh=2)
    out = compress(msgs, settings, store=store).messages

    assert result_text(out, 0).startswith("[siftctx ref=")  # stale read: compressed
    assert result_text(out, 1) == source  # edits are never touched
    assert result_text(out, 5) == source  # recent read: kept exact

    # Standard mode never touches reads.
    plain = compress(msgs, store=store).messages
    assert result_text(plain, 0) == source


def test_stale_results_compress_harder(tmp_path):
    store = Store(tmp_path / "s.db")
    log = big_log()
    msgs = conversation([("Bash", log)] + [("Bash", "ok")] * 3 + [("Bash", log + "\nend")])
    out = compress(msgs, Settings(aggressive=True, keep_fresh=2), store=store)
    stale, fresh = result_text(out.messages, 0), result_text(out.messages, 4)
    assert "FATAL disk full" in stale and "FATAL disk full" in fresh  # errors kept
    assert len(stale) < len(fresh)


def test_stale_result_is_stable_on_later_turns(tmp_path):
    """Once a result is stale, later turns compress it identically (prompt cache)."""
    store = Store(tmp_path / "s.db")
    settings = Settings(aggressive=True, keep_fresh=2)
    base = [("Bash", big_log())] + [("Bash", "ok")] * 3
    first = compress(conversation(base), settings, store=store).messages
    later = compress(conversation(base + [("Bash", "ok")] * 4), settings, store=store).messages
    assert result_text(first, 0) == result_text(later, 0)


def test_originals_stay_retrievable(tmp_path):
    store = Store(tmp_path / "s.db")
    source = py_source(80)
    msgs = conversation([("Read", source)] + [("Bash", "ok")] * 3)
    r = compress(msgs, Settings(aggressive=True, keep_fresh=1), store=store)
    ref = next(i.ref for i in r.items if i.tool == "Read")
    assert store.get(ref) == source


def test_aggressive_from_config():
    class Cfg:
        compression = {"aggressive": True, "keep_fresh": 5}

    s = Settings.from_config(Cfg())
    assert s.aggressive and s.keep_fresh == 5
    assert not Settings.from_config(type("C", (), {"compression": {}})()).aggressive


def test_stats_report_tool_output_and_overall_savings(tmp_path):
    from siftctx.pipeline import compress as run

    store = Store(tmp_path / "s.db")
    msgs = conversation([("Bash", big_log())])
    msgs[0]["content"][0]["text"] = "Fix the build. " + "context " * 4000  # non-tool tokens
    r = run(msgs, store=store)
    store.record("claude", "anthropic", "m", r)
    s = store.stats()
    assert s["tool_tokens_before"] > s["tool_tokens_after"] > 0
    assert s["tool_percent_saved"] > s["percent_saved"] > 0


def test_session_bench_aggressive_sends_less():
    from siftctx import bench

    std, agg = bench.run_session(turns=10)
    assert std["tokens_before"] == agg["tokens_before"]
    assert agg["tokens_after"] < std["tokens_after"] < std["tokens_before"]
