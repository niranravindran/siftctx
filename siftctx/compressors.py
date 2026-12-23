"""Content-aware compressors.

Every function here is deterministic: the same input (and the same query terms)
always gives the same output. That matters because providers cache prompt
prefixes; if an old tool result compressed differently on each turn, every
request would miss the cache.
"""

from __future__ import annotations

import bisect
import functools
import json
import re
from dataclasses import dataclass

# The error keywords are listed once here; both IMPORTANT and the ASCII fast
# path in `_ascii_matcher` are built from these, so they can't drift apart.
# Whole words (lower-case letters and spaces, starting and ending with a letter).
_KEYWORDS = tuple(
    "error|errors|fatal|exception|traceback|fail|failed|failure|panic|panicked|critical|"
    "warn|warning|denied|refused|timeout|timed out|abort|aborted|segfault|assert|"
    # Failures that don't say "error": dependency resolvers, Kubernetes, Terraform.
    "unsatisfiable|no solution found|crashloopbackoff|imagepullbackoff|errimagepull|"
    "oomkilled|evicted|must be replaced|forces replacement".split("|")
)
# Word endings inside a longer word: ValueError, AssertionError, NullPointerException.
_CLASS_SUFFIXES = ("error", "exception")
# Failure marks of test runners and installers (node --test, jest, vitest, uv),
# standing alone so "30×" doesn't count. All non-ASCII (the fast path relies on it).
_FAIL_MARKS = "✖✕✗✘×"

IMPORTANT = re.compile(
    r"\b(?:" + "|".join(_KEYWORDS) + r")\b"
    r"|\B(?:" + "|".join(_CLASS_SUFFIXES) + r")\b"
    rf"|[{_FAIL_MARKS}](?<!\S[{_FAIL_MARKS}])(?!\S)",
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


@functools.lru_cache(maxsize=256)  # asked again for every tool result in the history
def query_terms(query: str) -> frozenset[str]:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_\-]{3,}", query or "")
    return frozenset(w.lower() for w in words if w.lower() not in _STOPWORDS)


@functools.lru_cache(maxsize=256)
def matcher(terms: frozenset[str]) -> re.Pattern:
    """One regex for error keywords plus the user's question words (case-insensitive)."""
    parts = [IMPORTANT.pattern] + [re.escape(t) for t in sorted(terms)]
    return re.compile("|".join(f"(?:{p})" for p in parts), re.IGNORECASE)


def _matches(text: str, terms: frozenset[str]) -> bool:
    return matcher(terms).search(text) is not None


# What `_ascii_matcher` assumes about the lists above; checked at import so a
# new entry that breaks it fails every test instead of silently dropping lines.
assert all(re.fullmatch(r"[a-z](?:[a-z ]*[a-z])?", w) for w in _KEYWORDS + _CLASS_SUFFIXES)
assert not any(c.isascii() for c in _FAIL_MARKS)


@functools.lru_cache(maxsize=256)
def _ascii_matcher(terms: frozenset[str]) -> re.Pattern:
    """`matcher(terms)` for lower-cased ASCII text, several times faster.

    Every alternative starts with a literal letter, so the regex engine skips
    positions that can't start a match instead of trying each alternative
    there. For a word character x, `x(?<!\\w.)` is `\\bx` and `x(?<=\\w.)` is
    `\\Bx`. The failure marks are non-ASCII so they can't occur in this text.
    Matches never span a newline, so the lines with a match are exactly those
    of `matcher(terms)`.
    """
    parts = [w[0] + r"(?<!\w.)" + w[1:] + r"\b" for w in _KEYWORDS]
    parts += [w[0] + r"(?<=\w.)" + w[1:] + r"\b" for w in _CLASS_SUFFIXES]
    parts += [re.escape(t.lower()) for t in sorted(terms)]
    return re.compile("|".join(parts))


@functools.lru_cache(maxsize=256)
def _terms_matcher(terms: frozenset[str]) -> re.Pattern:
    """The user's question words only, without the error keywords."""
    return re.compile("|".join(re.escape(t) for t in sorted(terms)), re.IGNORECASE)


def _is_important(text: str) -> bool:
    """`IMPORTANT.search(text) is not None`, faster for ASCII text."""
    if text.isascii():
        return _ascii_matcher(frozenset()).search(text.lower()) is not None
    return IMPORTANT.search(text) is not None


def matching_lines(text: str, terms: frozenset[str]) -> list[int]:
    """Indexes of lines that match, found with one pass over the whole text."""
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    found: list[int] = []
    last = -1
    if text.isascii() and all(t.isascii() and "\n" not in t for t in terms):
        # For ASCII, re.IGNORECASE is exactly "compare lower-cased", and lower()
        # keeps every character in place, so match positions are the same.
        matches = _ascii_matcher(terms).finditer(text.lower())
    else:
        matches = matcher(terms).finditer(text)
    for m in matches:
        line = bisect.bisect_right(starts, m.start()) - 1
        if line != last:
            found.append(line)
            last = line
    return found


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
    diff_lines: int = 120  # changed lines kept of a diff, shared over its files
    lint_examples: int = 3  # different messages shown in full per lint rule


# ---------------------------------------------------------------- detection

_CODE_HINT = re.compile(
    r"^\s*(def |class |import |from \S+ import|function |const |let |var |public |private |"
    r"#include|package |fn |func |}|{|return\b)"
)


_LINE_NO = re.compile(r"^\s*\d+(?:\t|: ?|→| \| |\s{2,})")
_LOGLIKE = re.compile(r"^\s*(\[?\d{4}-\d{2}-\d{2}|\[?\d{2}:\d{2}:\d{2}|(INFO|DEBUG|WARN|ERROR)\b)")


def _looks_like_code(sample: list[str], text: str) -> bool:
    # Brace/semicolon languages: most lines end in ; { } or ).
    ends = sum(1 for ln in sample if ln.rstrip().endswith((";", "{", "}", ")", ",")))
    if ends / len(sample) > 0.5 and any(ln.rstrip().endswith("{") for ln in sample):
        return True
    # Python: it parses and defines functions or classes.
    if len(text) > 300_000 or not any(
        ln.lstrip().startswith(("def ", "class ", "async def ")) for ln in sample
    ):
        return False
    import ast

    body = "\n".join(_LINE_NO.sub("", ln, count=1) for ln in text.splitlines())
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return False
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in tree.body
    )


# A plain word, optionally wrapped in quotes, brackets or punctuation.
_WORDY = re.compile(r"""^[("'`*_\[]*[A-Za-z][a-z'’-]*[)"'`.,;:!?*_\]]*$""")


def _sentence_like(line: str) -> bool:
    """Eight or more words, mostly plain ones.

    Prose is mostly plain words; long tool lines (kubectl tables, docker build
    steps, npm's verbose log) are mostly names, numbers, paths and URLs.
    """
    tokens = line.split()
    return len(tokens) >= 8 and sum(1 for t in tokens if _WORDY.match(t)) >= 0.6 * len(tokens)


def kind_of(text: str) -> str:
    stripped = text.lstrip()
    if stripped[:1] in "[{":
        try:
            json.loads(stripped)
            return "json"
        except ValueError:
            pass
    lines = text.splitlines()
    sample = [ln for ln in lines[:300] if ln.strip()]
    if not sample:
        return "prose"
    # Ignore line-number prefixes (cat -n, nl, grep -n) when sniffing for code.
    unnumbered = [_LINE_NO.sub("", ln, count=1) for ln in sample]
    if len(lines) >= 20:
        code_like = sum(1 for ln in unnumbered if _CODE_HINT.match(ln))
        if code_like / len(sample) > 0.25 or _looks_like_code(unnumbered, text):
            return "code"
        if sum(1 for ln in sample if _LOGLIKE.match(ln)) / len(sample) > 0.3:
            return "lines"
        sentence_like = sum(1 for ln in sample if _sentence_like(ln) and not _LOGLIKE.match(ln))
        if sentence_like / len(sample) > 0.5:
            return "prose"
        return "lines"
    return "prose"


# ---------------------------------------------------------------- normalising

# Timestamps, UUIDs, hex and numbers. The UUID and hex patterns are written
# `[hex](?<!\w.)...` rather than `\b[0-9a-f]...` with re.I: the same matches,
# but a leading character class lets the regex engine skip ahead quickly.
_H = "[0-9a-fA-F]"
_NORMALISERS = [
    (
        re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
        "<ts>",
    ),
    (
        re.compile(rf"{_H}(?<!\w.){_H}{{7}}-{_H}{{4}}-{_H}{{4}}-{_H}{{4}}-{_H}{{12}}\b"),
        "<uuid>",
    ),
    (re.compile(rf"0(?<!\w.)[xX]{_H}+\b"), "<hex>"),
    (re.compile(rf"{_H}(?<!\w.){_H}{{11,}}\b"), "<hex>"),
    (re.compile(r"\d+(?:\.\d+)?"), "#"),
]


def template(line: str) -> str:
    for pattern, repl in _NORMALISERS:
        line = pattern.sub(repl, line)
    return line.strip()


def templates(lines: list[str]) -> list[str]:
    """`[template(ln) for ln in lines]` with five regex passes in total, not five per line.

    Same result: no normaliser can match a newline, and a newline is a word
    boundary just like the start or end of a string.
    """
    if not lines or any("\n" in ln for ln in lines):
        return [template(ln) for ln in lines]
    text = "\n".join(lines)
    for pattern, repl in _NORMALISERS:
        text = pattern.sub(repl, text)
    return [ln.strip() for ln in text.split("\n")]


# ---------------------------------------------------------------- line text


def compress_lines(
    text: str,
    terms: frozenset[str],
    limits: Limits = Limits(),
    always: frozenset[int] = frozenset(),
    drop: frozenset[int] = frozenset(),
) -> str:
    """Keep head, tail, and important/relevant lines with context; summarise the rest.

    `always` and `drop` are line indexes picked by the user's rules.
    """
    lines = text.split("\n")  # same line boundaries as matching_lines()
    n = len(lines)
    rest = [i for i in range(n) if i not in drop] if drop else range(n)
    keep: set[int] = set(rest[: limits.head_lines])
    keep.update(rest[max(0, len(rest) - limits.tail_lines) :])

    # Important lines, but don't let one repeated error template flood the output.
    # Error lines claim the budget first: a question word can match every line
    # ("tests" in a pytest run) and would otherwise crowd out the traceback.
    matched = [i for i in matching_lines(text, terms) if i < n]
    if terms:
        errors = [i for i in matched if IMPORTANT.search(lines[i])]
        error_set = set(errors)
        matched = errors + [i for i in matched if i not in error_set]
    seen_templates: dict[str, int] = {}
    important = 0
    for i, t in zip(matched, templates([lines[i] for i in matched]), strict=True):
        seen_templates[t] = seen_templates.get(t, 0) + 1
        if seen_templates[t] > 2 or important >= limits.max_important:
            continue
        important += 1
        lo, hi = max(0, i - limits.context_lines), min(n, i + limits.context_lines + 1)
        keep.update(range(lo, hi))
    if drop:
        keep -= drop
    keep |= always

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
        gap = [lines[j] for j in range(start, i) if j not in drop] if drop else lines[start:i]
        if gap:
            out.append(_gap_summary(gap))
        if len(gap) < i - start:
            out.append(_dropped_note(i - start - len(gap)))

    repeats = {t: c for t, c in seen_templates.items() if c > 2}
    if repeats:
        top = sorted(repeats.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        out.append(
            "[siftctx: repeated important lines → "
            + "; ".join(f"{c}× {t[:120]!r}" for t, c in top)
            + "]"
        )
    return "\n".join(out)


def _dropped_note(count: int) -> str:
    return f"[... {count} line{'s' if count > 1 else ''} dropped by your rules ...]"


def _gap_summary(gap: list[str]) -> str:
    counts: dict[str, int] = {}
    # A spread-out sample is enough to name the most common pattern.
    step = max(1, len(gap) // 300)
    for t in templates([line for line in gap[::step] if line.strip()]):
        counts[t] = counts.get(t, 0) + 1
    if not counts:
        return f"[... {len(gap)} blank lines omitted ...]"
    common, c = max(counts.items(), key=lambda kv: (kv[1], kv[0]))
    share = round(100 * c / sum(counts.values()))
    return f"[... {len(gap)} lines omitted; {share}% look like: {common[:160]!r} ...]"


# ---------------------------------------------------------------- JSON


def compress_json(
    text: str, terms: frozenset[str], limits: Limits = Limits(), rules=None
) -> str | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    small = _shrink(data, terms, limits, rules)
    return json.dumps(small, ensure_ascii=False, separators=(",", ":"))


def _shrink(value, terms, limits, rules=None):
    if isinstance(value, dict):
        return {k: _shrink(v, terms, limits, rules) for k, v in value.items()}
    if isinstance(value, str) and len(value) > limits.max_string_chars:
        if value.count("\n") >= 40:  # e.g. {"output": "<command output>", ...}
            return _compress_output(value, terms, limits, rules)[0]
        half = limits.max_string_chars // 2
        return value[:half] + f" [... {len(value) - 2 * half} chars omitted ...] " + value[-half:]
    if not isinstance(value, list):
        return value
    n = len(value)
    if n <= limits.json_list_threshold:
        return [_shrink(v, terms, limits, rules) for v in value]

    keep = set(range(limits.json_keep_head)) | set(range(n - limits.json_keep_tail, n))
    # Pick the items to keep in order: errors, then items matching the question,
    # then odd ones out. A few places are kept for odd ones out, since a question
    # word like "prod" can match every item.
    cap = limits.json_max_matches
    errors: list[int] = []
    asked: list[int] = []
    for i, item in enumerate(value):
        if len(errors) >= cap:
            break
        if i in keep:
            continue
        dumped = json.dumps(item, ensure_ascii=False)
        if _is_important(dumped):
            errors.append(i)
        elif terms and len(asked) < cap and _terms_matcher(terms).search(dumped):
            asked.append(i)
    odd: list[int] = []
    if len(errors) < cap:
        found = set(errors)
        odd = [i for i in _outliers(value) if i not in keep and i not in found]
    asked_set = set(asked)
    reserve = min(len([i for i in odd if i not in asked_set]), max(1, cap // 4))
    first = max(0, cap - len(errors) - reserve)
    seen: set[int] = set()
    for i in errors + asked[:first] + odd + asked[first:]:
        if len(seen) >= cap:
            break
        if i not in seen:
            seen.add(i)
            keep.add(i)

    out = []
    omitted = 0
    for i, item in enumerate(value):
        if i in keep:
            if omitted:
                out.append(f"[siftctx: {omitted} items omitted]")
                omitted = 0
            out.append(_shrink(item, terms, limits, rules))
        else:
            omitted += 1
    if omitted:
        out.append(f"[siftctx: {omitted} items omitted]")

    keys = _common_keys(value)
    if keys:
        out.append(f"[siftctx: {n} items total; item keys: {', '.join(keys[:20])}]")
    return out


def _leaves(value, path: str = "", depth: int = 0) -> set[tuple[str, object]]:
    """(path, value) for the short scalar fields of a JSON value."""
    if isinstance(value, dict) and depth < 5:
        out: set[tuple[str, object]] = set()
        for k, v in value.items():
            out |= _leaves(v, f"{path}.{k}", depth + 1)
        return out
    if isinstance(value, list) and depth < 5:
        out = set()
        for v in value[:20]:
            out |= _leaves(v, path + "[]", depth + 1)
        return out
    if isinstance(value, (str, int, float, bool)) or value is None:
        if not isinstance(value, str) or len(value) <= 100:
            return {(path, value)}
    return set()


def _outliers(items: list) -> list[int]:
    """Indexes of items that lack a field value nearly every other item has.

    E.g. the one instance whose state is "stopped" among 149 "running" ones.
    """
    n = len(items)
    if n < 20:
        return []
    leaves = [_leaves(x) for x in items]
    counts: dict[tuple[str, object], int] = {}
    for s in leaves:
        for leaf in s:
            counts[leaf] = counts.get(leaf, 0) + 1
    rare = max(1, n // 50)  # "nearly every": all but 2%
    common = {leaf for leaf, c in counts.items() if n - rare <= c < n}
    if not common:
        return []
    return [i for i, s in enumerate(leaves) if not common <= s]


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


def truncate_middle(text: str, limits: Limits = Limits()) -> str:
    cap = limits.max_string_chars * 2
    if len(text) <= cap:
        return text
    half = cap // 2
    return text[:half] + f"\n[... {len(text) - cap} chars omitted ...]\n" + text[-half:]


# ---------------------------------------------------------------- dispatcher


def _compress_output(text: str, terms, limits, rules=None, fallback=None) -> tuple[str, str]:
    """(compressed, kind) of command output: a known format, `fallback`'s choice, or lines.

    `rules` (siftctx.rules.LineRules) pick lines to keep and drop. Line output
    and diffs handle them in place; other kinds get the lines removed first. All but
    lines get a count of them at the end, and any kept line they left out added back.
    """
    from siftctx.formats import compress_format

    always, drop = rules.select(text, terms) if rules else (frozenset(), frozenset())
    rest = text
    if drop:
        rest = "\n".join(ln for i, ln in enumerate(text.split("\n")) if i not in drop)
    dropped = len(drop)
    if formatted := compress_format(text, terms, limits, drop):
        out, kind, dropped = formatted
    elif fallback and (found := fallback(rest)):
        out, kind = found
    else:
        return compress_lines(text, terms, limits, always, drop), "lines"
    if always:
        lines, shown = text.split("\n"), set(out.split("\n"))
        missing = [lines[i] for i in sorted(always) if lines[i] not in shown]
        if missing:
            out += "\n[siftctx: more lines kept by your rules]\n"
            out += "\n".join(dict.fromkeys(missing))
    if dropped:
        out += "\n" + _dropped_note(dropped)
    return out, kind


def compress_text(
    text: str,
    terms: frozenset[str],
    limits: Limits = Limits(),
    prose_model: str = "",
    rules=None,
) -> tuple[str, str]:
    """Return (compressed_text, kind). The caller decides whether the saving is worth it.

    In JSON, `rules` apply to the lines of long strings (command output in a
    wrapper), not to the JSON itself.
    """
    from siftctx.code import compress_code
    from siftctx.prose import compress_prose

    if text.lstrip()[:1] in ("{", "["):
        result = compress_json(text, terms, limits, rules)
        if result is not None:
            return result, "json"

    def by_kind(rest: str) -> tuple[str, str] | None:
        kind = kind_of(rest)
        if kind == "code":
            folded = compress_code(rest, terms)
            return (folded if folded != rest else compress_lines(rest, terms, limits)), kind
        if kind == "prose":
            result = compress_prose(rest, terms, model=prose_model)
            return (result if result != rest else truncate_middle(rest, limits)), kind
        return None  # lines (JSON was handled above)

    return _compress_output(text, terms, limits, rules, by_kind)
