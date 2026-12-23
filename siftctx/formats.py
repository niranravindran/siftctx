"""Compressors for formats where keeping the head, tail and error lines isn't enough.

  * unified diffs: every file is listed and changed lines are kept first;
    unchanged context goes. Changed lines left out are counted where they were.
  * lint findings (ruff, flake8, mypy, tsc, ESLint): grouped by rule, so one
    rare finding isn't lost among hundreds of "line too long".
  * status listings (kubectl get, docker ps): unhealthy rows are kept.

Each function returns None when the text isn't its format. Like everything in
compressors.py they are deterministic.
"""

from __future__ import annotations

import re

from siftctx.compressors import (
    IMPORTANT,
    Limits,
    _is_important,
    _terms_matcher,
    compress_lines,
    matching_lines,
    template,
    templates,
)

DEFAULT_LIMITS = Limits()
MAX_LINE = 2000  # longer lines are never parsed as a finding or a table row


def compress_format(
    text: str, terms: frozenset[str], limits: Limits, drop: frozenset[int] = frozenset()
) -> tuple[str, str, int] | None:
    """(compressed, kind, lines dropped) if the text is one of the formats above.

    `drop` are line indexes the user's rules leave out. A diff needs its full text to
    be read correctly (hunk headers count lines), and keeps its file and hunk headers.
    """
    if drop and "@@ -" in text:
        marks = _parse_diff(text.split("\n"))
        in_diff = frozenset(i for i in drop if marks[i] in "+- o")
    else:
        in_diff = drop
    out = compress_diff(text, terms, limits, in_diff)
    if out is not None:
        return out, "diff", len(in_diff)
    if drop:
        text = "\n".join(ln for i, ln in enumerate(text.split("\n")) if i not in drop)
    for kind, fn in (("lint", compress_lint), ("table", compress_table)):
        out = fn(text, terms, limits)
        if out is not None:
            return out, kind, len(drop)
    return None


def _other(lines: list[str], terms: frozenset[str], limits: Limits) -> list[str]:
    """Text around the format (a commit message, a summary): kept, or shortened if long."""
    if len(lines) <= 2 * limits.head_lines:
        return lines
    return compress_lines("\n".join(lines), terms, limits).split("\n")


# ---------------------------------------------------------------- unified diffs

_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_EXTENDED = (
    "index ",
    "old mode ",
    "new mode ",
    "new file mode ",
    "deleted file mode ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
    "Binary files ",
)


def _parse_diff(lines: list[str]) -> str:
    """One letter per line: f file, x extended header, p ---/+++ of a git diff,
    h hunk, + - changed, space unchanged, o anything else."""
    n = len(lines)
    marks = ["o"] * n
    i = 0
    git = False
    while i < n:
        line = lines[i]
        hunk = _HUNK.match(line)
        if line.startswith("diff --git "):
            marks[i] = "f"
            git = True
            i += 1
            while i < n and lines[i].startswith(_EXTENDED):
                marks[i] = "x"
                i += 1
        elif line.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "):
            marks[i] = marks[i + 1] = "p" if git else "f"
            git = False
            i += 2
        elif hunk:
            marks[i] = "h"
            old, new = (int(g) if g is not None else 1 for g in hunk.groups())
            i += 1
            while i < n and (old > 0 or new > 0 or lines[i].startswith("\\")):
                sign = lines[i][:1].strip("\r") or " "  # some tools trim blank context lines
                if sign not in "+- \\":
                    break
                marks[i] = " " if sign == "\\" else sign
                old -= sign in "- "
                new -= sign in "+ "
                i += 1
        else:
            i += 1
    return "".join(marks)


def _shares(sizes: list[int], budget: int) -> list[int]:
    """Split a line budget over the files: small ones whole, the rest evenly."""
    shares = [0] * len(sizes)
    left = len(sizes)
    for i in sorted(range(len(sizes)), key=lambda i: (sizes[i], i)):
        shares[i] = min(sizes[i], budget // left)
        budget -= shares[i]
        left -= 1
    return shares


def compress_diff(
    text: str,
    terms: frozenset[str],
    limits: Limits = DEFAULT_LIMITS,
    drop: frozenset[int] = frozenset(),
) -> str | None:
    if "@@ -" not in text:
        return None
    lines = text.split("\n")
    marks = _parse_diff(lines)
    if len(lines) < 20 or marks.count("o") > len(lines) / 2 or "h" not in marks:
        return None

    changed_by_file: list[list[int]] = []
    for i, m in enumerate(marks):
        if m == "f" and marks[i - 1 : i] != "f":
            changed_by_file.append([])
        elif m in "+-":
            if not changed_by_file:
                changed_by_file.append([])
            if i not in drop:
                changed_by_file[-1].append(i)
    keep: set[int] = set()
    shares = _shares([len(c) for c in changed_by_file], limits.diff_lines)
    for changed, share in zip(changed_by_file, shares, strict=True):
        tail = share // 3
        keep.update(changed[: share - tail])
        keep.update(changed[len(changed) - tail :])
    # Errors and what the user asked about, wherever they are (also in context).
    # Errors claim the budget first: a question word can match every line.
    matched = [i for i in matching_lines(text, terms) if marks[i] in "+- " and i not in drop]
    if terms:
        matched.sort(key=lambda i: not IMPORTANT.search(lines[i]))  # stable: line order otherwise
    seen: dict[str, int] = {}
    added = 0
    for i, t in zip(matched, templates([lines[i] for i in matched]), strict=True):
        seen[t] = seen.get(t, 0) + 1
        if seen[t] <= 2 and added < limits.max_important and i not in keep:
            keep.add(i)
            added += 1

    plus, minus = marks.count("+"), marks.count("-")
    out = [
        f"[siftctx: diff of {len(changed_by_file)} files, +{plus} -{minus} lines. "
        "Unchanged lines are left out, so this can't be applied as a patch.]"
    ]
    hunk = -1  # header of the current hunk, until it is written
    gap = {"+": 0, "-": 0}  # changed lines left out since the last line written
    context: list[int] = []  # unchanged lines since the last changed one in this hunk
    loose: list[str] = []

    def flush_gap() -> None:
        if gap["+"] or gap["-"]:
            total = gap["+"] + gap["-"]
            out.append(f"[... {total} changed lines omitted (+{gap['+']} -{gap['-']}) ...]")
            gap["+"] = gap["-"] = 0

    for i, m in enumerate(marks + "f"):  # a final "f" flushes the last file
        if m != "o" and loose:
            out += _other(loose, terms, limits)
            loose = []
        if m in "fo":
            flush_gap()
            hunk, context = -1, []
            if i == len(lines):
                break
            if m == "f":
                out.append(lines[i])
            elif i not in drop:
                loose.append(lines[i])
        elif m == "x":
            if not lines[i].startswith("index "):
                out.append(lines[i])
        elif m == "h":
            hunk, context = i, []
        elif i in drop:  # counted in the note about the user's rules
            if m != " ":
                context = []
        elif i in keep:
            flush_gap()
            if hunk >= 0:
                out.append(lines[hunk])
                hunk = -1
            elif len(context) == 1:
                out.append(lines[context[0]])
            elif context:
                out.append(f"[{len(context)} unchanged lines]")
            context = []
            out.append(lines[i])
        elif m in "+-":
            gap[m] += 1
            context = []
        elif m == " ":
            context.append(i)
    return "\n".join(out)


# ---------------------------------------------------------------- lint findings

_PLACE = r"(?P<path>(?:[A-Za-z]:)?[^\s:()][^:()]*)"
# ruff --output-format concise, flake8, pylint: path:1:2: E501 message
_CONCISE = re.compile(
    _PLACE + r":(?P<line>\d+):(?:\d+:)? (?P<code>[A-Z]{1,6}\d{2,5}):? (?P<msg>\S.*)"
)
# mypy, gcc, clang: path:1: error: message  [code]
_TYPED = re.compile(
    _PLACE + r":(?P<line>\d+):(?:\d+:)? (?P<sev>error|warning): (?P<msg>\S.*?)"
    r"(?: \[(?P<code>[\w=+-]+)\])?$"
)
# tsc: path(1,2): error TS2322: message
_TSC = re.compile(_PLACE + r"\((?P<line>\d+),\d+\): (?:error|warning) (?P<code>TS\d+): (?P<msg>.+)")
# ruff's default format: "E501 message", then "  --> path:1:2" and the source.
_FULL = re.compile(r"(?P<code>[A-Z]{1,6}\d{2,5}) (?P<msg>\S.*)")
_ARROW = re.compile(r"\s*--> " + _PLACE + r":(?P<line>\d+):\d+$")
# ESLint's default format: the path on its own line, then indented findings.
_ESLINT = re.compile(r"\s+(?P<line>\d+):\d+\s+(?P<sev>error|warning)\s+(?P<msg>\S.*)")
_ESLINT_RULE = re.compile(r"(?<=\s\s)@?[\w-]+(?:/[\w-]+)*$")
_COMPILER_ERROR = re.compile(r":\d+: error: |\): error TS\d")
# Undefined names, failed imports and the like (ruff, flake8, pylint, ESLint).
_NAME_MATTERS = re.compile(r"F82\d|E9\d\d|(?:PL)?E[01]\d{3}|no-undef|import/no-unresolved")
_QUOTED = re.compile(r"`[^`]*`|'[^']*'|\"[^\"]*\"")


def _finding(line: str) -> tuple[str, str, str, str] | None:
    """(rule, message, path, line number) of a one-line finding."""
    if len(line) > MAX_LINE:
        return None
    for pattern in (_CONCISE, _TYPED, _TSC):
        m = pattern.match(line)
        if m:
            code = m["code"] or m.groupdict().get("sev", "")
            return code, m["msg"], m["path"], m["line"]
    return None


def compress_lint(text: str, terms: frozenset[str], limits: Limits = DEFAULT_LIMITS) -> str | None:
    lines = text.split("\n")
    n = len(lines)
    if n < 15:
        return None
    # rule -> [(message pattern, text shown for it, shorter text, path, line number, serious)]
    rules: dict[str, list[tuple[str, str, str, str, str, bool]]] = {}
    rest: list[str] = []
    found = covered = i = 0
    eslint_path = ""
    while i < n:
        line = lines[i].rstrip("\r")
        step = 1
        hit = _finding(line)
        shown = brief = line
        if hit and _TSC.match(line):  # indented lines below explain the error
            while i + step < n and len(more := lines[i + step].rstrip()) <= MAX_LINE:
                if not more.startswith("  "):
                    break
                step += 1
            shown = brief = "\n".join(ln.rstrip("\r") for ln in lines[i : i + step])
            hit = hit[0], "\n".join([hit[1], *shown.split("\n")[1:]]), hit[2], hit[3]
        if hit is None and len(line) <= MAX_LINE:
            arrow = _ARROW.match(lines[i + 1].rstrip("\r")[:MAX_LINE]) if i + 1 < n else None
            full = _FULL.match(line) if arrow else None
            row = _ESLINT.match(line) if eslint_path else None
            if full:
                while i + step < n and lines[i + step].strip():
                    step += 1
                hit = full["code"], full["msg"], arrow["path"], arrow["line"]
                shown = "\n".join(lines[i : i + step])
                brief = "\n".join(lines[i : i + 2])
            elif row:
                body = row["msg"].rstrip()
                rule = _ESLINT_RULE.search(body)
                hit = rule[0] if rule else row["sev"], body, eslint_path, row["line"]
                shown = brief = f"{eslint_path} {' '.join(line.split())}"
            elif line and not line[0].isspace() and i + 1 < n and _ESLINT.match(lines[i + 1]):
                eslint_path = line
                covered += 1
                i += 1
                continue
        if hit is None:
            if line.strip():
                rest.append(lines[i])
            else:
                eslint_path = ""
        else:
            code, msg, path, number = hit
            # Compiler errors and syntax errors: the names in the message matter, so
            # each different message is shown. Style findings differ only in place.
            serious = (
                bool(_COMPILER_ERROR.search(line[:MAX_LINE]))
                or bool(_NAME_MATTERS.fullmatch(code))
                or _is_important(msg)
            )
            pattern = template(msg if serious else _QUOTED.sub("'…'", msg))
            rules.setdefault(code, []).append((pattern, shown, brief, path, number, serious))
            found += 1
            covered += step
        i += step
    if found < 15 or covered < 0.6 * (covered + len(rest)):
        return None

    out = [f"[siftctx: {found} findings grouped by rule; examples in full, then other places]"]
    asked = _terms_matcher(terms) if terms else None
    asked_left = limits.max_important
    for code, items in rules.items():
        patterns: set[str] = set()
        places: dict[str, list[str]] = {}
        shown_lines: list[str] = []
        for pattern, shown, brief, path, number, serious in items:
            most = limits.max_important if serious else limits.lint_examples
            if len(items) <= 2 or (pattern not in patterns and len(patterns) < most):
                # The source excerpt of ruff's long format is shown once per rule.
                shown_lines.append(brief if patterns else shown)
                patterns.add(pattern)
            elif asked and asked_left and asked.search(shown):
                asked_left -= 1
                shown_lines.append(brief)
            else:
                places.setdefault(path, []).append(number)
        out.append(f"{code} ({len(items)}):")
        out += shown_lines
        if places:
            room = limits.max_important
            listed = []
            for path, numbers in places.items():
                if room <= 0:
                    break
                listed.append(f"{path}:{','.join(numbers[:room])}")
                room -= len(numbers[:room])
            total = sum(len(v) for v in places.values())
            more = total - (limits.max_important - room)
            out.append(
                "also at " + "; ".join(listed) + (f" [... {more} more omitted ...]" if more else "")
            )
    return "\n".join(out + _other(rest, terms, limits))


# ---------------------------------------------------------------- status listings

_HEADING = re.compile(r"[A-Z(][A-Z0-9()/%_ -]*")
_CELL = re.compile(r"\S+(?: \S+)*")
_STATUS_COLUMNS = ("STATUS", "STATE", "READY")
_HEALTHY = frozenset(
    "running completed succeeded up active bound ready available healthy deployed true".split()
)
_READY = re.compile(r"(\d+)/(\d+)$")
MANY_RESTARTS = 5
ROWS_PER_STATUS = 3  # rows each unhealthy status gets before any status gets more


def _header(line: str) -> list[tuple[str, int]]:
    """(name, position) of each column if the line is a row of capitalised headings."""
    if not line[0].isupper():
        return []
    cells = [(m[0], m.start()) for m in _CELL.finditer(line)]
    return cells if len(cells) > 1 and all(_HEADING.fullmatch(c) for c, _ in cells) else []


def _row_status(cells: dict[str, str]) -> tuple[str, bool]:
    """A row's status in a word or two ("" if it can't be told), and whether it looks unhealthy."""
    status = cells.get("STATUS") or cells.get("STATE") or ""
    ready_cell, desired = cells.get("READY", ""), cells.get("DESIRED", "")
    if ready_cell.lower() in ("true", "false", "unknown"):  # a condition: says it all
        status = ready_cell
    elif ready_cell.isdecimal() and desired.isdecimal():  # daemon sets, replica sets
        ready_cell = f"{ready_cell}/{desired}"
    word = status.split(" ")[0]
    label = word
    bad = bool(word) and word.lower() not in _HEALTHY
    if word == "Exited":  # docker: "Exited (0) 3 days ago" is a normal finish
        label = " ".join(status.split(" ")[:2])
        bad = "(0)" not in status
    elif "(unhealthy)" in status or "(Paused)" in status:
        label, bad = status[status.index("(") :], True
    ready = _READY.match(ready_cell)
    if ready and ready[1] != ready[2] and word not in ("Completed", "Succeeded"):
        bad = True
        label = f"{label} {ready[0]}".strip()
    elif ready and not label:
        label = "ready"
    restarts = cells.get("RESTARTS", "").split(" ")[0]
    if restarts.isdecimal() and int(restarts) >= MANY_RESTARTS:
        bad = True
    return label, bad


def _cells(header: list[tuple[str, int]], line: str) -> dict[str, str]:
    values = [m[0] for m in _CELL.finditer(line)]
    if len(values) == len(header):
        return {name: v for (name, _), v in zip(header, values, strict=True)}
    # An empty cell (docker's PORTS): go by the column positions instead.
    ends = [start for _, start in header[1:]] + [len(line)]
    return {name: line[start:end].strip() for (name, start), end in zip(header, ends, strict=True)}


def compress_table(text: str, terms: frozenset[str], limits: Limits = DEFAULT_LIMITS) -> str | None:
    if not any(c in text for c in _STATUS_COLUMNS):
        return None
    lines = text.split("\n")
    sections: list[tuple[int, list[tuple[str, int]], list[int]]] = []
    loose = 0
    inside = False
    for i, line in enumerate(lines):
        bare = line.rstrip()
        if not bare:
            inside = False
        elif len(bare) <= MAX_LINE and (header := _header(bare)):
            inside = any(name in _STATUS_COLUMNS for name, _ in header)
            if inside:
                sections.append((i, header, []))
            else:
                loose += 1
        elif inside and len(bare) <= MAX_LINE:
            sections[-1][2].append(i)
        else:
            loose += 1
    rows = sum(len(s[2]) for s in sections)
    if rows < 15 or loose > 0.3 * rows:
        return None

    errors = set(matching_lines(text, frozenset()))
    asked = _terms_matcher(terms) if terms else None
    keep: set[int] = set(range(len(lines)))
    notes: dict[int, str] = {}
    asked_room = limits.max_important // 3
    head, tail = max(1, limits.head_lines // 3), max(1, limits.tail_lines // 5)
    labels: dict[int, str] = {}
    first: list[int] = []  # a few unhealthy rows of each status, so many alike can't hide one
    others: list[int] = []
    for _, header, indexes in sections:
        ends = set(indexes[:head]) | set(indexes[-tail:])
        status = {i: _row_status(_cells(header, lines[i].rstrip())) for i in indexes}
        if indexes and not any(label for label, _ in status.values()):
            return None  # no status we can read, so unhealthy rows can't be told apart
        per_label: dict[str, int] = {}
        for i, (label, bad) in status.items():
            labels[i] = label or "(none)"
            if i not in ends and (bad or not label or i in errors):
                per_label[label] = per_label.get(label, 0) + 1
                (first if per_label[label] <= ROWS_PER_STATUS else others).append(i)
    unhealthy = set((first + others)[: limits.max_important])
    for _, _, indexes in sections:
        ends = set(indexes[:head]) | set(indexes[-tail:])
        omitted: dict[str, int] = {}
        for i in indexes:
            if i in ends or i in unhealthy:
                continue
            label = labels[i]
            if asked and asked_room > 0 and asked.search(lines[i]):
                asked_room -= 1
            else:
                keep.discard(i)
                omitted[label] = omitted.get(label, 0) + 1
        if omitted:
            top = sorted(omitted.items(), key=lambda kv: (-kv[1], kv[0]))
            what = ", ".join(f"{label} ×{c}" for label, c in top[:8])
            if len(top) > 8:
                what += f", other ×{sum(c for _, c in top[8:])}"
            notes[indexes[-1]] = (
                f"[... {sum(omitted.values())} of {len(indexes)} rows omitted above; "
                f"their status: {what} ...]"
            )
    out = []
    for i, line in enumerate(lines):
        if i in keep:
            out.append(line)
        if i in notes:
            out.append(notes[i])
    return "\n".join(out)
