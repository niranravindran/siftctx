"""Keep/drop rules from config.toml, and the matcher that keeps them fast."""

import json
import random
import re
import time

import pytest

from siftctx import config, rules
from siftctx.cli import main
from siftctx.linematch import LineMatcher, PatternError
from siftctx.pipeline import Settings, compress
from siftctx.store import Store


def _msgs(text, tool="Bash", command="terraform plan", question="Is it safe?"):
    fn = {"name": tool, "arguments": json.dumps({"command": command})}
    return [
        {"role": "user", "content": question},
        {"role": "assistant", "tool_calls": [{"id": "c", "type": "function", "function": fn}]},
        {"role": "tool", "tool_call_id": "c", "content": text},
    ]


def _output():
    lines = [f"module.m{i}: Refreshing state... [id={i}]" for i in range(300)]
    lines[100] = "note: quota is 7"
    lines[150] = "Error: Refreshing state failed for bucket"
    lines[200] = "Refreshing state of refund_total"
    return "\n".join(lines)


def _settings(*raw, **kw):
    parsed, problems = rules.parse(list(raw))
    assert not problems
    return Settings(rules=parsed, **kw)


TERRAFORM = {
    "tool": "Bash",
    "command": "terraform *",
    "keep": ["quota is"],
    "drop": ["Refreshing state"],
}


def test_keep_drop_errors_marker_and_retrieval(tmp_path):
    store = Store(tmp_path / "s.db")
    text = _output()
    res = compress(_msgs(text, question="where is refund_total"), _settings(TERRAFORM), store)
    out = res.messages[2]["content"]
    assert "quota is 7" in out  # keep
    assert "Error: Refreshing state failed" in out  # errors win over drop
    assert "Refreshing state of refund_total" in out  # and so does the request
    assert "module.m0:" not in out and "module.m299:" not in out
    dropped = sum(int(n) for n in re.findall(r"\[\.\.\. (\d+) lines? dropped by your rules", out))
    assert dropped == 297
    assert store.get(res.items[0].ref) == text


def test_keep_wins_over_drop(tmp_path):
    rule = {"keep": [r"m42\b"], "drop": ["Refreshing"]}
    out = compress(_msgs(_output()), _settings(rule), Store(tmp_path / "s.db"))
    assert "module.m42:" in out.messages[2]["content"]
    assert "module.m43:" not in out.messages[2]["content"]


def test_rules_only_apply_to_their_tool_and_command(tmp_path):
    store, settings = Store(tmp_path / "s.db"), _settings(TERRAFORM)
    plain = compress(_msgs(_output()), Settings(), store).messages
    for tool, command, applies in (
        ("Bash", "terraform", True),
        ("Bash", "cd infra && TF_LOG=1 terraform apply", True),
        ("Bash", "make plan", False),
        ("Grep", "terraform plan", False),
    ):
        out = compress(_msgs(_output(), tool, command), settings, store).messages
        assert (out[2]["content"] != plain[2]["content"]) is applies, command


@pytest.mark.parametrize("tool", ["Edit", "Write", "Read", "apply_patch", "siftctx_retrieve"])
def test_protected_tools_are_never_affected(tmp_path, tool):
    settings = _settings({"drop": [".*"]})
    msgs = _msgs(_output(), tool)
    assert compress(msgs, settings, Store(tmp_path / "s.db")).messages == msgs


def test_rules_never_touch_edits_in_aggressive_mode(tmp_path):
    settings = _settings({"drop": [".*"]}, aggressive=True, keep_fresh=0)
    store = Store(tmp_path / "s.db")
    msgs = _msgs(_output(), "Edit")
    assert compress(msgs, settings, store).messages == msgs
    out = compress(_msgs(_output(), "Read"), settings, store).messages[2]["content"]
    assert "dropped by your rules" not in out


def test_rules_are_part_of_the_cache_key(tmp_path):
    store = Store(tmp_path / "s.db")
    first = compress(_msgs(_output()), Settings(), store).messages
    second = compress(_msgs(_output()), _settings(TERRAFORM), store).messages
    assert first != second
    assert compress(_msgs(_output()), Settings(), store).messages == first
    assert Settings().cache_key() != _settings(TERRAFORM).cache_key()
    # Same rules, other command: one text must not serve the other's result.
    assert (
        compress(_msgs(_output(), command="ls"), _settings(TERRAFORM), store).messages[2]
        == (first[2])
    )


def test_rules_in_other_formats_and_json_wrappers(tmp_path):
    findings = [f"a/m.py:{i}:1: E501 Line too long ({i + 101} > 100)" for i in range(60)]
    findings[30] = "a/m.py:31:1: E501 Line too long (999 > 100)"
    rule = {"keep": ["999"], "drop": [r"^a/m\.py:[1-9]:"]}
    store = Store(tmp_path / "s.db")
    out = compress(_msgs("\n".join(findings)), _settings(rule), store).messages[2]["content"]
    assert "| lint output" in out and findings[30] in out
    assert "[... 9 lines dropped by your rules ...]" in out
    wrapped = json.dumps({"output": _output(), "exit": 0})
    out = compress(_msgs(wrapped), _settings(TERRAFORM), store).messages[2]["content"]
    assert "dropped by your rules" in out and "quota is 7" in out


@pytest.mark.parametrize(
    "raw, message",
    [
        ({"drop": ["("]}, "not a valid regular expression"),
        ({"drop": [r"(a)\1"]}, "backreferences not supported"),
        ({"drop": ["(?=a)b"]}, "lookahead and lookbehind not supported"),
        ({"drop": ["(a|b)*a(a|b){20}"]}, "too complex"),
        ({"drop": ["a{1,5000}"]}, "too complex"),
        ({"drop": ["(|" * 124 + "a" + ")*" * 124]}, "nested too deeply"),
        ({"drop": ["a" * 501]}, "longer than 500"),
        ({"drop": [3]}, "list of regular expressions"),
        ({"tool": "Bash"}, "needs keep or drop"),
        ({"tol": "Bash", "drop": ["x"]}, "unknown key 'tol'"),
        ("x", "[[rules]]"),
    ],
)
def test_invalid_rules_are_reported_and_ignored(raw, message, caplog):
    parsed, problems = rules.parse([raw, {"drop": ["ok"]}])
    assert len(parsed) == 1 and parsed[0].drop == ("ok",)
    assert (
        len(problems) == 1 and problems[0].startswith("rule 1 ignored") and message in problems[0]
    )
    settings = Settings.from_config(config.Config(rules=[raw]))
    assert settings.rules == () and "rule 1 ignored" in caplog.text


def test_catastrophic_patterns_run_in_linear_time():
    text = "a" * 200_000 + "!"
    for pattern in ("(a+)+$", "(a|a)*b$", "(a|aa)+$", "(.*a){8}$", r"(\w+\s?)*b$"):
        try:
            matcher = LineMatcher((pattern,))
        except PatternError:
            continue  # refused up front is fine too
        started = time.perf_counter()
        assert not matcher.search(text)
        assert time.perf_counter() - started < 2, pattern


def test_refusing_a_pattern_is_quick():
    for pattern in (
        "(a|b)*a(a|b){20}",
        "(((a{9}){9}){9}){9}",
        "(.*x.*y.*z){9}",
        r"(\w{1,40}\s){1,20}",
    ):
        started = time.perf_counter()
        try:
            LineMatcher((pattern,))
        except PatternError:
            pass
        assert time.perf_counter() - started < 3, pattern


def test_matcher_agrees_with_re():
    atoms = [
        "a",
        "b",
        "_",
        " ",
        ".",
        "[ab]",
        "[^a]",
        r"\w",
        r"\W",
        r"\d",
        r"\s",
        r"\b",
        r"\B",
        "^",
        "$",
    ]
    r = random.Random(1)

    def pattern(depth):
        kind = r.randrange(5) if depth else 0
        if kind < 2:
            return "".join(r.choice(atoms) for _ in range(r.randint(1, 3)))
        if kind == 2:
            return f"(?:{pattern(depth - 1)}|{pattern(depth - 1)})"
        if kind == 3:
            return f"(?:{pattern(depth - 1)})" + r.choice(["*", "+", "?", "{2}", "{1,3}", "*?"])
        return pattern(depth - 1) + pattern(depth - 1)

    checked = 0
    for n in range(1500):
        flags = "(?i)" if n % 3 == 0 else ""
        source = flags + pattern(3)
        try:
            matcher = LineMatcher((source,))
        except PatternError:
            continue
        for _ in range(12):
            line = "".join(r.choice("aAbB_ 1.\t") for _ in range(r.randint(0, 8)))
            if not line and r"\B" in source:
                continue  # Python 3.14 changed this case; ours is the same on every version
            expected = re.search(source, line, re.ASCII) is not None
            assert matcher.search(line) == expected, (source, line)
            checked += 1
    assert checked > 10_000


def test_non_ascii_text():
    assert LineMatcher(("café|日本",)).search("un café")
    assert LineMatcher(("[^a]$",)).search("a\U0001f600")
    assert not LineMatcher((r"^\w+$",)).search("é")  # documented: ASCII classes


def test_config_file_and_saving_keep_rules(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[[rules]]\ntool = "Bash"\ndrop = ["^\\\\s*$", "a\\"b"]\n\n[[rules]]\nkeep = ["x"]\n'
    )
    before = config.load(path).rules
    config.save({"steering": {"concise": True}}, path)
    after = config.load(path)
    assert after.rules == before and len(before) == 2 and after.steering["concise"]
    assert len(Settings.from_config(after).rules) == 2


def test_doctor_reports_bad_rules():
    from siftctx import doctor

    config.config_path().parent.mkdir(parents=True, exist_ok=True)
    config.config_path().write_text('[[rules]]\ndrop = ["("]\n')
    details = [c.detail for c in doctor.run_checks(network=False) if c.name == "Config"]
    assert any("rule 1 ignored" in d for d in details)


def test_rules_test_command(tmp_path, capsys):
    path = config.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '[[rules]]\ncommand = "terraform *"\ndrop = ["Refreshing"]\n\n[[rules]]\ndrop = ["("]\n'
    )
    saved = tmp_path / "out.txt"
    saved.write_text(_output())
    assert main(["rules", "test", str(saved), "--command", "terraform plan"]) == 1
    out = capsys.readouterr()
    assert "dropped by your rules" in out.out
    assert "rule 2 ignored" in out.err and "1 of 1 valid rules apply" in out.err
    path.write_text('[[rules]]\ndrop = ["Refreshing"]\n')
    assert main(["rules", "test", str(saved), "--tool", "Edit"]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == _output() and "never compressed" in out.err
    assert main(["rules", "test", str(tmp_path / "missing")]) == 1


def test_rules_test_command_ignores_protect_recent(tmp_path, capsys):
    config.config_path().write_text(
        '[compression]\nprotect_recent = 2\n[[rules]]\ndrop = ["^noise"]\n', encoding="utf-8"
    )
    sample = tmp_path / "out.txt"
    sample.write_text("\n".join(f"noise {i} {i * 7919}" for i in range(400)), encoding="utf-8")
    assert main(["rules", "test", str(sample)]) == 0
    assert "Sent unchanged" not in capsys.readouterr().err


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig", "utf-8"])
@pytest.mark.parametrize("piped", [False, True])
def test_rules_test_command_on_windows(tmp_path, encoding, piped):
    """Files saved by PowerShell, and output piped through a Windows code page."""
    import os
    import subprocess
    import sys

    config.config_path().write_text('[[rules]]\ndrop = ["^noise"]\n', encoding="utf-8")
    lines = ["plan \u2192 \u6771\u4eac"] + [f"noise {i} {i * 7919}" for i in range(400)]
    sample = tmp_path / "out.txt"
    sample.write_bytes("\r\n".join(lines).encode(encoding))
    done = subprocess.run(
        [sys.executable, "-m", "siftctx.cli", "rules", "test", "-" if piped else str(sample)],
        input=sample.read_bytes() if piped else b"",
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"},
    )
    assert done.returncode == 0, done.stderr.decode("cp1252")
    out = done.stdout.decode("cp1252")
    assert out.startswith("plan ? ??") or "\nplan ? ??" in out
    assert "noise 200 " not in out
