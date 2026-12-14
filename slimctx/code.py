"""Code-aware compression: keep the outline of source code, fold function bodies.

Imports, module-level code, class and function signatures, decorators and
docstrings are kept. Function bodies of 6+ lines are folded to a one-line marker,
unless the body mentions a word from the user's question (then it is kept).

Python is parsed with `ast`. Other languages (JS/TS, Go, Rust, Java, C-family…)
use a brace-matching heuristic. Line-number prefixes such as `  12\t` or
`12:` (from `cat -n`, `nl`, `grep -n`) are understood and kept in the output.
"""

from __future__ import annotations

import ast
import re

MIN_BODY_LINES = 6  # bodies shorter than this are kept as they are

_NUM_PREFIX = re.compile(r"^(\s*\d+(?:\t|: ?|→| \| |\s{2,}))")


def _strip_numbers(lines: list[str]) -> list[str]:
    """Remove line-number prefixes if (nearly) every non-empty line has one."""
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return lines
    hits = sum(1 for ln in non_empty if _NUM_PREFIX.match(ln))
    if hits / len(non_empty) < 0.9:
        return lines
    return [_NUM_PREFIX.sub("", ln, count=1) for ln in lines]


def _keep_body(body: list[str], terms: frozenset[str]) -> bool:
    # Only the user's question decides: words like "error" are everywhere in code,
    # so the log-style IMPORTANT keywords would keep almost every body.
    if not terms:
        return False
    low = "\n".join(body).lower()
    return any(t in low for t in terms)


def _python_folds(src_lines: list[str]) -> list[tuple[int, int]] | None:
    """Return (start, end) 0-based inclusive line ranges to fold, or None if not Python."""
    try:
        tree = ast.parse("\n".join(src_lines))
    except (SyntaxError, ValueError):
        return None
    folds: list[tuple[int, int]] = []

    def visit(nodes):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                body = node.body
                start = body[0].lineno - 1
                # Keep the docstring visible; fold what follows it.
                if (
                    isinstance(body[0], ast.Expr)
                    and isinstance(getattr(body[0], "value", None), ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    start = body[0].end_lineno or body[0].lineno
                end = (node.end_lineno or body[-1].lineno) - 1
                if end - start + 1 >= MIN_BODY_LINES:
                    folds.append((start, end))
                visit(node.body)  # nested functions can fold even if this one is kept
            elif isinstance(node, ast.ClassDef):
                visit(node.body)

    visit(tree.body)
    return folds


_FUNC_LINE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:(?:public|private|protected|internal|static|final|override|virtual|inline|const|"
    r"unsafe|extern)\s+)*"
    r"(?:function\b|func\b|fn\b|def\b|[\w<>\[\],.?*&:\s]+?\s+\**\w+\s*\(|\w+\s*\(|"
    r"(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)"
)
_CONTROL = re.compile(r"^\s*(?:\}\s*)?(?:if|else|for|while|switch|catch|try|do|return|match)\b")


def _brace_folds(src_lines: list[str]) -> list[tuple[int, int]]:
    folds: list[tuple[int, int]] = []
    i, n = 0, len(src_lines)
    while i < n:
        line = src_lines[i]
        if (
            line.rstrip().endswith("{")
            and _FUNC_LINE.match(line)
            and not _CONTROL.match(line)
            and not re.match(
                r"^\s*(?:class|struct|interface|enum|impl|trait|namespace|module)\b", line
            )
        ):
            depth = 0
            for j in range(i, n):
                depth += _brace_delta(src_lines[j])
                if depth <= 0 and j > i:
                    if j - i - 1 >= MIN_BODY_LINES:
                        folds.append((i + 1, j - 1))
                    i = j
                    break
            else:
                break
        i += 1
    return folds


def _brace_delta(line: str) -> int:
    # Ignore braces inside simple string literals and line comments.
    line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`', "", line)
    line = line.split("//", 1)[0]
    return line.count("{") - line.count("}")


def compress_code(text: str, terms: frozenset[str]) -> str:
    original = text.splitlines()
    plain = _strip_numbers(original)
    folds = _python_folds(plain)
    lang = "python"
    if folds is None:
        folds = _brace_folds(plain)
        lang = "braces"
    if not folds:
        return text

    out: list[str] = []
    i = 0
    folds = sorted(folds)
    fold_iter = iter(folds)
    current = next(fold_iter, None)
    while i < len(original):
        if current and i == current[0]:
            start, end = current
            body = plain[start : end + 1]
            if _keep_body(body, terms):
                # Keep this body, but let functions nested inside it fold.
                current = next(fold_iter, None)
                continue
            else:
                indent = re.match(r"\s*", next((b for b in body if b.strip()), "")).group(0)
                marker = "# " if lang == "python" else "// "
                out.append(
                    f"{indent}{marker}[slimctx: {end - start + 1} lines of body omitted "
                    f"(lines {start + 1}-{end + 1})]"
                )
                if lang == "python":
                    out.append(f"{indent}...")
            i = end + 1
            current = next(fold_iter, None)
            # Skip folds nested inside the one we just handled.
            while current and current[0] <= end:
                current = next(fold_iter, None)
            continue
        out.append(original[i])
        i += 1
    return "\n".join(out)
