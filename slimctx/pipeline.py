"""Walk a request's conversation and compress tool output.

Three wire formats are understood:
  * Anthropic Messages  (`messages`, `tool_result` blocks)       - Claude Code
  * OpenAI Chat         (`messages`, `role: "tool"` messages)     - Copilot, SDKs
  * OpenAI Responses    (`input`, `function_call_output` items)   - Codex

What gets compressed: tool results above a size threshold.

What is never touched: system prompts, user and assistant text, tool calls,
images, and results from protected tools (by default, Claude Code's file
read/edit tools, whose exact text the model needs to make edits).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from slimctx.compressors import Limits, compress_text, query_terms
from slimctx.store import Store, default_store, ref_for
from slimctx.tokens import count_messages, count_text

DEFAULT_PROTECTED_TOOLS = frozenset(
    {
        # Claude Code: the model needs exact file text to make edits.
        "Read",
        "Edit",
        "MultiEdit",
        "Write",
        "NotebookEdit",
        "NotebookRead",
        # Codex and Copilot equivalents.
        "apply_patch",
        "view",
        "read_file",
        "edit",
        "create",
        "str_replace_editor",
    }
)
RETRIEVE_TOOL = "slimctx_retrieve"


@dataclass
class Settings:
    min_tokens: int = 400  # leave tool results smaller than this alone
    code_min_tokens: int = 4000  # source code is only cut when very large
    min_saving: float = 0.2  # keep the original unless we save at least 20%
    reversible: bool = True  # store originals and add a retrieval reference
    protected_tools: frozenset[str] = DEFAULT_PROTECTED_TOOLS
    limits: Limits = field(default_factory=Limits)


@dataclass
class CompressedItem:
    ref: str | None
    tool: str | None
    kind: str
    tokens_before: int
    tokens_after: int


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
    def compression_ratio(self) -> float:
        return self.tokens_after / self.tokens_before if self.tokens_before else 1.0


def compress(
    messages: list[dict[str, Any]],
    settings: Settings | None = None,
    store: Store | None = None,
) -> CompressResult:
    """Return a compressed copy of `messages`. The input is not modified."""
    settings = settings or Settings()
    if settings.reversible and store is None:
        store = default_store()
    out = copy.deepcopy(messages)
    walker = _Walker(settings, store if settings.reversible else None)
    walker.walk(out)
    return _result(messages, out, walker)


def compress_input(
    items: list[dict[str, Any]],
    settings: Settings | None = None,
    store: Store | None = None,
) -> CompressResult:
    """Like `compress`, for an OpenAI Responses API `input` list (used by Codex)."""
    settings = settings or Settings()
    if settings.reversible and store is None:
        store = default_store()
    out = copy.deepcopy(items)
    walker = _Walker(settings, store if settings.reversible else None)
    walker.walk_responses(out)
    return _result(items, out, walker)


def _result(messages, out, walker) -> CompressResult:
    before = count_messages(messages)
    after = count_messages(out) if walker.items else before
    return CompressResult(out, before, after, walker.items)


class _Walker:
    def __init__(self, settings: Settings, store: Store | None):
        self.s = settings
        self.store = store
        self.items: list[CompressedItem] = []
        self.tool_names: dict[str, str] = {}
        # The last thing the user actually typed before a tool result. It only
        # depends on earlier history, so older results compress the same way on
        # every turn and the provider's prompt cache keeps hitting.
        self.last_user_text = ""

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
                msg["content"] = self._compress_content(content, name)
                continue

            if role == "user":
                if isinstance(content, str):
                    self._note_user_text([content])
                    continue
                if isinstance(content, list):
                    texts = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "text":
                            texts.append(block.get("text", ""))
                        elif block.get("type") == "tool_result":
                            name = self.tool_names.get(block.get("tool_use_id", ""))
                            block["content"] = self._compress_content(block.get("content"), name)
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
                    self._note_user_text(
                        [
                            p.get("text", "")
                            for p in content
                            if isinstance(p, dict) and p.get("type") in ("input_text", "text")
                        ]
                    )
            elif kind.endswith("_call") and item.get("call_id"):
                name = item.get("name") or kind.removesuffix("_call")
                self.tool_names[item["call_id"]] = name
            elif kind.endswith("_call_output") and "output" in item:
                name = self.tool_names.get(item.get("call_id", ""))
                item["output"] = self._compress_content(item["output"], name)

    def _note_user_text(self, texts: list[str]) -> None:
        # Skip text the client injects (<system-reminder>, <environment_context>...):
        # only what the person typed should steer which lines are kept.
        typed = [t for t in texts if t and not t.lstrip().startswith("<")]
        if typed:
            self.last_user_text = "\n".join(typed)

    def _protected(self, tool: str | None) -> bool:
        if not tool:
            return False
        return tool in self.s.protected_tools or RETRIEVE_TOOL in tool

    def _compress_content(self, content: Any, tool: str | None) -> Any:
        if self._protected(tool):
            return content
        if isinstance(content, str):
            return self._compress_str(content, tool)
        if isinstance(content, list):
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") in ("text", "input_text")
                    and isinstance(part.get("text"), str)
                ):
                    part["text"] = self._compress_str(part["text"], tool)
        return content

    def _compress_str(self, text: str, tool: str | None) -> str:
        if text.startswith("[slimctx"):
            return text  # already compressed by an earlier pass
        before = count_text(text)
        if before < self.s.min_tokens:
            return text
        terms = query_terms(self.last_user_text)
        compressed, kind = compress_text(text, terms, self.s.limits)
        if kind == "code" and before < self.s.code_min_tokens:
            return text
        ref = ref_for(text) if self.store else None
        if ref:
            header = (
                f"[slimctx ref={ref} | {kind} output compressed, {before} tokens originally. "
                f'Omitted parts can be fetched with the slimctx_retrieve tool: ref="{ref}", '
                f"optionally with a query to search them.]\n"
            )
        else:
            header = f"[slimctx | {kind} output compressed, {before} tokens originally]\n"
        result = header + compressed
        after = count_text(result)
        if after > before * (1 - self.s.min_saving):
            return text
        if self.store:
            self.store.put(text)
        self.items.append(CompressedItem(ref, tool, kind, before, after))
        return result
