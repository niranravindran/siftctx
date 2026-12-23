"""Diffs, lint findings and status listings."""

import random
import re

from siftctx import bench
from siftctx.compressors import Limits, compress_text, query_terms
from siftctx.formats import compress_diff, compress_lint, compress_table
from siftctx.pipeline import STALE_LIMITS

NONE = frozenset()
OMITTED = re.compile(r"\[\.\.\. (\d+) changed lines omitted \(\+(\d+) -(\d+)\) \.\.\.\]")


def _make(name):
    return getattr(bench, name)(random.Random(5))


def _small_diff():
    context = [f"     keep_{i} = {i}" for i in range(12)]
    return "\n".join(
        [
            "commit 1234567",
            "",
            "    Stop refunding shipping",
            "",
            "diff --git a/a.py b/b.py",
            "similarity index 90%",
            "rename from a.py",
            "rename to b.py",
            "index 1111111..2222222 100644",
            "--- a/a.py",
            "+++ b/b.py",
            "@@ -1,14 +1,14 @@ def refund(order):",
            *context[:6],
            "--- a SQL comment that was removed",
            "+++ counter  # looks like a header, is a changed line",
            *context[6:],
            "-old",
            "+new",
            "\\ No newline at end of file",
        ]
    )


def test_every_changed_line_is_shown_or_counted():
    for limits in (Limits(), STALE_LIMITS):
        text = _make("_git_diff")
        out = compress_diff(text, NONE, limits)
        body = [ln for ln in text.split("\n") if not ln.startswith(("---", "+++"))]
        changed = [ln for ln in body if ln[:1] in "+-"]
        shown = [ln for ln in out.split("\n") if ln[:1] in ("+", "-")]
        gaps = [tuple(map(int, g)) for g in OMITTED.findall(out)]
        assert gaps and all(total == plus + minus for total, plus, minus in gaps)
        assert len(shown) + sum(g[0] for g in gaps) == len(changed)
        assert set(shown) <= set(changed)
        for line in text.split("\n"):
            if line.startswith("diff --git"):
                assert line in out


def test_small_diff_keeps_all_changes_renames_and_the_message():
    out, kind = compress_text(_small_diff(), NONE)
    assert kind == "diff"
    for line in (
        "    Stop refunding shipping",
        "rename from a.py",
        "@@ -1,14 +1,14 @@ def refund(order):",
        "--- a SQL comment that was removed",
        "+++ counter  # looks like a header, is a changed line",
        "-old",
        "+new",
    ):
        assert line in out.split("\n")
    assert "keep_3" not in out and "[6 unchanged lines]" in out
    assert "changed lines omitted" not in out
    assert "can't be applied as a patch" in out


def test_diff_keeps_errors_and_asked_for_lines_past_the_budget():
    lines = [f"+value_{i} = {i}" for i in range(900)]
    lines[500] = "+raise ValueError('bad sku')"
    lines[600] = "+shipping_fee = 7"
    text = "\n".join(["--- a/x.py", "+++ b/x.py", "@@ -0,0 +1,900 @@", *lines])
    out = compress_diff(text, query_terms("where is shipping_fee set"))
    assert lines[500] in out and lines[600] in out and lines[450] not in out


def test_text_that_only_mentions_a_hunk_is_not_a_diff():
    text = "\n".join(["@@ -1,2 +1,2 @@", "-a", "+b"] + [f"plain line {i}" for i in range(50)])
    assert compress_diff(text, NONE) is None


def test_lint_keeps_every_rule_and_place():
    text = _make("_ruff_check")
    out, kind = compress_text(text, NONE)
    assert kind == "lint"
    assert "F821 Undefined name `refund_totl`" in out
    assert "Found 320 errors." in out
    assert set(re.findall(r"\b[EFU][P\d]\d+\b", text)) <= set(re.findall(r"\b[EFU][P\d]\d+\b", out))
    assert set(re.findall(r"mod_\d+\.py:\d+", text[:2000])) & set(
        re.findall(r"mod_\d+\.py:\d+", out)
    )


def test_lint_says_how_many_places_it_left_out():
    text = "\n".join(f"a/m_{i}.py:{i}:1: E501 Line too long (120 > 100)" for i in range(300))
    out = compress_lint(text, NONE)
    more = int(re.search(r"\[\.\.\. (\d+) more omitted", out)[1])
    assert "E501 (300):" in out
    assert out.count("Line too long") + len(re.findall(r"m_\d+\.py:\d+(?!:)", out)) + more == 300


def test_compiler_errors_are_each_shown():
    lines = [
        f"src/f{i}.ts({i},1): error TS2304: Cannot find name 'thing_{c}'."
        for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")
    ]
    out = compress_lint("\n".join(lines), NONE)
    assert all(f"'thing_{c}'" in out for c in "abcdefghijklmnopqrstuvwxyz")
    typed = [
        f'f.py:{i}: error: Name "n_{c}" is not defined  [name-defined]'
        for i, c in enumerate("abcdefghijklmnopqrst")
    ]
    out = compress_lint("\n".join(typed), NONE)
    assert all(f'"n_{c}"' in out for c in "abcdefghijklmnopqrst")


def test_eslint_and_ruff_long_format():
    eslint = [""]
    for f in range(30):
        eslint += [
            f"/w/src/View{f}.tsx",
            "   10:5   warning  Unexpected console statement  no-console",
        ]
        if f == 17:
            eslint.append(
                '   88:14  error    React Hook "useCart" is conditional  react-hooks/rules-of-hooks'
            )
        eslint.append("")
    out = compress_lint("\n".join(eslint + ["✖ 31 problems (1 error, 30 warnings)"]), NONE)
    assert "useCart" in out and "/w/src/View17.tsx 88:14" in out and "✖ 31 problems" in out
    full = []
    for i in range(40):
        rule = "F821 Undefined name `totl`" if i == 23 else "E501 Line too long (120 > 100)"
        full += [rule, f"  --> src/m{i}.py:{i + 1}:9", "   |", f"{i} | code_{i}()", "   | ^^^", ""]
    out = compress_lint("\n".join(full), NONE)
    assert "F821 Undefined name `totl`" in out and "src/m23.py:24:9" in out and "code_23()" in out
    assert "code_7()" not in out and "src/m7.py:8" in out


def test_grep_output_and_logs_are_not_lint():
    grep = "\n".join(f"src/m.py:{i}:    value = load({i})" for i in range(200))
    log = "\n".join(f"2026-01-01 10:00:{i % 60:02d} INFO worker {i} ok" for i in range(200))
    assert compress_lint(grep, NONE) is None and compress_lint(log, NONE) is None


def test_listing_keeps_unhealthy_rows():
    rows = [f"web    app-{i}   1/1   Running   0   {i + 1}d" for i in range(60)]
    bad = {
        20: "pay    ledger-1   1/2   Running   0   3d",
        30: "pay    billing-2   0/1   Pending   0   3d",
        35: "pay    queue-3   1/1   Running   57 (2m ago)   3d",
        40: "pay    job-4   0/1   Completed   0   3d",
    }
    for i, row in bad.items():
        rows[i] = row
    out = compress_table("\n".join(["NAMESPACE  NAME  READY  STATUS  RESTARTS  AGE", *rows]), NONE)
    assert all(bad[i] in out for i in (20, 30, 35))
    assert bad[40] not in out  # a finished job isn't a problem
    assert "of 60 rows omitted above; their status: Running ×" in out and "Completed ×1" in out


def test_docker_listing_with_empty_ports():
    out, kind = compress_text(_make("_docker_ps"), NONE)
    assert kind == "table" and "shop-billing-27" in out and "Up ×" in out


def test_listing_without_a_status_is_left_to_the_line_compressor():
    text = "\n".join(["REPOSITORY   TAG   SIZE"] + [f"img-{i}   v1   80MB" for i in range(100)])
    assert compress_table(text, NONE) is None


def test_formats_are_deterministic():
    for name in ("_git_diff", "_ruff_check", "_docker_ps", "_kubectl_pods"):
        text = _make(name)
        terms = query_terms("which order and billing items changed")
        assert compress_text(text, terms) == compress_text(text, terms)


def test_long_lines_stay_fast():
    import time

    evil = [
        "a" * 200_000,
        " 1:1 error " + "a-" * 900,
        "x:" * 100_000,
        "A " * 100_000,
        " " * 200_000,
    ]
    text = "\n".join(evil * 5 + ["STATUS  NAME"])
    started = time.perf_counter()
    for fn in (compress_diff, compress_lint, compress_table):
        fn(text, NONE)
    assert time.perf_counter() - started < 5


def _plain_diff(name, added):
    return [f"--- {name}", f"+++ {name}", f"@@ -0,0 +1,{len(added)} @@"] + ["+" + a for a in added]


def test_question_words_dont_crowd_an_error_out_of_a_diff():
    words = [f"{a}{b}" for a in "abcdefghijklmnopqr" for b in "stuvwxyzabcdefghi"]
    added = [f"    orders_{w}_{w[::-1]} = {w}()" for w in words[:300]]
    added[250] = "    raise FatalError  # error: refund lost"
    out = compress_diff(
        "\n".join(_plain_diff("a.py", added)), query_terms("what changed in orders")
    )
    assert "refund lost" in out


def test_drop_rules_dont_break_plain_diffs():
    from siftctx.rules import LineRules

    lines = []
    for n in range(4):
        added = [f"file{n} value {i}" + (" DEBUG" if i % 50 == 7 else "") for i in range(200)]
        lines += _plain_diff(f"src/DEBUG_{n}.py", added)
    out, kind = compress_text("\n".join(lines), NONE, rules=LineRules((), ("DEBUG",)))
    assert kind == "diff" and "diff of 4 files, +800 -0 lines" in out
    assert all(f"+++ src/DEBUG_{n}.py" in out for n in range(4))
    assert not re.search(r"value \d+ DEBUG", out)
    shown = len(re.findall(r"^\+file", out, re.M))
    omitted = sum(int(m[1]) for m in OMITTED.finditer(out))
    assert shown + omitted + 16 == 800 and "16 " in out.split("\n")[-1]


def _listing(header, row, bad, n=40):
    return "\n".join([header] + [bad if i == n // 2 else row.format(i=i) for i in range(n)])


def test_unhealthy_rows_without_a_status_column():
    certs = _listing(
        "NAME   READY   SECRET   AGE", "cert-{i}   True   s-{i}   5d", "pay   False   s   5d"
    )
    out = compress_table(certs, NONE)
    assert "pay   False" in out and "True ×" in out
    sets = _listing(
        "NAME   DESIRED   CURRENT   READY   AGE", "ds-{i}   5   5   5   5d", "pay   5   5   0   5d"
    )
    out = compress_table(sets, NONE)
    assert "pay   5   5   0" in out and "ready ×" in out
    unknown = _listing("NAME   READY   AGE", "x-{i}   3   5d", "pay   0   5d")
    assert compress_table(unknown, NONE) is None


def test_many_alike_unhealthy_pods_dont_hide_another():
    pod = "{}   {}   {}   0   5d"
    rows = [pod.format(f"job-{i}", "0/1", "Evicted") for i in range(90)]
    rows.append(pod.format("billing-api", "0/1", "CrashLoopBackOff"))
    rows += [pod.format(f"web-{i}", "1/1", "Running") for i in range(10)]
    out = compress_table("\n".join(["NAME   READY   STATUS   RESTARTS   AGE", *rows]), NONE)
    assert "billing-api" in out and "Evicted 0/1 ×" in out


def test_undefined_names_are_all_shown():
    names = [a + b for a in "abcde" for b in "stuvwxyz"]
    rows = [f"  {i + 1}:5  error  '{n}' is not defined  no-undef" for i, n in enumerate(names)]
    out = compress_lint("\n".join(["/app/src/a.js", *rows]), NONE)
    assert all(f"'{n}'" in out for n in names)
    ruff = "\n".join(f"a.py:{i}:1: F821 Undefined name `{n}`" for i, n in enumerate(names))
    assert all(f"`{n}`" in compress_lint(ruff, NONE) for n in names)


def test_tsc_details_stay_with_their_error():
    lines = []
    for a in "abcde":
        for b in "stuv":
            lines.append(
                f"src/{a}{b}.ts(3,5): error TS2322: Type '{a}{b}' is not assignable to type 'Y'."
            )
            lines += [f"  Property '{a}{b}Id' is missing.", f"    Deeper reason {a}{b}."]
    out = compress_lint("\n".join(lines), NONE)
    assert "\n".join(lines) in out
