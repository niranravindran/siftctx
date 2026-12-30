"""Token counting. Uses tiktoken when installed, otherwise a chars/4 estimate."""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

log = logging.getLogger("siftctx.tokens")

# tiktoken downloads its vocabulary (1.7 MB) on first use, with no timeout, so a
# connection that is accepted but never answered (a firewall waiting for you to
# allow it, a captive portal) would hold up every request. Wait this long at most.
LOAD_WAIT = 5.0
_load_lock = threading.Lock()
_loaded: list = []  # [encoder or None] once decided


def _encoder():
    """The tiktoken encoder, or None to estimate. Decided once per process: counts
    that changed method midway would change what gets compressed."""
    if not _loaded:
        with _load_lock:
            if not _loaded:
                _loaded.append(_load_encoder())
    return _loaded[0]


def _load_encoder():
    result: list = []

    def load() -> None:
        # Not installed, or no network to download with: estimate instead.
        with contextlib.suppress(Exception):
            _keep_vocabulary()
            import tiktoken

            result.append(tiktoken.get_encoding("cl100k_base"))

    # If the wait runs out the thread is left behind: a download that does finish
    # is saved, so the next start counts exactly.
    thread = threading.Thread(target=load, name="siftctx-load-tokenizer", daemon=True)
    thread.start()
    thread.join(LOAD_WAIT)
    if not result and thread.is_alive():
        log.warning("downloading the tokenizer is taking too long; estimating token counts")
    return result[0] if result else None


def _keep_vocabulary() -> None:
    """Keep the download in the data folder. tiktoken's default is the temp folder,
    which macOS empties, so an update or restart meant downloading it again."""
    if os.environ.get("TIKTOKEN_CACHE_DIR") or os.environ.get("DATA_GYM_CACHE_DIR"):
        return
    from siftctx.store import home_dir

    folder = home_dir() / "tokenizer"
    folder.mkdir(exist_ok=True)
    os.environ["TIKTOKEN_CACHE_DIR"] = str(folder)


def exact() -> bool:
    """True when counts come from tiktoken, False when they are chars/4 estimates."""
    return _encoder() is not None


_SHORT = 64  # strings up to this length: role names, ids, short replies
_LONG_MAX = 8192  # long strings remembered per generation (at most twice this in all)
# Counts of long strings, in two generations: a hit in the old one moves to the
# new one, and when the new one is full the old one is dropped. Close to an LRU,
# but plain dict lookups, and we can tell what is missing before counting it.
_long_new: dict[str, int] = {}
_long_old: dict[str, int] = {}
# Writers take the lock; readers (`_cached_long`) don't. That relies on the GIL:
# dict.get and dict.update with str keys run no Python code, so each is atomic,
# and full generations are swapped for new dicts rather than cleared in place.
# A reader may miss a count just being added (and count again), never get a
# wrong one. A free-threaded (no-GIL) build would need the lock on reads too.
_long_lock = threading.Lock()
# Counting a long conversation from scratch (first request after a restart) is
# spread over threads above this many characters; tiktoken releases the GIL.
_PARALLEL_CHARS = 100_000
_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def count_text(text: str) -> int:
    if not text:
        return 0
    if len(text) > _SHORT:
        n = _cached_long(text)
        if n is None:
            n = _count(text)
            _remember({text: n})
        return n
    return _count_short(text)


@functools.lru_cache(maxsize=8192)
def _count_short(text: str) -> int:
    return _count(text)


def _cached_long(text: str) -> int | None:
    n = _long_new.get(text)
    if n is None:
        n = _long_old.get(text)
        if n is not None:
            _remember({text: n})
    return n


def _remember(counts: dict[str, int]) -> None:
    global _long_new, _long_old
    with _long_lock:
        _long_new.update(counts)
        if len(_long_new) > _LONG_MAX:
            _long_old, _long_new = _long_new, {}


def clear_cache() -> None:
    global _long_new, _long_old
    with _long_lock:
        _long_new, _long_old = {}, {}
    _count_short.cache_clear()
    _image_cost.cache_clear()


def _count(text: str) -> int:
    enc = _encoder()
    if enc is not None:
        return len(enc.encode(text, disallowed_special=()))
    return max(1, (len(text) + 3) // 4)


def _count_many(texts: list[str]) -> list[int]:
    return [_count(t) for t in texts]


def _count_all(pending: list[str]) -> dict[str, int]:
    """Count strings not seen before. Same numbers as one at a time, only sooner."""
    unique = list(dict.fromkeys(pending))
    total = sum(len(t) for t in unique)
    workers = min(8, os.cpu_count() or 1)
    if total < _PARALLEL_CHARS or len(unique) < 2 or workers < 2 or _encoder() is None:
        return dict(zip(unique, _count_many(unique), strict=True))
    global _pool
    with _pool_lock:  # two cold requests at once must not each start a pool
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="siftctx-count")
    # Largest first into the least loaded bucket, so the threads finish together.
    buckets: list[list[str]] = [[] for _ in range(workers)]
    loads = [0] * workers
    for t in sorted(unique, key=len, reverse=True):
        i = loads.index(min(loads))
        buckets[i].append(t)
        loads[i] += len(t)
    counts: dict[str, int] = {}
    for bucket, numbers in zip(buckets, _pool.map(_count_many, buckets), strict=True):
        counts.update(zip(bucket, numbers, strict=True))
    return counts


def count_messages(messages: Any) -> int:
    """Approximate tokens for a whole message list (content plus structure).

    Images are counted by pixel size, the way providers bill them, rather than
    by the length of their base64 text.
    """
    # Sum per-string counts (cached, since agents resend the same history every
    # turn) plus a small allowance for JSON structure, instead of re-encoding the
    # whole request each time. Long strings not seen before are counted together
    # at the end.
    acc = [0, 0]  # [string tokens, structure chars]
    pending: list[str] = []
    _walk_count(messages, acc, pending)
    if pending:
        counts = _count_all(pending)
        _remember(counts)
        acc[0] += sum(counts[t] for t in pending)
    return acc[0] + acc[1] // 4


def _walk_count(value: Any, acc: list[int], pending: list[str]) -> None:
    if isinstance(value, str):
        if len(value) > _SHORT:
            n = _cached_long(value)
            if n is None:
                pending.append(value)
            else:
                acc[0] += n
        elif value:
            acc[0] += _count_short(value)
        acc[1] += 2
    elif isinstance(value, dict):
        acc[1] += 2
        for k, v in value.items():
            acc[1] += len(k) + 4
            if (
                k == "data"
                and isinstance(v, str)
                and len(v) > 1000
                and ("media_type" in value or "mimeType" in value)
            ):
                acc[0] += _image_cost(v)
            elif isinstance(v, str) and v.startswith("data:image/") and ";base64," in v:
                acc[0] += _image_cost(v.split(";base64,", 1)[1])
            else:
                _walk_count(v, acc, pending)
    elif isinstance(value, list):
        acc[1] += 2
        for v in value:
            _walk_count(v, acc, pending)
    elif value is not None:
        acc[1] += len(str(value))


@functools.lru_cache(maxsize=256)
def _image_cost(b64: str) -> int:
    try:
        import base64
        import io

        from PIL import Image

        w, h = Image.open(io.BytesIO(base64.b64decode(b64[:2_000_000], validate=False))).size
        return max(1, (w * h) // 750)
    except Exception:
        return 1600  # a typical full-size image when dimensions can't be read
