"""Time Siftctx adds per request, and proof that speed-ups don't change output.

The golden digests pin the exact compressed bytes (and token counts) for the
`siftctx bench` samples and the simulated session. A performance change must
leave them as they are; if a change is meant to alter output, update them in
the same commit and say why.
"""

import hashlib
import json
import random
import time
from dataclasses import asdict

import pytest

from siftctx import bench, compressors, config, pipeline, proxy, tokens
from siftctx.pipeline import Settings, compress
from siftctx.store import Store
from tests.test_features import png_b64

# sha256 of every output below, with the chars/4 estimate and with tiktoken.
GOLDEN_ESTIMATE = "3712aefd8ecb1157fdd59300391ee046dec5867e4c310eae203a302544354fa5"
GOLDEN_TIKTOKEN = "84959fc7e770f60b5e5a9e223e63fc01bd6813c855395c9b45e966b11cf4866b"


def _clear_caches():
    pipeline._CACHE.data.clear()
    pipeline._IMAGE_CACHE.data.clear()
    tokens.clear_cache()


def _non_ascii(text: str) -> str:
    # Characters that fold differently under re.IGNORECASE than under str.lower().
    lines = text.split("\n")
    for i in range(0, len(lines), 97):
        lines[i] = "ſegfault İn modüle K " + lines[i]
    return "\n".join(lines)


def _anthropic(i: int, text: str, image: str) -> list[dict]:
    return [
        {"role": "user", "content": [{"type": "text", "text": "Why did refund_total fail?"}]},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {}}],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": f"t{i}",
                    "content": [
                        {"type": "text", "text": text},
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/png", "data": image},
                        },
                    ],
                }
            ],
        },
    ]


def _outputs(store: Store) -> str:
    out = []

    def add(res):
        out.append(
            [res.messages, res.tokens_before, res.tokens_after, [asdict(i) for i in res.items]]
        )

    modes = (
        Settings(),
        Settings(aggressive=True),
        Settings(reversible=False),
        Settings(protect_recent=2, budget_tokens=50_000),
    )
    for settings in modes:
        for sc in bench.SCENARIOS:
            text = sc.make(random.Random(42))
            for variant in (text, _non_ascii(text)):
                msgs = [
                    {"role": "user", "content": sc.question},
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": sc.tool, "arguments": "{}"},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c1", "content": variant},
                ]
                add(compress(msgs, settings=settings, store=store))
        for msgs in bench._session_messages(30):
            add(compress(msgs, settings=settings, store=store))
        image = png_b64(1800, 1200)
        for i, sc in enumerate(bench.SCENARIOS):
            add(compress(_anthropic(i, sc.make(random.Random(i)), image), settings, store))
    blob = json.dumps(out, sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(blob).hexdigest()


@pytest.fixture
def clean_caches():
    _clear_caches()
    yield
    _clear_caches()


def test_output_is_unchanged_with_the_estimate(tmp_path, monkeypatch, clean_caches):
    monkeypatch.setattr(tokens, "_encoder", lambda: None)
    assert _outputs(Store(tmp_path / "s.db")) == GOLDEN_ESTIMATE


def test_output_is_unchanged_with_tiktoken(tmp_path, clean_caches):
    if tokens._encoder() is None:
        pytest.skip("tiktoken not installed")
    assert _outputs(Store(tmp_path / "s.db")) == GOLDEN_TIKTOKEN


# ---------------------------------------------------------------- fast paths


def _reference_matching_lines(text, terms):
    """matching_lines as it was: one case-insensitive regex over the raw text."""
    import bisect
    import re

    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    found, last = [], -1
    for m in compressors.matcher(terms).finditer(text):
        line = bisect.bisect_right(starts, m.start()) - 1
        if line != last:
            found.append(line)
            last = line
    return found


_REFERENCE_NORMALISERS = [
    (r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?", "<ts>", 0),
    (r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", "<uuid>", 2),
    (r"\b0x[0-9a-f]+\b", "<hex>", 2),
    (r"\b[0-9a-f]{12,}\b", "<hex>", 2),
    (r"\d+(?:\.\d+)?", "#", 0),
]


def _reference_template(line):
    import re

    for pattern, repl, flags in _REFERENCE_NORMALISERS:
        line = re.sub(pattern, repl, line, flags=flags)
    return line.strip()


def _fuzz_lines(seed, n, alphabet):
    r = random.Random(seed)
    return ["".join(r.choice(alphabet) for _ in range(r.randint(0, 60))) for _ in range(n)]


_ALPHABET = (
    "0123456789abcdefABCDEFxX-_ :.T+Z\tgzé"
    "\u0130\u0131\u017f\u212a"  # İ ı ſ K: fold differently under re.IGNORECASE
    "errorWARNfailtimed outassertrefund_total-step "
)


def test_fast_matching_lines_finds_the_same_lines():
    words = ["refund", "refund_total", "step", "pay-ment", "Fail", "_x9", "ſtep", ""]
    for seed in range(40):
        r = random.Random(seed)
        terms = frozenset(r.sample(words, r.randint(0, 3)))
        for alphabet in (_ALPHABET, _ALPHABET.encode("ascii", "ignore").decode()):
            text = "\n".join(_fuzz_lines(seed, 200, alphabet))
            assert compressors.matching_lines(text, terms) == _reference_matching_lines(text, terms)
    for sc in bench.SCENARIOS:
        text = sc.make(random.Random(42))
        terms = compressors.query_terms(sc.question)
        assert compressors.matching_lines(text, terms) == _reference_matching_lines(text, terms)


def test_templates_match_the_original_normalisers():
    samples = ["0x1f", "a0xff", "_0x12", "deadbeefcafe1", "xdeadbeefcafe", "0X1F 0xG"]
    samples += ["12345678-1234-1234-1234-123456789abc", "g12345678-1234-1234-1234-123456789abc"]
    samples += ["2026-03-02T11:01:52Z", "12026-03-02 11:01:52.5+01:00 x"]
    for seed in range(20):
        lines = _fuzz_lines(seed, 500, _ALPHABET) + samples
        expected = [_reference_template(ln) for ln in lines]
        assert [compressors.template(ln) for ln in lines] == expected
        assert compressors.templates(lines) == expected
    assert compressors.templates([]) == []


def test_parallel_counting_gives_the_same_numbers(monkeypatch):
    if tokens._encoder() is None:
        pytest.skip("tiktoken not installed")
    msgs = bench._session_messages(12)[-1]
    tokens.clear_cache()
    serial = tokens.count_messages(msgs)
    tokens.clear_cache()
    monkeypatch.setattr(tokens, "_PARALLEL_CHARS", 0)  # always use the threads
    assert tokens.count_messages(msgs) == serial
    assert tokens.count_messages(msgs) == serial  # and from the cache


def test_token_cache_stays_bounded(monkeypatch):
    monkeypatch.setattr(tokens, "_LONG_MAX", 10)
    tokens.clear_cache()
    texts = [f"{i} " + "x" * 100 for i in range(50)]
    for t in texts:
        tokens.count_text(t)
    assert len(tokens._long_new) + len(tokens._long_old) <= 22
    assert tokens.count_messages(texts) == tokens.count_messages(texts)


def test_copy_matches_deepcopy():
    import copy

    shared = {"type": "text", "text": "same object twice"}
    msgs = [
        {"role": "user", "content": [shared, shared, (1, [2]), 3.5, None, True]},
        {"role": "tool", "content": "x", 7: "non-string key"},
    ]
    out = pipeline._copy(msgs, {})
    assert out == copy.deepcopy(msgs)
    assert out[0]["content"][0] is out[0]["content"][1]  # shared once, as deepcopy does
    assert (
        out[0]["content"][0] is not shared
        and out[0]["content"][2][1] is not msgs[0]["content"][2][1]
    )


# ---------------------------------------------------------------- latency
#
# What the proxy adds before forwarding: parse the body, compress, write the
# store, serialise. The representative case is a 30-turn coding session
# replayed turn by turn (each request carries the whole history, as agents
# send it). On an M1 Pro p90 is about 5 ms with tiktoken, so the 50 ms target
# leaves roughly 10x headroom for slow CI runners. Noise only adds time, so the
# best of three runs is checked: a real regression fails all three.

P90_TARGET_MS = 50


def _replay_p90(turns: int, store: Store) -> tuple[float, list[float]]:
    cfg = config.Config()
    settings = Settings.from_config(cfg)
    bodies = [
        json.dumps({"model": "m", "messages": m}).encode() for m in bench._session_messages(turns)
    ]
    _clear_caches()
    times = []
    for body in bodies:
        started = time.perf_counter()
        proxy.process_request(body, settings, store, cfg, agent="t", upstream="openai")
        times.append((time.perf_counter() - started) * 1000)
    ordered = sorted(times)
    return ordered[int(0.9 * (len(ordered) - 1))], times


def test_added_latency_p90_under_target(tmp_path):
    tokens.count_text("load the tokenizer " * 10)  # the proxy does this at start-up
    store = Store(tmp_path / "s.db")
    runs = []
    for _ in range(3):
        p90, times = _replay_p90(30, store)
        runs.append(p90)
        if p90 < P90_TARGET_MS:
            break
    assert min(runs) < P90_TARGET_MS, f"p90 {runs} ms over 3 runs; last run per turn: {times}"


def test_first_request_after_a_restart_stays_reasonable(tmp_path):
    # Empty in-process caches (proxy just restarted) on a 30-turn conversation:
    # about 45 ms on an M1 Pro. A loose bound that catches redone or
    # accidentally quadratic work, not the target itself.
    tokens.count_text("load the tokenizer " * 10)
    cfg = config.Config()
    body = json.dumps({"model": "m", "messages": bench._session_messages(30)[-1]}).encode()
    store = Store(tmp_path / "s.db")
    best = float("inf")
    for _ in range(3):
        _clear_caches()
        started = time.perf_counter()
        proxy.process_request(body, Settings(), store, cfg, agent="t", upstream="openai")
        best = min(best, (time.perf_counter() - started) * 1000)
    assert best < 500, f"{best:.0f} ms"
