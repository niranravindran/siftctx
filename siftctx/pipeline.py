"""Walk a request's conversation and compress tool output and images.

Wire formats understood:
  * Anthropic Messages  (`messages`, `tool_result` blocks)          - Claude Code, OpenCode
  * OpenAI Chat         (`messages`, `role: "tool"` messages)        - Copilot, SDKs
  * OpenAI Responses    (`input`, `function_call_output` items)      - Codex
  * Gemini              (`contents`, `functionResponse` parts)       - Gemini CLI

What gets compressed: tool results above a size threshold, and oversized images.

What is never touched: system prompts, user and assistant text, tool calls, and
results from protected tools (by default the file read/edit tools of each agent,
whose exact text the model needs to make edits).

Aggressive mode (opt-in) lowers the size thresholds, and compresses tool results
older than the latest `keep_fresh` more tightly, including old file reads (never
edits or writes). Every original is still stored and retrievable.
"""

from __future__ import annotations

import copy
import dataclasses
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any

from siftctx import images
from siftctx.compressors import Limits, compress_text, query_terms
from siftctx.store import Store, default_store, ref_for
from siftctx.tokens import count_messages, count_text

DEFAULT_PROTECTED_TOOLS = frozenset(
    {
        # Claude Code: the model needs exact file text to make edits.
        "Read",
        "Edit",
        "MultiEdit",
        "Write",
        "NotebookEdit",
        "NotebookRead",
        # Codex, Copilot, OpenCode and Gemini CLI equivalents.
        "apply_patch",
        "view",
        "read",
        "read_file",
        "read_many_files",
        "edit",
        "write",
        "write_file",
        "create",
        "replace",
        "str_replace_editor",
    }
)
# File-read tools whose old results aggressive mode may compress: the model can
# re-read the file, or fetch the original with siftctx_retrieve.
READ_TOOLS = frozenset({"Read", "NotebookRead", "view", "read", "read_file", "read_many_files"})
# Tighter limits for stale tool results in aggressive mode.
STALE_LIMITS = Limits(
    head_lines=6,
    tail_lines=6,
    context_lines=1,
    max_important=20,
    json_keep_head=3,
    json_keep_tail=1,
    json_max_matches=5,
    json_list_threshold=6,
    max_string_chars=500,
)
RETRIEVE_TOOL = "siftctx_retrieve"
MEMORY_TOOLS = ("siftctx_memory", "siftctx_search", "siftctx_sessions")


@dataclass
class Settings:
    min_tokens: int = 400  # leave tool results smaller than this alone
    code_min_tokens: int = 2500  # source code is folded only above this size
    min_saving: float = 0.2  # keep the original unless we save at least 20%
    reversible: bool = True  # store originals and add a retrieval reference
    protected_tools: frozenset[str] = DEFAULT_PROTECTED_TOOLS
    protect_recent: int = 0  # leave the N most recent tool results untouched
    budget_tokens: int = 0  # >0: compress harder when the request is larger than this
    prose_model: str = ""  # "" (extractive) or "llmlingua"
    images: bool = True
    image_max_edge: int = 1568
    aggressive: bool = False  # lower thresholds and compress stale results harder
    keep_fresh: int = 8  # aggressive mode: the latest N tool results are not "stale"
    limits: Limits = field(default_factory=Limits)

    @classmethod
    def from_config(cls, cfg=None) -> Settings:
        from siftctx import config

        cfg = cfg or config.current()
        c = cfg.compression
        base = cls()
        return cls(
            min_tokens=int(c.get("min_tokens", base.min_tokens)),
            code_min_tokens=int(c.get("code_min_tokens", base.code_min_tokens)),
            min_saving=float(c.get("min_saving", base.min_saving)),
            protected_tools=base.protected_tools | frozenset(c.get("protected_tools", [])),
            protect_recent=int(c.get("protect_recent", 0)),
            budget_tokens=int(c.get("budget_tokens", 0)),
            prose_model=str(c.get("prose_model", "")),
            images=bool(c.get("images", True)),
            image_max_edge=int(c.get("image_max_edge", base.image_max_edge)),
            aggressive=bool(c.get("aggressive", False)),
            keep_fresh=int(c.get("keep_fresh", base.keep_fresh)),
        )

    def cache_key(self) -> tuple:
        return (
            self.min_tokens,
            self.code_min_tokens,
            self.min_saving,
            self.reversible,
            self.prose_model,
            self.limits,
        )

    def harder(self) -> Settings:
        """Lower thresholds: used in aggressive mode and once a request is over budget."""
        return replace(
            self,
            min_tokens=max(100, self.min_tokens // 3),
            code_min_tokens=max(400, self.code_min_tokens // 3),
            min_saving=min(self.min_saving, 0.1),
        )

    def stale(self) -> Settings:
        """Settings for tool results older than the latest `keep_fresh` (aggressive mode)."""
        h = self.harder()
        return replace(h, min_tokens=min(h.min_tokens, 150), limits=STALE_LIMITS)


@dataclass
class CompressedItem:
    ref: str | None
    tool: str | None
    kind: str
    tokens_before: int
    tokens_after: int
    repeat: bool = False  # compressed identically on an earlier turn


@dataclass
class CompressResult:
    messages: list[dict[str, Any]]
    tokens_before: int
    tokens_after: int
    items: list[CompressedItem]

    @property
    def tokens_saved(self) -> int:
        return self.tokens_before - self.tokens_after

    @property
    def repeat_saved(self) -> int:
        """Tokens saved on output already compressed on an earlier turn (likely cached)."""
        return sum(i.tokens_before - i.tokens_after for i in self.items if i.repeat)

    @property
    def fresh_saved(self) -> int:
        return max(self.tokens_saved - self.repeat_saved, 0)

    @property
    def compression_ratio(self) -> float:
        return self.tokens_after / self.tokens_before if self.tokens_before else 1.0


def compress(
    messages: list[dict[str, Any]],
    settings: Settings | None = None,
    store: Store | None = None,
) -> CompressResult:
    """Return a compressed copy of `messages` (Anthropic or OpenAI Chat). Input is unchanged."""
    return _run(messages, "walk", settings, store)


def compress_input(
    items: list[dict[str, Any]],
    settings: Settings | None = None,
    store: Store | None = None,
) -> CompressResult:
    """Like `compress`, for an OpenAI Responses API `input` list (used by Codex)."""
    return _run(items, "walk_responses", settings, store)


def compress_contents(
    contents: list[dict[str, Any]],
    settings: Settings | None = None,
    store: Store | None = None,
) -> CompressResult:
    """Like `compress`, for a Gemini `contents` list (used by Gemini CLI)."""
    return _run(contents, "walk_gemini", settings, store)


def _run(messages, method: str, settings: Settings | None, store: Store | None) -> CompressResult:
    settings = settings or Settings()
    if settings.reversible and store is None:
        store = default_store()
    before = count_messages(messages)
    if settings.aggressive or (settings.budget_tokens and before > settings.budget_tokens):
        settings = settings.harder()
    out = _copy(messages, {})

    # First pass counts tool results so the most recent N can be protected.
    # Counting changes nothing (each slot is reassigned its own value), so no copy.
    counter = _Walker(settings, None, counting=True)
    getattr(counter, method)(messages)
    walker = _Walker(settings, store if settings.reversible else None)
    walker.skip_from = counter.seen - settings.protect_recent if settings.protect_recent else None
    if settings.aggressive:
        walker.stale_before = counter.seen - settings.keep_fresh
    getattr(walker, method)(out)

    after = count_messages(out) if walker.items else before
    return CompressResult(out, before, after, walker.items)


_ATOMIC = (str, int, float, bool, type(None))


def _copy(value, memo: dict):
    """`copy.deepcopy` for parsed JSON, a few times faster on long conversations.

    Plain dicts and lists are copied here (an object that appears twice is
    still copied once, as deepcopy does); anything else goes to deepcopy.
    """
    cls = type(value)
    if cls in _ATOMIC:
        return value
    if cls is dict or cls is list:
        done = memo.get(id(value))
        if done is not None:
            return done
        if cls is list:
            new_list: list = []
            memo[id(value)] = new_list
            new_list.extend([_copy(v, memo) for v in value])
            return new_list
        new: dict = {}
        memo[id(value)] = new
        for k, v in value.items():
            new[k if type(k) is str else copy.deepcopy(k, memo)] = _copy(v, memo)
        return new
    return copy.deepcopy(value, memo)


def _put(container, key, old, new) -> None:
    """Write back only what changed: the counting pass then never touches the
    caller's input, and a missing field isn't added as null."""
    if new is not old:
        container[key] = new


class _LRU:
    """Small bounded cache of compression results, keyed by content hash."""

    def __init__(self, max_entries: int = 4096):
        self.max = max_entries
        self.data: OrderedDict = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                return self.data[key]
        return None

    def put(self, key, value) -> None:
        with self.lock:
            self.data[key] = value
            self.data.move_to_end(key)
            while len(self.data) > self.max:
                self.data.popitem(last=False)


_CACHE = _LRU()
# Shrunk images, keyed by a hash of the image: screenshots stay in the history and
# would otherwise be decoded, resized and re-encoded on every turn.
_IMAGE_CACHE = _LRU(max_entries=32)  # a shrunk screenshot can be a few MB


class _Walker:
    def __init__(self, settings: Settings, store: Store | None, counting: bool = False):
        self.s = settings
        self.store = store
        self.counting = counting
        self.seen = 0  # tool results visited
        self.skip_from: int | None = None
        self.stale_before: int | None = None  # aggressive mode: results before this are stale
        self.items: list[CompressedItem] = []
        self.tool_names: dict[str, str] = {}
        # The last thing the user actually typed before a tool result. It only
        # depends on earlier history, so older results compress the same way on
        # every turn and the provider's prompt cache keeps hitting.
        self.last_user_text = ""

    # ------------------------------------------------------------ formats

    def walk(self, messages: list[dict[str, Any]]) -> None:
        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "assistant":
                for call in msg.get("tool_calls") or []:  # OpenAI
                    fn = call.get("function") or {}
                    if call.get("id"):
                        self.tool_names[call["id"]] = fn.get("name", "")
                if isinstance(content, list):  # Anthropic
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            self.tool_names[block.get("id", "")] = block.get("name", "")
                continue

            if role == "tool":  # OpenAI tool result
                name = self.tool_names.get(msg.get("tool_call_id", ""))
                _put(msg, "content", content, self._tool_result(content, name))
                continue

            if role == "user":
                if isinstance(content, str):
                    self._note_user_text([content])
                    continue
                if isinstance(content, list):
                    texts = []
                    for i, block in enumerate(content):
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        if btype == "text":
                            texts.append(block.get("text", ""))
                        elif btype == "tool_result":
                            name = self.tool_names.get(block.get("tool_use_id", ""))
                            old = block.get("content")
                            _put(block, "content", old, self._tool_result(old, name))
                        elif btype in ("image", "image_url"):
                            _put(content, i, block, self._image(block))
                    self._note_user_text(texts)

    def walk_responses(self, items: list[dict[str, Any]]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = item.get("type", "message" if "role" in item else "")
            if kind == "message":
                if item.get("role") != "user":
                    continue
                content = item.get("content")
                if isinstance(content, str):
                    self._note_user_text([content])
                elif isinstance(content, list):
                    texts = []
                    for i, p in enumerate(content):
                        if not isinstance(p, dict):
                            continue
                        if p.get("type") in ("input_text", "text"):
                            texts.append(p.get("text", ""))
                        elif p.get("type") == "input_image":
                            _put(content, i, p, self._image(p))
                    self._note_user_text(texts)
            elif kind.endswith("_call") and item.get("call_id"):
                name = item.get("name") or kind.removesuffix("_call")
                self.tool_names[item["call_id"]] = name
            elif kind.endswith("_call_output") and "output" in item:
                name = self.tool_names.get(item.get("call_id", ""))
                _put(item, "output", item["output"], self._tool_result(item["output"], name))

    def walk_gemini(self, contents: list[dict[str, Any]]) -> None:
        for turn in contents:
            if not isinstance(turn, dict):
                continue
            texts = []
            for part in turn.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                if "text" in part and turn.get("role") == "user":
                    texts.append(part.get("text") or "")
                fr = part.get("functionResponse")
                if isinstance(fr, dict) and "response" in fr:
                    old = fr["response"]
                    _put(fr, "response", old, self._tool_result(old, fr.get("name")))
                blob = part.get("inlineData")
                if isinstance(blob, dict):
                    _put(part, "inlineData", blob, self._image(blob))
            self._note_user_text(texts)

    # ------------------------------------------------------------ helpers

    def _note_user_text(self, texts: list[str]) -> None:
        # Skip text the client injects (<system-reminder>, <environment_context>...):
        # only what the person typed should steer which lines are kept.
        typed = [t for t in texts if t and not t.lstrip().startswith("<")]
        if typed:
            self.last_user_text = "\n".join(typed)

    def _protected(self, tool: str | None) -> bool:
        if not tool:
            return False
        short = tool.rsplit("__", 1)[-1]  # mcp__server__tool -> tool
        return (
            tool in self.s.protected_tools
            or short in self.s.protected_tools
            or RETRIEVE_TOOL in tool
            or any(m in tool for m in MEMORY_TOOLS)
        )

    def _tool_result(self, content: Any, tool: str | None) -> Any:
        index = self.seen
        self.seen += 1
        if self.counting:
            return content
        stale = self.stale_before is not None and index < self.stale_before
        if self._protected(tool) and not (stale and self._old_read(tool)):
            return content
        if self.skip_from is not None and index >= self.skip_from:
            return content
        if not stale:
            return self._content(content, tool)
        # A result only becomes stale once, so it still compresses the same way
        # on every later turn and the prompt cache keeps hitting after that.
        fresh, self.s = self.s, self.s.stale()
        try:
            return self._content(content, tool)
        finally:
            self.s = fresh

    @staticmethod
    def _old_read(tool: str | None) -> bool:
        return bool(tool) and (tool in READ_TOOLS or tool.rsplit("__", 1)[-1] in READ_TOOLS)

    def _content(self, content: Any, tool: str | None) -> Any:
        if isinstance(content, str):
            return self._compress_str(content, tool)
        if isinstance(content, list):
            for i, part in enumerate(content):
                if isinstance(part, str):
                    content[i] = self._compress_str(part, tool)
                elif isinstance(part, dict):
                    if part.get("type") in ("text", "input_text") and isinstance(
                        part.get("text"), str
                    ):
                        part["text"] = self._compress_str(part["text"], tool)
                    elif part.get("type") in ("image", "image_url", "input_image"):
                        content[i] = self._image(part)
        elif isinstance(content, dict):  # Gemini functionResponse.response, JSON outputs
            for key, value in content.items():
                content[key] = self._content(value, tool)
        return content

    def _compress_str(self, text: str, tool: str | None) -> str:
        if text.startswith("[siftctx"):
            return text  # already compressed by an earlier pass
        if len(text) < self.s.min_tokens * 2:  # cheap pre-check: far too small to bother
            return text
        terms = query_terms(self.last_user_text)
        # Agents resend the whole conversation every turn. Compression is
        # deterministic, so reuse earlier results instead of redoing them.
        key = (
            ref_for(text),
            terms,
            self.s.cache_key(),
            str(self.store.path) if self.store else None,
        )
        cached = _CACHE.get(key)
        if cached is not None:
            result, item = cached
            if item:
                self.items.append(dataclasses.replace(item, repeat=True))
            return result if result is not None else text
        result = self._compress_uncached(text, tool, terms)
        item = self.items[-1] if result is not text else None
        _CACHE.put(key, (None if result is text else result, item))
        return result

    def _compress_uncached(self, text: str, tool: str | None, terms: frozenset[str]) -> str:
        before = count_text(text)
        if before < self.s.min_tokens:
            return text
        compressed, kind = compress_text(text, terms, self.s.limits, self.s.prose_model)
        if kind == "code" and before < self.s.code_min_tokens:
            return text
        ref = ref_for(text) if self.store else None
        if ref:
            header = (
                f"[siftctx ref={ref} | {kind} output compressed, {before} tokens originally. "
                f'Omitted parts can be fetched with the siftctx_retrieve tool: ref="{ref}", '
                f"optionally with a query to search them.]\n"
            )
        else:
            header = f"[siftctx | {kind} output compressed, {before} tokens originally]\n"
        result = header + compressed
        after = count_text(result)
        if after > before * (1 - self.s.min_saving):
            return text
        if self.store:
            self.store.put(text)
        self.items.append(CompressedItem(ref, tool, kind, before, after))
        return result

    def _image(self, block: dict[str, Any]) -> dict[str, Any]:
        """Downscale an image block in any of the supported formats."""
        if self.counting or not self.s.images:
            return block
        # Anthropic: {"type":"image","source":{"type":"base64","media_type","data"}}
        src = block.get("source")
        if isinstance(src, dict) and src.get("type") == "base64":
            res = self._shrink(src.get("data", ""), src.get("media_type", ""))
            if res:
                block["source"] = dict(src, data=res.data, media_type=res.media_type)
                self._record_image(res)
            return block
        # Gemini inlineData: {"mimeType","data"}
        if "mimeType" in block and "data" in block:
            res = self._shrink(block["data"], block["mimeType"])
            if res:
                block = dict(block, data=res.data, mimeType=res.media_type)
                self._record_image(res)
            return block
        # OpenAI Chat {"type":"image_url","image_url":{"url":"data:..."}} / Responses input_image
        url_holder = block.get("image_url")
        url = url_holder.get("url") if isinstance(url_holder, dict) else url_holder
        parsed = images.parse_data_url(url) if isinstance(url, str) else None
        if parsed:
            res = self._shrink(parsed[1], parsed[0])
            if res:
                new_url = f"data:{res.media_type};base64,{res.data}"
                if isinstance(url_holder, dict):
                    block["image_url"] = dict(url_holder, url=new_url)
                else:
                    block["image_url"] = new_url
                self._record_image(res)
        return block

    def _shrink(self, data: str, media_type: str) -> images.ImageResult | None:
        if not isinstance(data, str):
            return None
        key = (ref_for(data), media_type, self.s.image_max_edge)
        hit = _IMAGE_CACHE.get(key)
        if hit is not None:
            self._repeat_image = hit[0] is not None
            return hit[0]
        res = images.shrink(data, media_type, self.s.image_max_edge)
        _IMAGE_CACHE.put(key, (res,))
        self._repeat_image = False
        return res

    def _record_image(self, res: images.ImageResult) -> None:
        self.items.append(
            CompressedItem(
                None,
                None,
                "image",
                res.tokens_before,
                res.tokens_after,
                repeat=getattr(self, "_repeat_image", False),
            )
        )
