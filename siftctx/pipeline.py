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
import json
import logging
import re
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from siftctx import images
from siftctx import rules as line_rules
from siftctx.compressors import Limits, compress_text, kind_of, query_terms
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
    diff_lines=40,
    lint_examples=1,
)
# Argument names that hold the file a read tool reads (Claude Code, Codex,
# Copilot, OpenCode, Gemini CLI).
PATH_ARGS = ("file_path", "path", "absolute_path", "notebook_path", "filePath", "filename")
# Tool calls that change files. Any of these whose target can't be read from
# its arguments counts as touching every file.
EDIT_WORDS = ("edit", "write", "patch", "replace", "create")
# Shared tool descriptions shorter than this are left alone.
SHARED_DESCRIPTION_MIN_CHARS = 400
RETRIEVE_TOOL = "siftctx_retrieve"
CODE_MODE_TOOL = "exec"  # Codex code mode: one freeform tool whose script calls the rest
# Every name-like token in a code-mode script. Matching tokens rather than
# `tools.name(` calls also catches `tools["name"](...)`, `tools?.name(...)` and
# destructuring (`const {name: f} = tools`): any protected tool the script
# mentions protects the result, which only errs towards keeping it.
_CODE_MODE_NAME = re.compile(r"[A-Za-z_$][\w$-]*")
# `tools` used other than as `tools.x`, `tools?.x` or `tools[...]` (aliased or
# passed around): we can't tell what the script calls.
_CODE_MODE_ALIAS = re.compile(r"\btools\b(?!\s*(?:\?\.|\.|\[))")
MEMORY_TOOLS = ("siftctx_memory", "siftctx_search", "siftctx_sessions")
# Results left alone are noted for `siftctx discover` from about 200 tokens up.
NOTE_MIN_CHARS = 800
log = logging.getLogger("siftctx")


def _code_mode_names(script: str) -> list[str]:
    """Distinct name-like tokens of a code-mode script, in order of appearance."""
    return list(dict.fromkeys(_CODE_MODE_NAME.findall(script)))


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
    # A file read identical to an earlier, still-verbatim read of the same path
    # (no edit in between) becomes a short pointer to that earlier copy.
    dedupe_reads: bool = True
    dedupe_tools: bool = True  # drop exact duplicate tool definitions
    # Opt-in: a long description shared by several tools is kept on the first
    # one only; the others point to it.
    share_tool_descriptions: bool = False
    limits: Limits = field(default_factory=Limits)
    rules: tuple[line_rules.Rule, ...] = ()  # the user's keep/drop rules

    @classmethod
    def from_config(cls, cfg=None) -> Settings:
        from siftctx import config

        cfg = cfg or config.current()
        c = cfg.compression
        base = cls()
        rules, problems = line_rules.parse(getattr(cfg, "rules", None))
        for problem in problems:
            log.warning("config.toml: %s", problem)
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
            dedupe_reads=bool(c.get("dedupe_reads", base.dedupe_reads)),
            dedupe_tools=bool(c.get("dedupe_tools", base.dedupe_tools)),
            share_tool_descriptions=bool(
                c.get("share_tool_descriptions", base.share_tool_descriptions)
            ),
            rules=rules,
        )

    def cache_key(self) -> tuple:
        return (
            self.min_tokens,
            self.code_min_tokens,
            self.min_saving,
            self.reversible,
            self.prose_model,
            self.limits,
            self.dedupe_reads,
            self.dedupe_tools,
            self.share_tool_descriptions,
            self.rules,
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


class LeftAlone(NamedTuple):
    """A tool result sent as it was, and why. Built for every such result on every
    request, so nothing is computed until the store finds it's a new one."""

    text: str
    tool: str
    reason: str  # protected, recent, below_threshold or saved_little
    kind: str = ""

    def key(self) -> tuple:
        # Python caches a string's hash (token counting already asked for it), so
        # this costs nothing. In-process only: the value differs between runs.
        return hash(self.text), len(self.text), self.tool, self.reason

    def row(self) -> tuple[str, str, str, int, str]:
        """(ref, tool, kind, tokens, reason): never the text itself."""
        kind = self.kind or ("file" if _is_read(self.tool) else "")
        if not kind and self.reason == "below_threshold":
            kind = kind_of(self.text)  # short, so quick
        return ref_for(self.text), self.tool, kind, count_text(self.text), self.reason


@dataclass
class CompressResult:
    messages: list[dict[str, Any]]
    tokens_before: int
    tokens_after: int
    items: list[CompressedItem]
    left: list[LeftAlone] = field(default_factory=list)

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
    walker.repeat_reads, walker.pinned = counter.repeat_reads, counter.pinned
    if settings.aggressive:
        walker.stale_before = counter.seen - settings.keep_fresh
    getattr(walker, method)(out)

    after = count_messages(out) if walker.items else before
    return CompressResult(out, before, after, walker.items, walker.left)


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
        self.left: list[LeftAlone] = []
        self.commands: dict[str, str] = {}  # call id -> shell command, when there are rules
        self.rules: line_rules.LineRules | None = None  # for the result being compressed
        self.tool_names: dict[str, str] = {}
        # Repeated file reads (found in the counting pass, applied in the real one).
        self.read_calls: dict[str, tuple[str | None, int]] = {}  # call id -> (path, edits so far)
        self.edit_log: list[str | None] = []  # arguments of non-read calls; None = unknown edit
        self.read_heads: dict[tuple[str, str], tuple[int, int]] = {}
        self.repeat_reads: dict[int, str] = {}  # result index -> path of the earlier copy
        self.pinned: set[int] = set()  # reads a later read points to: kept verbatim
        self.gemini_pending: dict[str, deque[str]] = {}
        self.gemini_calls = 0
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
                        self._note_call(call["id"], fn.get("name", ""), fn.get("arguments"))
                if isinstance(content, list):  # Anthropic
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            self._note_call(
                                block.get("id", ""), block.get("name", ""), block.get("input")
                            )
                continue

            if role == "tool":  # OpenAI tool result
                call_id = msg.get("tool_call_id", "")
                name = self.tool_names.get(call_id)
                _put(msg, "content", content, self._tool_result(content, name, call_id))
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
                            call_id = block.get("tool_use_id", "")
                            name = self.tool_names.get(call_id)
                            old = block.get("content")
                            _put(block, "content", old, self._tool_result(old, name, call_id))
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
                args = next((item[k] for k in ("arguments", "input", "action") if k in item), None)
                # Only Codex's code-mode tool runs a script; other freeform tools
                # (apply_patch) send text that merely may contain `tools.x(`.
                script = item.get("input") if name == CODE_MODE_TOOL else None
                if isinstance(script, str):
                    self._note_script(item["call_id"], self._code_mode_tool(name, script), script)
                else:
                    self._note_call(item["call_id"], name, args)
            elif kind.endswith("_call_output") and "output" in item:
                call_id = item.get("call_id", "")
                name = self.tool_names.get(call_id)
                old = item["output"]
                _put(item, "output", old, self._tool_result(old, name, call_id))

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
                fc = part.get("functionCall")
                if isinstance(fc, dict):
                    self._note_gemini_call(fc)
                fr = part.get("functionResponse")
                if isinstance(fr, dict) and "response" in fr:
                    old = fr["response"]
                    call_id = self._gemini_result_id(fr)
                    _put(fr, "response", old, self._tool_result(old, fr.get("name"), call_id))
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

    # ------------------------------------------------------------ repeated reads

    def _note_call(self, call_id: str, name: str, args: Any) -> None:
        self.tool_names[call_id] = name
        if self.s.rules and not self.counting:
            command = line_rules.command_of(_args_obj(args))
            if command:
                self.commands[call_id] = command
        if not self.counting or not self.s.dedupe_reads:
            return
        parsed = _args_obj(args)
        if self._old_read(name):
            self.read_calls[call_id] = (_path_of(parsed), len(self.edit_log))
            return
        text = parsed if isinstance(parsed, str) else json.dumps(parsed, ensure_ascii=False)
        # An edit whose arguments don't name a file could have changed any file.
        unknown = (
            self._edits(name)
            and not (isinstance(parsed, dict) and _path_of(parsed))
            and (not isinstance(parsed, str) or not parsed.strip())
        )
        self.edit_log.append(None if unknown else text)

    def _note_script(self, call_id: str, name: str, script: str) -> None:
        """A code-mode script. Its reads have no path we can trust, so it never
        counts as a read; if it calls any edit tool, the target may be built at
        run time (`tools.apply_patch(p)`), so it counts as touching every file."""
        self.tool_names[call_id] = name
        if not self.counting or not self.s.dedupe_reads:
            return
        edits = bool(_CODE_MODE_ALIAS.search(script)) or any(
            self._edits(c) for c in _code_mode_names(script)
        )
        self.edit_log.append(None if edits else script)

    def _edits(self, name: str | None) -> bool:
        return is_edit(name)

    def _note_gemini_call(self, fc: dict[str, Any]) -> None:
        # Gemini pairs calls and responses by id when given, otherwise by name and order.
        name = fc.get("name") or ""
        call_id = fc.get("id")
        if not call_id:
            call_id = f"gemini#{self.gemini_calls}"
            self.gemini_pending.setdefault(name, deque()).append(call_id)
        self.gemini_calls += 1
        self._note_call(call_id, name, fc.get("args"))

    def _gemini_result_id(self, fr: dict[str, Any]) -> str | None:
        if fr.get("id"):
            return fr["id"]
        pending = self.gemini_pending.get(fr.get("name") or "")
        return pending.popleft() if pending else None

    def _scan_read(self, index: int, content: Any, tool: str | None, call_id: str | None) -> None:
        """Counting pass: is this read identical to an earlier one still in the request?

        Only protected reads qualify: those stay verbatim unless aggressive mode
        compresses them once stale. In aggressive mode a read only points to an
        earlier copy that was still fresh when it arrived (at most `keep_fresh`
        results back), and that copy is then never compressed, so neither result
        changes more than once as the conversation grows.
        """
        info = self.read_calls.get(call_id) if call_id is not None else None
        if not info or not info[0] or not self._old_read(tool) or not self._protected(tool):
            return
        path, edits_at_call = info
        text = _read_text(content)
        if text is None or text.startswith("[siftctx"):
            return
        # Keyed on the file text: block fields such as cache_control don't make
        # a read different.
        key = (path, ref_for(text))
        head = self.read_heads.get(key)
        if head is not None:
            first, edits_then = head
            close = (
                not self.s.aggressive or first in self.pinned or index - first <= self.s.keep_fresh
            )
            if close and not self._edited_since(path, edits_then) and self._worth(text, path):
                self.repeat_reads[index] = path
                self.pinned.add(first)
                return
        self.read_heads[key] = (index, edits_at_call)

    def _edited_since(self, path: str, start: int) -> bool:
        name = _basename(path)
        return any(t is None or name in t for t in self.edit_log[start:])

    def _marker(self, text: str, path: str) -> str:
        if self.s.reversible:
            ref = ref_for(text)
            return (
                f"[siftctx ref={ref} | identical to the earlier read of {path} above; unchanged. "
                f'The original can be fetched with the siftctx_retrieve tool: ref="{ref}".]'
            )
        return f"[siftctx | identical to the earlier read of {path} above; unchanged]"

    def _worth(self, text: str, path: str) -> bool:
        before, after = count_text(text), count_text(self._marker(text, path))
        return before >= 2 * after and after <= before * (1 - self.s.min_saving)

    def _repeat_read(self, content: Any, tool: str | None, path: str) -> Any:
        text = _read_text(content) or ""
        marker = self._marker(text, path)
        ref = ref_for(text) if self.store else None
        # Same marker every turn; the cache only tells whether it was sent before.
        key = ("repeat_read", ref_for(text), path, str(self.store.path) if self.store else None)
        repeat = _CACHE.get(key) is not None
        if not repeat:
            if self.store:
                self.store.put(text)
            _CACHE.put(key, True)
        self.items.append(
            CompressedItem(
                ref, tool, "repeat_read", count_text(text), count_text(marker), repeat=repeat
            )
        )
        if isinstance(content, dict):  # Gemini functionResponse.response must stay an object
            return {next(iter(content)) if len(content) == 1 else "output": marker}
        if isinstance(content, list):
            # One block, keeping the blocks' other fields (cache_control): dropping
            # a cache breakpoint would change what the provider caches.
            fields = [p for p in content if isinstance(p, dict)]
            if not fields:
                return [marker]
            block = {"type": fields[0].get("type", "text")}
            for p in fields:
                block.update((k, v) for k, v in p.items() if k not in ("type", "text"))
            block["text"] = marker
            return [block]
        return marker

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

    def _code_mode_tool(self, name: str, script: str) -> str:
        """Codex's code mode sends one freeform `exec` tool whose script calls the
        real tools (`tools.apply_patch(...)`, `tools.mcp__siftctx__siftctx_retrieve(...)`).
        If the script calls a protected tool, protect the whole result, by the
        most protective tool it calls: retrieve/memory, then edits, then reads
        (aggressive mode compresses stale reads, never the others)."""
        if _CODE_MODE_ALIAS.search(script):
            return "apply_patch"  # unknown calls: keep the result exact
        protected = [c for c in _code_mode_names(script) if self._protected(c)]
        for wanted in (
            lambda c: RETRIEVE_TOOL in c or any(m in c for m in MEMORY_TOOLS),
            lambda c: not self._old_read(c),
            lambda c: True,
        ):
            found = next((c for c in protected if wanted(c)), None)
            if found:
                return found
        return name

    def _tool_result(self, content: Any, tool: str | None, call_id: str | None = None) -> Any:
        index = self.seen
        self.seen += 1
        if self.counting:
            if self.s.dedupe_reads:
                self._scan_read(index, content, tool, call_id)
            return content
        recent = self.skip_from is not None and index >= self.skip_from
        if index in self.repeat_reads and not recent:
            return self._repeat_read(content, tool, self.repeat_reads[index])
        # A read a later identical read points to stays verbatim, even when stale.
        stale = (
            self.stale_before is not None and index < self.stale_before and index not in self.pinned
        )
        protected = self._protected(tool)
        if protected and not (stale and self._old_read(tool)):
            # Aggressive mode compresses a read once it's old.
            waiting = self.s.aggressive and self._old_read(tool) and index not in self.pinned
            self._note_left(content, tool, "recent" if waiting else "protected")
            return content
        if recent:
            self._note_left(content, tool, "recent")
            return content
        self.rules = None
        if self.s.rules and not protected:
            command = self.commands.get(call_id) if call_id is not None else None
            self.rules = line_rules.rules_for(self.s.rules, tool, command)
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
        return _is_read(tool)

    def _note_left(self, content: Any, tool: str | None, reason: str) -> None:
        if isinstance(content, str):
            if len(content) >= NOTE_MIN_CHARS and not content.startswith("[siftctx"):
                self.left.append(LeftAlone(content, tool or "", reason))
        elif isinstance(content, list):
            for part in content:
                self._note_left(part.get("text") if isinstance(part, dict) else part, tool, reason)
        elif isinstance(content, dict):
            for value in content.values():
                self._note_left(value, tool, reason)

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
            if len(text) >= NOTE_MIN_CHARS:
                self.left.append(LeftAlone(text, tool or "", "below_threshold"))
            return text
        terms = query_terms(self.last_user_text)
        # Agents resend the whole conversation every turn. Compression is
        # deterministic, so reuse earlier results instead of redoing them.
        key = (
            ref_for(text),
            terms,
            self.s.cache_key(),
            str(self.store.path) if self.store else None,
            self.rules,
        )
        cached = _CACHE.get(key)
        if cached is not None:
            result, item, why = cached
            if item:
                self.items.append(dataclasses.replace(item, repeat=True))
            if result is None:
                self._left(text, tool, *why)
                return text
            return result
        result, why = self._compress_uncached(text, tool, terms)
        if result is None:
            _CACHE.put(key, (None, None, why))
            self._left(text, tool, *why)
            return text
        _CACHE.put(key, (result, self.items[-1], why))
        return result

    def _left(self, text: str, tool: str | None, reason: str, kind: str) -> None:
        if len(text) >= NOTE_MIN_CHARS:
            self.left.append(LeftAlone(text, tool or "", reason, kind))

    def _compress_uncached(
        self, text: str, tool: str | None, terms: frozenset[str]
    ) -> tuple[str | None, tuple[str, str]]:
        """(compressed, ("", kind)), or (None, (reason, kind)) to leave the text alone."""
        before = count_text(text)
        if before < self.s.min_tokens:
            return None, ("below_threshold", "")
        compressed, kind = compress_text(text, terms, self.s.limits, self.s.prose_model, self.rules)
        if kind == "code" and before < self.s.code_min_tokens:
            return None, ("below_threshold", kind)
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
            return None, ("saved_little", kind)
        if self.store:
            self.store.put(text)
        self.items.append(CompressedItem(ref, tool, kind, before, after))
        return result, ("", kind)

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


# ---------------------------------------------------------------- repeated reads


def _is_read(tool: str | None) -> bool:
    return bool(tool) and (tool in READ_TOOLS or tool.rsplit("__", 1)[-1] in READ_TOOLS)


def is_edit(tool: str | None) -> bool:
    """A tool that changes files, going by its name."""
    if not tool or _is_read(tool):
        return False
    short = tool.rsplit("__", 1)[-1]
    return short in DEFAULT_PROTECTED_TOOLS or any(w in short.lower() for w in EDIT_WORDS)


def _args_obj(args: Any) -> Any:
    """Tool call arguments as an object; OpenAI sends them as a JSON string."""
    if isinstance(args, str):
        try:
            return json.loads(args)
        except ValueError:
            return args
    return args if args is not None else {}


def _path_of(args: Any) -> str | None:
    if isinstance(args, dict):
        for key in PATH_ARGS:
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _basename(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or path


def _read_text(content: Any) -> str | None:
    """The text of a file read result, or None if it holds anything else (images)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content:
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif (
                isinstance(p, dict)
                and p.get("type") in ("text", "input_text", "output_text")
                and isinstance(p.get("text"), str)
            ):
                parts.append(p["text"])
            else:
                return None
        return "\n".join(parts)
    if isinstance(content, dict) and content and all(isinstance(v, str) for v in content.values()):
        if len(content) == 1:
            return next(iter(content.values()))
        return json.dumps(content, ensure_ascii=False)
    return None


# ---------------------------------------------------------------- tool definitions


def dedupe_tools(tools: Any, settings: Settings | None = None) -> tuple[list[Any], int, int] | None:
    """Drop exact duplicate tool definitions from a request's `tools` list.

    Handles Anthropic, OpenAI Chat/Responses and Gemini (`functionDeclarations`)
    tool lists. The first copy of each definition stays where it was, so the
    result is the same for the same input. With `share_tool_descriptions`, a long
    description that several tools share is kept on the first tool only.

    Returns (new list, tokens before, tokens after), or None if nothing changed.
    The input is never modified.
    """
    settings = settings or Settings()
    if not isinstance(tools, list) or not (
        settings.dedupe_tools or settings.share_tool_descriptions
    ):
        return None
    out = copy.deepcopy(tools)
    changed = False
    if settings.dedupe_tools:
        seen: set[str] = set()
        decls_seen: set[str] = set()
        kept = []
        for tool in out:
            key = _canon(tool)
            if key in seen:
                changed = True
                continue
            seen.add(key)
            field_name = _decl_field(tool)
            if field_name:  # Gemini: one tool object holds many declarations
                decls = tool[field_name]
                unique = []
                for decl in decls:
                    k = _canon(decl)
                    if k not in decls_seen:
                        decls_seen.add(k)
                        unique.append(decl)
                if len(unique) != len(decls):
                    changed = True
                    if not unique:  # Gemini rejects an empty declarations list
                        if len(tool) == 1:
                            continue
                        del tool[field_name]
                    else:
                        tool[field_name] = unique
            kept.append(tool)
        out = kept
    if settings.share_tool_descriptions:
        first: dict[str, str] = {}
        for holder in _tool_holders(out):
            text, name = holder.get("description"), holder.get("name")
            if not isinstance(text, str) or len(text) < SHARED_DESCRIPTION_MIN_CHARS:
                continue
            if not isinstance(name, str) or not name:
                continue
            if text in first and first[text] != name:
                holder["description"] = f"Same description as the {first[text]} tool."
                changed = True
            else:
                first.setdefault(text, name)
    if not changed:
        return None
    return out, count_messages(tools), count_messages(out)


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _decl_field(tool: Any) -> str | None:
    if isinstance(tool, dict):
        for key in ("functionDeclarations", "function_declarations"):
            if isinstance(tool.get(key), list):
                return key
    return None


def _tool_holders(tools: list[Any]):
    """The dicts that carry each tool's name and description, in order."""
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        field_name = _decl_field(tool)
        if field_name:
            yield from (d for d in tool[field_name] if isinstance(d, dict))
        elif isinstance(tool.get("function"), dict):
            yield tool["function"]
        elif "name" in tool:
            yield tool
