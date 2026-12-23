"""Time Siftctx adds per request, and proof that speed-ups don't change output.

The golden digests pin the exact compressed bytes (and token counts) for the
`siftctx bench` samples and the simulated session. A performance change must
leave them as they are; if a change is meant to alter output, update them in
the same commit and say why.
"""

import base64
import hashlib
import io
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
GOLDEN_ESTIMATE = "82dd36b46626865b7ffa20dc29719b55f94a8a8c43b5a900d49240d14fb4033b"
GOLDEN_TIKTOKEN = "f6b3c6fd4d8946d5bf1d9e7036d64eef6a2a250e1e2b1b5e66df701a7ef17ad5"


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
    blob = json.dumps(_portable(out), sort_keys=True, ensure_ascii=True).encode()
    return hashlib.sha256(blob).hexdigest()


def _portable(value):
    """Swap each base64 image for its pixel size. Pillow's PNG/JPEG bytes differ
    between platforms (bundled zlib/libjpeg builds), both for the test's input
    image and for resized output, while text and structure must not."""
    if isinstance(value, list):
        return [_portable(v) for v in value]
    if not isinstance(value, dict):
        return value
    src = value.get("source")
    if value.get("type") == "image" and isinstance(src, dict) and src.get("type") == "base64":
        from PIL import Image

        with Image.open(io.BytesIO(base64.b64decode(src["data"]))) as img:
            size = list(img.size)
        return {**value, "source": {**src, "data": size}}
    return {k: _portable(v) for k, v in value.items()}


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


# Pieces that sit on the edges of the error alternatives: exception class names
# (\B before error/exception), keywords glued to other word characters, failure
# marks alone and attached, and non-ASCII letters that fold under IGNORECASE.
_FRAGMENTS = [
    "ValueError",
    "valueerror",
    "NullPointerException",
    "AssertionError:",
    "Error",
    "ERRORS",
    "_error",
    "error_",
    "error1",
    "1error",
    "xerrorsx",
    "Exception",
    "exceptions",
    "e",
    "rror",
    "xception",
    "30×",
    "×",
    "✖",
    "✖✖",
    "✕",
    "✗",
    "✘",
    "x✘",
    "no solution found",
    "no  solution found",
    "No Solution Found",
    "CrashLoopBackOff",
    "crashloopbackoff1",
    "ImagePullBackOff",
    "ErrImagePull",
    "OOMKilled",
    "must be replaced",
    "forces replacement",
    "timed out",
    "timed\tout",
    "assert",
    "assertion",
    "TimedOut",
    "warn",
    "Warnings",
    "refund_total",
    "step",
    "é",
    "ß",
    "\u0130",
    "\u0131",
    "\u017f",
    "\u212a",
    "\u00e9rror",
]
_SEPARATORS = ["", "", " ", " ", ".", "_", ":", "\t", "-", "(", "/"]


def _fragment_lines(seed, n, ascii_only):
    r = random.Random(seed)
    pool = [f for f in _FRAGMENTS if f.isascii() or not ascii_only]
    lines = []
    for _ in range(n):
        parts = [r.choice(pool) + r.choice(_SEPARATORS) for _ in range(r.randint(0, 6))]
        lines.append("".join(parts))
    return lines


def test_fast_matching_lines_agrees_on_every_error_alternative():
    words = ["refund", "refund_total", "step", "Fail", "rror", "ſtep", "ception"]
    for seed in range(200):
        r = random.Random(seed)
        terms = frozenset(r.sample(words, r.randint(0, 2)))
        for ascii_only in (True, False):
            text = "\n".join(_fragment_lines(seed, 100, ascii_only))
            assert compressors.matching_lines(text, terms) == _reference_matching_lines(text, terms)


def test_fast_important_check_agrees_with_the_regex():
    texts = []
    for seed in range(200):
        for ascii_only in (True, False):
            lines = _fragment_lines(seed, 8, ascii_only)
            texts += lines + ["\n".join(lines), json.dumps(lines, ensure_ascii=False)]
    assert any(t.isascii() for t in texts) and not all(t.isascii() for t in texts)
    for text in texts:
        assert compressors._is_important(text) == (compressors.IMPORTANT.search(text) is not None)


def test_fast_matching_lines_on_known_lines():
    lines = [
        "E       ValueError: too many values to unpack",  # 0 kept
        "java.lang.NullPointerException at Foo.bar",  # 1 kept
        "ran 30× faster",  # 2 not an error mark
        "  ✖ adds numbers",  # 3 kept (non-ASCII: reference path)
        "  × No solution found when resolving dependencies",  # 4 kept
        "pod-7 0/1 CrashLoopBackOff 12",  # 5 kept
        "errorless_thing",  # 6 not a word end
        "all good",  # 7
        "no solution found",  # 8 kept
    ]
    expected = [0, 1, 3, 4, 5, 8]
    text = "\n".join(lines)
    assert compressors.matching_lines(text, frozenset()) == expected
    assert _reference_matching_lines(text, frozenset()) == expected
    ascii_text = "\n".join(ln for i, ln in enumerate(lines) if i not in (2, 3, 4))
    compressors._ascii_matcher.cache_clear()
    assert ascii_text.isascii()
    assert compressors.matching_lines(ascii_text, frozenset()) == [0, 1, 2, 5]
    assert compressors._ascii_matcher.cache_info().misses == 1  # the fast path ran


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


def test_concurrent_cold_counts_create_one_thread_pool(monkeypatch):
    """Two requests counting at once after a restart must not each start a pool."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    made = []

    class SlowPool(ThreadPoolExecutor):
        def __init__(self, *a, **kw):
            made.append(self)
            time.sleep(0.05)  # widen the window between "no pool yet" and creating it
            super().__init__(*a, **kw)

    class Enc:
        def encode(self, text, disallowed_special=()):
            return text.split()

    monkeypatch.setattr(tokens, "_encoder", lambda: Enc())
    monkeypatch.setattr(tokens, "ThreadPoolExecutor", SlowPool)
    monkeypatch.setattr(tokens, "_pool", None)
    monkeypatch.setattr(tokens.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(tokens, "_PARALLEL_CHARS", 0)
    start = threading.Barrier(4)

    def count(n):
        start.wait()
        tokens._count_all([f"{n} {i} " + "x " * 50 for i in range(8)])

    threads = [threading.Thread(target=count, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        assert len(made) == 1
    finally:
        for pool in made:
            pool.shutdown()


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
