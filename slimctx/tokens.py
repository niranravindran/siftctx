"""Token counting. Uses tiktoken when installed, otherwise a chars/4 estimate."""

from __future__ import annotations

import functools
from typing import Any


@functools.lru_cache(maxsize=1)
def _encoder():
    try:
        import tiktoken

        return tiktoken.get_encoding("cl100k_base")
    except Exception:  # not installed, or encoding download unavailable offline
        return None


def count_text(text: str) -> int:
    if not text:
        return 0
    if len(text) > 64:
        return _count_cached(text)
    return _count(text)


@functools.lru_cache(maxsize=8192)
def _count_cached(text: str) -> int:
    return _count(text)


def _count(text: str) -> int:
    enc = _encoder()
    if enc is not None:
        return len(enc.encode(text, disallowed_special=()))
    return max(1, (len(text) + 3) // 4)


def count_messages(messages: Any) -> int:
    """Approximate tokens for a whole message list (content plus structure).

    Images are counted by pixel size, the way providers bill them, rather than
    by the length of their base64 text.
    """
    # Sum per-string counts (cached, since agents resend the same history every
    # turn) plus a small allowance for JSON structure, instead of re-encoding the
    # whole request each time.
    acc = [0, 0]  # [string tokens, structure chars]
    _walk_count(messages, acc)
    return acc[0] + acc[1] // 4


def _walk_count(value: Any, acc: list[int]) -> None:
    if isinstance(value, str):
        acc[0] += count_text(value)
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
                _walk_count(v, acc)
    elif isinstance(value, list):
        acc[1] += 2
        for v in value:
            _walk_count(v, acc)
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
