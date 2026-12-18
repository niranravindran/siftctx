"""Token usage the provider reports in its reply, read as the reply streams by.

Anthropic puts input and prompt-cache counts in the first event
(`message_start`) and output tokens near the end; OpenAI Chat, the Responses
API (Codex) and Gemini put theirs at the end. So the proxy keeps the first and
last few kilobytes of each reply (it passes every byte on unchanged) and reads
the counts from them. Used for the dashboard's prompt-cache figure.
"""

from __future__ import annotations

import json
import re

KEEP = 64 * 1024


def _decoder(encoding: str):
    """An incremental decoder for a Content-Encoding, or None if we can't read it."""
    import zlib

    encoding = (encoding or "identity").lower().strip()
    if encoding == "identity":
        return lambda b: b
    if encoding in ("gzip", "x-gzip", "deflate"):
        d = zlib.decompressobj(47 if encoding != "deflate" else zlib.MAX_WBITS)
        return d.decompress
    if encoding == "zstd":
        import zstandard

        return zstandard.ZstdDecompressor().decompressobj().decompress
    if encoding == "br":
        try:
            import brotli
        except ImportError:
            return None
        return brotli.Decompressor().process
    return None


class Tap:
    """Keeps the head and tail of a streamed reply (decoded, if it was compressed)."""

    def __init__(self, keep: int = KEEP, encoding: str = "identity"):
        self.keep = keep
        self.head = bytearray()
        self.tail = bytearray()
        self.size = 0
        self.decode = _decoder(encoding)

    @property
    def ok(self) -> bool:
        return self.decode is not None

    def feed(self, chunk: bytes) -> None:
        if self.decode is None:
            return
        try:
            chunk = self.decode(chunk)
        except Exception:  # unreadable: give up on this reply, never on the stream
            self.decode = None
            return
        self.size += len(chunk)
        if len(self.head) < self.keep:
            self.head += chunk[: self.keep - len(self.head)]
        self.tail += chunk
        if len(self.tail) > 2 * self.keep:  # trim now and then, not on every event
            del self.tail[: len(self.tail) - self.keep]

    def text(self) -> str:
        if self.size <= self.keep:
            return self.head.decode("utf-8", "replace")
        return (self.head + b"\n" + self.tail[-self.keep :]).decode("utf-8", "replace")


def _last(text: str, key: str) -> int | None:
    found = re.findall(rf'"{key}"\s*:\s*(\d+)', text)
    return int(found[-1]) if found else None


def _first(text: str, key: str) -> int | None:
    m = re.search(rf'"{key}"\s*:\s*(\d+)', text)
    return int(m.group(1)) if m else None


def parse(text: str, upstream: str) -> dict:
    """{input_tokens, cache_read, cache_write, output_tokens}; None where not reported.

    input_tokens excludes cached tokens, so input + cache_read + cache_write is
    everything the model read.
    """
    if upstream == "anthropic" or '"cache_read_input_tokens"' in text:
        return {
            "input_tokens": _first(text, "input_tokens"),
            "cache_read": _first(text, "cache_read_input_tokens") or 0,
            "cache_write": _first(text, "cache_creation_input_tokens") or 0,
            "output_tokens": _last(text, "output_tokens"),
        }
    if '"usageMetadata"' in text:  # Gemini
        prompt = _last(text, "promptTokenCount")
        cached = _last(text, "cachedContentTokenCount") or 0
        return {
            "input_tokens": None if prompt is None else max(prompt - cached, 0),
            "cache_read": cached,
            "cache_write": 0,
            "output_tokens": _last(text, "candidatesTokenCount"),
        }
    # OpenAI Chat (prompt_tokens) and Responses (input_tokens): cached tokens are
    # part of the prompt count there.
    found = _usage_object(text)
    if found is not None:
        prompt = _int(found, "prompt_tokens", "input_tokens")
        details = found.get("prompt_tokens_details") or found.get("input_tokens_details")
        cached = _int(details, "cached_tokens") if isinstance(details, dict) else None
        output = _int(found, "completion_tokens", "output_tokens")
    else:
        prompt = _last(text, "prompt_tokens")
        if prompt is None:
            prompt = _last(text, "input_tokens")
        cached = _last(text, "cached_tokens")
        output = _last(text, "completion_tokens")
        if output is None:
            output = _last(text, "output_tokens")
    cached = cached or 0
    return {
        "input_tokens": None if prompt is None else max(prompt - cached, 0),
        "cache_read": cached,
        "cache_write": 0,
        "output_tokens": output,
    }


def _usage_object(text: str) -> dict | None:
    """The last complete `"usage": {...}` object in the reply.

    Read as JSON rather than by key: the ChatGPT Codex backend nests per-item and
    per-tool counts (`attribution`, `tool_usage`) that reuse the same key names.
    """
    for m in reversed(list(re.finditer(r'"usage"\s*:\s*(?=\{)', text))):
        try:
            value, _ = json.JSONDecoder().raw_decode(text, m.end())
        except ValueError:
            continue  # cut off by the head/tail window
        if isinstance(value, dict) and _int(value, "prompt_tokens", "input_tokens") is not None:
            return value
    return None


def _int(obj: dict, *keys: str) -> int | None:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None
