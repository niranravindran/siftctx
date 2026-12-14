"""Token counting. Uses tiktoken when installed, otherwise a chars/4 estimate."""

from __future__ import annotations

import functools
import json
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
    enc = _encoder()
    if enc is not None:
        return len(enc.encode(text, disallowed_special=()))
    return max(1, (len(text) + 3) // 4)


def count_messages(messages: Any) -> int:
    """Approximate tokens for a whole message list (content plus structure)."""
    return count_text(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))
