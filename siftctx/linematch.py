"""Regular expressions for user rules that can't hang a request.

Python's `re` backtracks: `(a+)+$` takes exponential time on some lines, can't
be interrupted, and a time limit would make output depend on the machine. So
rule patterns are parsed with Python's own parser and turned into a finite
automaton when the config is loaded. Checking a line is then one table lookup
per character whatever the pattern or the text; a pattern whose automaton would
be too large is refused up front.

Supported: everything that describes a regular language (literals, classes,
groups, `|`, repeats, `^ $ \\b \\B`, `(?i)`). Not supported: backreferences,
lookaround, atomic groups and possessive repeats. `\\w \\d \\s \\b` and
ignore-case cover ASCII only.
"""

from __future__ import annotations

import functools
import re
import warnings
from bisect import bisect_right
from re import _constants as sre
from re import _parser

MAX_PATTERN = 500  # characters in one pattern
MAX_NODES = 2000
MAX_DEPTH = 50  # groups inside groups
MAX_STATES = 500
MAX_WORK = 100_000  # automaton nodes visited while building; keeps loading fast

_TOP = 0x10FFFF
_DIGIT = ((48, 57),)
_SPACE = ((9, 13), (32, 32))
_WORD = ((48, 57), (65, 90), (95, 95), (97, 122))
_START, _LINE_END = "start", "end"
_MATCH = -1


class PatternError(ValueError):
    """The pattern is invalid, unsupported or too complex; the message says which."""


def _invert(spans) -> tuple:
    out, at = [], 0
    for a, b in sorted(spans):
        if a > at:
            out.append((at, a - 1))
        at = max(at, b + 1)
    if at <= _TOP:
        out.append((at, _TOP))
    return tuple(out)


def _fold(spans) -> tuple:
    """Add the other case of every ASCII letter."""
    out = list(spans)
    for a, b in spans:
        for lo, hi, shift in ((65, 90, 32), (97, 122, -32)):
            if max(a, lo) <= min(b, hi):
                out.append((max(a, lo) + shift, min(b, hi) + shift))
    return tuple(out)


_CATEGORIES = {
    sre.CATEGORY_DIGIT: _DIGIT,
    sre.CATEGORY_NOT_DIGIT: _invert(_DIGIT),
    sre.CATEGORY_SPACE: _SPACE,
    sre.CATEGORY_NOT_SPACE: _invert(_SPACE),
    sre.CATEGORY_WORD: _WORD,
    sre.CATEGORY_NOT_WORD: _invert(_WORD),
}
_ANCHORS = {
    sre.AT_BEGINNING: "^",
    sre.AT_BEGINNING_STRING: "^",
    sre.AT_END: "$",
    sre.AT_END_STRING: "$",
    sre.AT_BOUNDARY: "b",
    sre.AT_NON_BOUNDARY: "B",
}


class _Builder:
    """Nodes are ("eps", targets), ("at", kind, target), ("char", spans, target), ("ok",)."""

    def __init__(self):
        self.nodes: list[tuple] = [("ok",)]
        self.depth = 0

    def add(self, node: tuple) -> int:
        if len(self.nodes) >= MAX_NODES:
            raise PatternError("too complex: use fewer or smaller {n,m} repeats")
        self.nodes.append(node)
        return len(self.nodes) - 1

    def seq(self, items, nxt: int, icase: bool) -> int:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise PatternError("nested too deeply")
        for op, arg in reversed(list(items)):
            nxt = self.one(op, arg, nxt, icase)
        self.depth -= 1
        return nxt

    def one(self, op, arg, nxt: int, icase: bool) -> int:
        if op is sre.LITERAL or op is sre.NOT_LITERAL:
            spans = ((arg, arg),)
            if icase:
                spans = _fold(spans)
            return self.add(("char", _invert(spans) if op is sre.NOT_LITERAL else spans, nxt))
        if op is sre.ANY:
            return self.add(("char", ((0, _TOP),), nxt))
        if op is sre.IN:
            return self.add(("char", _class_spans(arg, icase), nxt))
        if op is sre.BRANCH:
            return self.add(("eps", tuple(self.seq(p, nxt, icase) for p in arg[1])))
        if op is sre.SUBPATTERN:
            _, on, off, body = arg
            return self.seq(body, nxt, (icase or bool(on & re.I)) and not off & re.I)
        if op is sre.MAX_REPEAT or op is sre.MIN_REPEAT:
            return self.repeat(*arg, nxt, icase)
        if op is sre.AT and arg in _ANCHORS:
            return self.add(("at", _ANCHORS[arg], nxt))
        name = {
            sre.GROUPREF: "backreferences",
            sre.ASSERT: "lookahead and lookbehind",
            sre.ASSERT_NOT: "lookahead and lookbehind",
        }.get(op, str(op).lower().replace("_", " "))
        raise PatternError(f"{name} not supported in rules")

    def repeat(self, lo, hi, body, nxt: int, icase: bool) -> int:
        cur = nxt
        if hi is sre.MAXREPEAT:
            cur = self.add(("eps", ()))
            self.nodes[cur] = ("eps", (self.seq(body, cur, icase), nxt))
        else:
            for _ in range(hi - lo):
                cur = self.add(("eps", (self.seq(body, cur, icase), nxt)))
        for _ in range(lo):
            cur = self.add(("eps", (self.seq(body, cur, icase),)))
        return cur


def _class_spans(items, icase: bool) -> tuple:
    spans: list[tuple[int, int]] = []
    negate = False
    for op, arg in items:
        if op is sre.NEGATE:
            negate = True
        elif op is sre.LITERAL:
            spans.append((arg, arg))
        elif op is sre.RANGE:
            spans.append(arg)
        elif op is sre.CATEGORY and arg in _CATEGORIES:
            spans += _CATEGORIES[arg]
        else:
            raise PatternError(f"{str(op).lower()} not supported in rules")
    folded = _fold(spans) if icase else tuple(spans)
    return _invert(folded) if negate else folded


class _Letters(dict):
    """Character code -> a letter standing for all characters the pattern treats alike."""

    def __init__(self, starts: list[int], letters: list[str]):
        super().__init__()
        self.starts, self.letters = starts, letters

    def __missing__(self, code: int) -> str:
        found = self.letters[bisect_right(self.starts, code) - 1]
        if code < 0x3000:  # remember common characters only
            self[code] = found
        return found


class LineMatcher:
    """Tells which lines contain a match of any of the patterns, in linear time."""

    def __init__(self, patterns: tuple[str, ...]):
        build = _Builder()
        starts = []
        for pattern in patterns:
            if len(pattern) > MAX_PATTERN:
                raise PatternError(f"longer than {MAX_PATTERN} characters")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    tree = _parser.parse(pattern)
                starts.append(build.seq(tree, 0, bool(tree.state.flags & re.I)))
            except (re.error, OverflowError) as exc:
                raise PatternError(f"not a valid regular expression: {exc}") from None
            except RecursionError:
                raise PatternError("nested too deeply") from None
        self._make_tables(build.nodes, frozenset(starts))

    def _make_tables(self, nodes: list[tuple], start: frozenset[int]) -> None:
        work = 0

        def closure(state: frozenset[int], prev, nxt) -> tuple[bool, list[int]]:
            """Nodes reachable without reading a character, given both neighbours."""
            nonlocal work
            todo, seen, chars = list(state), set(state), []
            boundary = (prev is True) != (nxt is True)
            while todo:
                work += 1
                if work > MAX_WORK:
                    raise PatternError("too complex: simplify it or split it up")
                node = nodes[todo.pop()]
                kind = node[0]
                if kind == "ok":
                    return True, []
                if kind == "char":
                    chars.append(node)
                    continue
                if kind == "at":
                    holds = {
                        "^": prev is _START,
                        "$": nxt is _LINE_END,
                        "b": boundary,
                        "B": not boundary,
                    }[node[1]]
                    targets = (node[2],) if holds else ()
                else:
                    targets = node[1]
                for t in targets:
                    if t not in seen:
                        seen.add(t)
                        todo.append(t)
            return False, chars

        # Cut the character range wherever some class starts or ends, then treat
        # pieces that every class agrees on as one letter.
        classes = list(dict.fromkeys([_WORD] + [n[1] for n in nodes if n[0] == "char"]))
        cuts = sorted({0} | {p for c in classes for a, b in c for p in (a, b + 1) if p <= _TOP})
        if len(cuts) * len(classes) > MAX_WORK:
            raise PatternError("too complex: too many different characters")
        groups: dict[tuple, str] = {}
        letters = []
        for cut in cuts:
            signature = tuple(any(a <= cut <= b for a, b in c) for c in classes)
            letters.append(groups.setdefault(signature, chr(0x100 + len(groups))))
        self._letters = _Letters(cuts, letters)
        column = {c: i for i, c in enumerate(classes)}

        first = (start, _START)
        ids = {first: 0}
        queue = [first]
        self._next: list[dict[str, int]] = []
        self._at_end: list[bool] = []
        for state, prev in queue:  # grows while we go
            row: dict[str, int] = {}
            ahead = {w: closure(state, prev, w) for w in (True, False)}
            for signature, letter in groups.items():
                word = signature[0]
                matched, chars = ahead[word]
                if matched:
                    row[letter] = _MATCH
                    continue
                work += len(chars)
                target = (start | {n[2] for n in chars if signature[column[n[1]]]}, word)
                if target not in ids:
                    if len(ids) >= MAX_STATES:
                        raise PatternError("too complex: simplify it or split it up")
                    ids[target] = len(ids)
                    queue.append(target)
                row[letter] = ids[target]
            self._next.append(row)
            self._at_end.append(closure(state, prev, _LINE_END)[0])

    def search(self, line: str) -> bool:
        table = self._next
        state = 0
        for letter in line.translate(self._letters):
            state = table[state][letter]
            if state < 0:
                return True
        return self._at_end[state]


@functools.lru_cache(maxsize=256)
def matchers(patterns: tuple[str, ...]) -> tuple[LineMatcher, ...]:
    """One automaton for all patterns, or one each if together they're too large."""
    if not patterns:
        return ()
    try:
        return (LineMatcher(patterns),)
    except PatternError:
        if len(patterns) == 1:
            raise
        return tuple(LineMatcher((p,)) for p in patterns)
