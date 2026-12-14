"""Content-aware compressors.

Every function here is deterministic: the same input (and the same query terms)
always gives the same output. That matters because providers cache prompt
prefixes; if an old tool result compressed differently on each turn, every
request would miss the cache.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

IMPORTANT = re.compile(
    r"\b(error|errors|fatal|exception|traceback|fail|failed|failure|panic|critical|"
    r"warn|warning|denied|refused|timeout|timed out|abort|aborted|segfault|assert)\b",
    re.IGNORECASE,
)

_STOPWORDS = {
    "what",
    "when",
    "where",
    "which",
    "with",
    "this",
    "that",
    "there",
    "their",
    "about",
    "from",
    "have",
    "does",
    "into",
    "please",
    "could",
    "would",
    "should",
    "these",
    "those",
    "make",
    "show",
    "tell",
    "file",
    "files",
    "line",
    "lines",
    "they",
    "them",
    "then",
}


def query_terms(query: str) -> frozenset[str]:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_\-]{3,}", query or "")
    return frozenset(w.lower() for w in words if w.lower() not in _STOPWORDS)


def _matches(text: str, terms: frozenset[str]) -> bool:
    if IMPORTANT.search(text):
        return True
    if terms:
        low = text.lower()
        return any(t in low for t in terms)
    return False


@dataclass(frozen=True)
class Limits:
    head_lines: int = 15
    tail_lines: int = 15
    context_lines: int = 2
    max_important: int = 60
    json_keep_head: int = 5
    json_keep_tail: int = 2
    json_max_matches: int = 10
    json_list_threshold: int = 12
    max_string_chars: int = 2000


# ---------------------------------------------------------------- detection

_CODE_HINT = re.compile(
    r"^\s*(def |class |import |from \S+ import|function |const |let |var |public |private |"
    r"#include|package |fn |func |}|{|return\b)"
)


def kind_of(text: str) -> str:
    stripped = text.lstrip()
    if stripped[:1] in "[{":
        try:
            json.loads(stripped)
            return "json"
        except ValueError:
            pass
    lines = text.splitlines()
    if len(lines) >= 20:
        sample = lines[:200]
        code_like = sum(1 for ln in sample if _CODE_HINT.match(ln))
        if code_like / len(sample) > 0.25:
            return "code"
        return "lines"
    return "prose"


# ---------------------------------------------------------------- normalising

_NORMALISERS = [
    (
        re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
        "<ts>",
    ),
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
        "<uuid>",
    ),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"\b[0-9a-f]{12,}\b", re.I), "<hex>"),
    (re.compile(r"\d+(?:\.\d+)?"), "#"),
]


def template(line: str) -> str:
    for pattern, repl in _NORMALISERS:
        line = pattern.sub(repl, line)
    return line.strip()


# ---------------------------------------------------------------- line text


def compress_lines(text: str, terms: frozenset[str], limits: Limits = Limits()) -> str:
    """Keep head, tail, and important/relevant lines with context; summarise the rest."""
    lines = text.splitlines()
    n = len(lines)
    keep: set[int] = set(range(min(limits.head_lines, n)))
    keep.update(range(max(0, n - limits.tail_lines), n))

    # Important lines, but don't let one repeated error template flood the output.
    seen_templates: dict[str, int] = {}
    important = 0
    for i, line in enumerate(lines):
        if not _matches(line, terms):
            continue
        t = template(line)
        seen_templates[t] = seen_templates.get(t, 0) + 1
        if seen_templates[t] > 2 or important >= limits.max_important:
            continue
        important += 1
        lo, hi = max(0, i - limits.context_lines), min(n, i + limits.context_lines + 1)
        keep.update(range(lo, hi))

    out: list[str] = []
    i = 0
    while i < n:
        if i in keep:
            out.append(lines[i])
            i += 1
            continue
        start = i
        while i < n and i not in keep:
            i += 1
        out.append(_gap_summary(lines[start:i]))

    repeats = {t: c for t, c in seen_templates.items() if c > 2}
    if repeats:
        top = sorted(repeats.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        out.append(
            "[slimctx: repeated important lines → "
            + "; ".join(f"{c}× {t[:120]!r}" for t, c in top)
            + "]"
        )
    return "\n".join(out)


def _gap_summary(gap: list[str]) -> str:
    counts: dict[str, int] = {}
    for line in gap:
        if line.strip():
            t = template(line)
            counts[t] = counts.get(t, 0) + 1
    if not counts:
        return f"[... {len(gap)} blank lines omitted ...]"
    common, c = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    return f"[... {len(gap)} lines omitted; most common pattern ({c}×): {common[:160]!r} ...]"


# ---------------------------------------------------------------- JSON


def compress_json(text: str, terms: frozenset[str], limits: Limits = Limits()) -> str | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return json.dumps(_shrink(data, terms, limits), ensure_ascii=False, separators=(",", ":"))


def _shrink(value, terms, limits):
    if isinstance(value, dict):
        return {k: _shrink(v, terms, limits) for k, v in value.items()}
    if isinstance(value, str) and len(value) > limits.max_string_chars:
        if value.count("\n") >= 40:  # e.g. {"output": "<command output>", ...}
            return compress_lines(value, terms, limits)
        half = limits.max_string_chars // 2
        return value[:half] + f" [... {len(value) - 2 * half} chars omitted ...] " + value[-half:]
    if not isinstance(value, list):
        return value
    n = len(value)
    if n <= limits.json_list_threshold:
        return [_shrink(v, terms, limits) for v in value]

    keep = set(range(limits.json_keep_head)) | set(range(n - limits.json_keep_tail, n))
    matched = 0
    for i, item in enumerate(value):
        if i in keep or matched >= limits.json_max_matches:
            continue
        if _matches(json.dumps(item, ensure_ascii=False), terms):
            keep.add(i)
            matched += 1

    out = []
    omitted = 0
    for i, item in enumerate(value):
        if i in keep:
            if omitted:
                out.append(f"[slimctx: {omitted} items omitted]")
                omitted = 0
            out.append(_shrink(item, terms, limits))
        else:
            omitted += 1
    if omitted:
        out.append(f"[slimctx: {omitted} items omitted]")

    keys = _common_keys(value)
    if keys:
        out.append(f"[slimctx: {n} items total; item keys: {', '.join(keys[:20])}]")
    return out


def _common_keys(items: list) -> list[str]:
    dicts = [d for d in items if isinstance(d, dict)]
    if len(dicts) < len(items) * 0.8:
        return []
    order: dict[str, None] = {}
    for d in dicts:
        for k in d:
            order.setdefault(k, None)
    return list(order)


# ---------------------------------------------------------------- prose


def compress_prose(text: str, limits: Limits = Limits()) -> str:
    cap = limits.max_string_chars * 2
    if len(text) <= cap:
        return text
    half = cap // 2
    return text[:half] + f"\n[... {len(text) - cap} chars omitted ...]\n" + text[-half:]


# ---------------------------------------------------------------- dispatcher


def compress_text(text: str, terms: frozenset[str], limits: Limits = Limits()) -> tuple[str, str]:
    """Return (compressed_text, kind). The caller decides whether the saving is worth it."""
    kind = kind_of(text)
    if kind == "json":
        result = compress_json(text, terms, limits)
        if result is not None:
            return result, kind
        kind = "lines"
    if kind in ("lines", "code"):
        return compress_lines(text, terms, limits), kind
    return compress_prose(text, limits), kind
