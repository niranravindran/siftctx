"""Project advisor: suggest skills, agents, hooks, instructions and structure changes.

Reads the project's files and, when session notes are on, what coding sessions
in it actually did: commands run again and again, errors that keep coming back,
files every session opens. No model is called and nothing leaves the machine.

Scanning never writes. `apply` writes one suggestion's draft: it creates files
that don't exist yet, or adds a section to the end of an instructions file. It
never replaces what is already there.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import subprocess
from collections import Counter
from pathlib import Path

from siftctx import learn, sessions
from siftctx.store import Store, default_store

SHOWN = 5  # suggestions shown at a time; more than that isn't acted on
MAX_FILES = 20_000
MAX_READ_BYTES = 2_000_000
MANY_FILES = 40  # source files from which a separate review agent is worth it
LONG_INSTRUCTIONS = 200  # lines; Anthropic's guidance for CLAUDE.md
LARGE_FILE = 1200  # lines
MIN_SESSIONS = 3  # a habit, not a coincidence
SESSIONS_READ = 60

LANGUAGES = {
    ".py": "Python", ".ts": "TypeScript", ".tsx": "TypeScript", ".js": "JavaScript",
    ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".swift": "Swift", ".c": "C", ".cc": "C++",
    ".cpp": "C++", ".vue": "Vue", ".svelte": "Svelte",
}  # fmt: skip
_SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "dist", "build", "target", "vendor", "third_party",
    "__pycache__", ".next", "coverage", ".tox", ".mypy_cache", ".ruff_cache", ".pytest_cache",
}  # fmt: skip
_GENERATED = re.compile(r"\.min\.|\.generated\.|_pb2\.|\.pb\.|\.d\.ts$")
_TEST_PATH = re.compile(
    r"(^|/)([\w.-]+\.)?([Tt]ests?|__tests__|[Ss]pec)/|(^|/)test_|[._-](test|spec)\.|_test\."
    r"|[a-z0-9]Tests?\.(java|kt|cs|swift|php)$"
)
_RUST_TEST = re.compile(r"#\[(cfg\(test\)|(\w+::)?test)\]")
INSTRUCTIONS = ("CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md", "GEMINI.md")
CONFIDENCE = {"high": 3, "medium": 2, "low": 1}

# Only tools listed here become workflow steps, and only their name and action
# words are kept: arguments and options can hold passwords and tokens.
# Tools whose name says it all:
_WHOLE = frozenset(
    "pytest mypy pyright black eslint prettier tsc jest vitest rustfmt gofmt tox nox".split()
)
# Tools followed by an action, and how many words it takes (`gh pr create`: 2):
_ACTIONS = {
    **dict.fromkeys(
        "git cargo go make just npm pnpm yarn bun uv poetry ruff pre-commit gradle mvn dotnet "
        "rake terraform helm kubectl docker twine vercel fly wrangler netlify firebase "
        "alembic siftctx".split(),
        1,
    ),
    **dict.fromkeys("gh aws gcloud az".split(), 2),
}
# Prefixes that start another command, with the options that take a value.
# Any other option there drops the step: its value could be taken for a name.
_RUNNERS = {
    ("uv", "run"): ("--extra", "--group", "--with", "--python", "-p", "--package"),
    ("poetry", "run"): (),
    ("npx",): (),
    ("pnpm", "exec"): (),
    ("python", "-m"): (),
    ("python3", "-m"): (),
}
_SCRIPTS = {("npm", "run"), ("pnpm", "run"), ("yarn", "run"), ("bun", "run"), ("docker", "compose")}
_QUIET_GIT = frozenset(
    "status diff log show add branch switch checkout stash fetch rev-parse ls-files".split()
)
_NAME = re.compile(r"[a-z][a-z0-9:_-]{1,24}")
# Steps that only touch this machine. A workflow with any other step can only be
# started by the user.
_CHECK = (
    r"(test|tests|lint|format|fmt|check|typecheck|type-check|build|clippy|vet)"
    r"([:_-][a-z0-9:_-]+)?"
)
_LOCAL = re.compile(
    r"((uv run|poetry run|npx|pnpm exec|python3? -m) )?"
    rf"({'|'.join(sorted(_WHOLE))}|ruff (check|format))"
    rf"|(cargo|go|make|just|gradle|(npm|pnpm|yarn|bun)( run)?) {_CHECK}"
    r"|git commit|uv (sync|lock|build)|pre-commit run"
)


# ---------------------------------------------------------------- project files


def _list_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            timeout=15,
            check=True,
        ).stdout.decode("utf-8", "replace")
        files = [f for f in out.split("\0") if f]
    except (OSError, subprocess.SubprocessError):
        files = []
        for base, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            rel = Path(base).relative_to(root)
            files += [(rel / n).as_posix() for n in names]
            if len(files) > MAX_FILES:
                break
    keep = (f for f in files if not _SKIP_DIRS.intersection(f.split("/")[:-1]))
    return sorted(keep)[:MAX_FILES]


def _read(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > MAX_READ_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _json(path: Path) -> dict:
    try:
        data = json.loads(_read(path) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _commands(root: Path, files: set[str]) -> dict[str, str]:
    """How to test, lint and format, from the project's own manifests."""
    found: dict[str, str] = {}
    scripts = _json(root / "package.json").get("scripts")
    if isinstance(scripts, dict):
        pm = next(
            (
                name
                for lock, name in (
                    ("pnpm-lock.yaml", "pnpm"),
                    ("yarn.lock", "yarn"),
                    ("bun.lock", "bun"),
                )
                if lock in files
            ),
            "npm",
        )
        for kind in ("test", "lint", "format"):
            script = scripts.get(kind)
            if isinstance(script, str) and "no test specified" not in script:
                found[kind] = f"{pm} run {kind}"
    pyproject = _read(root / "pyproject.toml")
    if pyproject:
        run = "uv run " if "uv.lock" in files else ""
        if "pytest" in pyproject:
            found.setdefault("test", f"{run}pytest")
        if re.search(r"\bblack\b", pyproject):  # Black projects often lint with Ruff
            found.setdefault("format", f"{run}black .")
        if re.search(r"\bruff\b", pyproject):
            found.setdefault("lint", f"{run}ruff check .")
            found.setdefault("format", f"{run}ruff format .")
    if "Cargo.toml" in files:
        found.setdefault("test", "cargo test")
        found.setdefault("lint", "cargo clippy")
        found.setdefault("format", "cargo fmt")
    if "go.mod" in files:
        found.setdefault("test", "go test ./...")
        found.setdefault("lint", "go vet ./...")
        found.setdefault("format", "gofmt -w .")
    makefile = _read(root / "Makefile")
    for kind in ("test", "lint", "format"):
        if re.search(rf"^{kind}\s*:", makefile, re.MULTILINE):
            found.setdefault(kind, f"make {kind}")
    return found


def scan(root: Path) -> dict:
    """Facts about a project, from its files only."""
    listed = _list_files(root)
    files = set(listed)
    source = [f for f in listed if Path(f).suffix in LANGUAGES and not _GENERATED.search(f)]
    languages = Counter(LANGUAGES[Path(f).suffix] for f in source)
    large = []
    tests = 0
    for f in source:
        text = _read(root / f)
        lines = text.count("\n")
        # Rust keeps unit tests next to the code.
        tests += bool(_TEST_PATH.search(f) or (f.endswith(".rs") and _RUST_TEST.search(text)))
        if lines > LARGE_FILE:
            large.append({"path": f, "lines": lines})
    large.sort(key=lambda x: (-x["lines"], x["path"]))
    # Read from disk, not the git list: personal setups are often git-ignored.
    claude = root / ".claude"
    settings = [_json(claude / n) for n in ("settings.json", "settings.local.json")]
    return {
        "root": str(root),
        "name": root.name,
        "files": len(listed),
        "source_files": len(source),
        "languages": dict(sorted(languages.items(), key=lambda kv: (-kv[1], kv[0]))),
        "tests": tests,
        "ci": sorted(
            f
            for f in listed
            if f.startswith(".github/workflows/") or f in (".gitlab-ci.yml", "Jenkinsfile")
        ),
        "commands": _commands(root, files),
        "dirs": [
            d
            for d, _ in Counter(f.split("/")[0] for f in source if "/" in f).most_common(8)
            if re.fullmatch(r"[\w.-]+", d)
        ],
        "large_files": large[:5],
        "instructions": [n for n in INSTRUCTIONS if (root / n).is_file()],
        "skills": sorted(p.parent.name for p in claude.glob("skills/*/SKILL.md"))
        + sorted(p.stem for p in claude.glob("commands/*.md")),
        "agents": sorted(p.stem for p in claude.glob("agents/*.md")),
        "hooks": sorted(
            {e for s in settings if isinstance(s.get("hooks"), dict) for e in s["hooks"]}
        ),
        "mcp_servers": sorted(
            servers
            if isinstance(servers := _json(root / ".mcp.json").get("mcpServers"), dict)
            else []
        ),
    }


# ---------------------------------------------------------------- usage evidence


def _words(command: str) -> list[list[str]]:
    """The simple commands in a shell line, as words. Quoted text stays one word;
    only the first command of a pipeline is returned."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace_split = True
    lexer.commenters = ""
    out: list[list[str]] = [[]]
    taking = True
    try:
        for word in lexer:
            if word.startswith("<<"):
                break  # the rest is a document, not commands
            if set(word) <= set("();<>|&\n"):
                if word == "|" or set(word) & set("<>"):
                    taking = False  # a later stage, or a file name
                else:
                    out.append([])
                    taking = True
            elif taking:
                out[-1].append(word)
    except ValueError:
        pass  # notes cut long commands off, often inside a quote: keep what came before
    return [w for w in out if w]


def _steps(command: str) -> list[str]:
    """The meaningful steps of a shell command: `cd x && uv run pytest -q` -> `uv run pytest`."""
    out = []
    for words in _words(command):
        while words and re.fullmatch(r"\w+=.*", words[0], re.DOTALL):
            words.pop(0)
        step: list[str] = []
        runner = next((r for r in _RUNNERS if tuple(words[: len(r)]) == r), None)
        if runner:
            step, words = list(runner), words[len(runner) :]
            while len(words) > 1 and words[0] in _RUNNERS[runner]:
                words = words[2:]
        if not words or not _NAME.fullmatch(words[0]):
            continue
        tool = words.pop(0)
        step.append(tool)
        if tool in _WHOLE:
            out.append(" ".join(step))
            continue
        depth = _ACTIONS.get(tool)
        if depth is None:
            continue
        if (tool, *words[:1]) in _SCRIPTS:
            depth = 2
        action = words[:depth]
        if len(action) < depth or not all(_NAME.fullmatch(w) for w in action):
            continue
        if tool == "git" and action[0] in _QUIET_GIT:
            continue
        out.append(" ".join(step + action))
    return out


def workflow(notes: list[dict]) -> dict | None:
    """Steps that several sessions ran together, in their usual order."""
    runs = []
    for n in notes:
        steps = [s for c in n["commands"] for s in _steps(c)]
        runs.append({s: i for i, s in reversed(list(enumerate(steps)))})  # first position
    seen = Counter(s for r in runs for s in r)
    common = sorted((s for s, c in seen.items() if c >= MIN_SESSIONS), key=lambda s: (-seen[s], s))
    best: tuple[int, tuple[str, ...]] | None = None
    for combo in itertools.combinations(common[:12], 3):
        count = sum(1 for r in runs if all(s in r for s in combo))
        if count >= MIN_SESSIONS and (best is None or count > best[0]):
            best = (count, combo)
    if best is None:
        return None
    having = [r for r in runs if all(s in r for s in best[1])]
    steps = list(best[1]) + [
        s for s in common[:12] if s not in best[1] and all(s in r for r in having)
    ]
    steps.sort(key=lambda s: (sum(r[s] for r in having) / len(having), s))
    return {"steps": steps[:6], "sessions": len(having)}


def _error_key(line: str) -> str:
    line = re.sub(r"\x1b\[[0-9;]*m", "", line)
    return re.sub(r"\d+|0x[0-9a-f]+|(/[\w.-]+)+", "#", line).strip().lower()[:120]


def usage(project: str, root: Path, store: Store) -> dict:
    """What recorded sessions in this project did repeatedly."""
    rows = sessions.recent(project, SESSIONS_READ, store=store)
    notes = [r["note"] for r in rows]
    opened: Counter = Counter()
    errors: Counter = Counter()
    sample: dict[str, str] = {}
    for n in notes:
        only_read = set()
        for p in set(n["read"]) - set(n["edited"]):
            try:
                rel = Path(p).relative_to(root).as_posix() if os.path.isabs(p) else p
            except ValueError:
                continue
            if rel not in INSTRUCTIONS and (root / rel).is_file():
                only_read.add(rel)
        opened.update(only_read)
        keys = set()
        for e in n["errors"]:
            key = _error_key(e)
            if len(key) > 12:
                keys.add(key)
                sample.setdefault(key, e)
        errors.update(keys)

    def often(counter: Counter) -> list[tuple[str, int]]:
        hits = [(k, c) for k, c in counter.items() if c >= MIN_SESSIONS]
        return sorted(hits, key=lambda kc: (-kc[1], kc[0]))[:3]

    return {
        "sessions": len(notes),
        "workflow": workflow(notes),
        "opened": [{"path": p, "sessions": c} for p, c in often(opened)],
        "errors": [{"text": sample[k], "sessions": c} for k, c in often(errors)],
        "corrections": _corrections(project, store),
    }


def _corrections(project: str, store: Store) -> list[dict]:
    # Only the grouped, filtered list: raw rows include agents' own background prompts.
    patterns = getattr(learn, "patterns", None)
    rows = patterns(project, store) if patterns else []
    return [{"text": r["text"], "count": r["count"]} for r in rows if r["count"] >= 2][:5]


# ---------------------------------------------------------------- suggestions


def _suggestion(id, kind, title, why, evidence, effect, confidence, draft=None, steps="") -> dict:
    return {
        "id": id,
        "kind": kind,  # skill, agent, hook, instructions or structure
        "title": title,
        "why": why,
        "evidence": evidence,
        "effect": effect,
        "confidence": confidence,
        "draft": draft,  # {"path", "content", "mode": "create" | "append"} or None
        "steps": steps,  # what to do by hand when there is no draft
    }


def _command_lines(commands: dict[str, str]) -> str:
    return "\n".join(f"- {k.capitalize()}: `{commands[k]}`" for k in commands)


def _instructions(p: dict, root: Path) -> list[dict]:
    commands = p["commands"]
    if not p["instructions"]:
        parts = [f"# {p['name']}"]
        if commands:
            parts.append("## Commands\n\n" + _command_lines(commands))
        if p["dirs"]:
            layout = "\n".join(f"- `{d}/`: (describe)" for d in p["dirs"])
            parts.append("## Layout\n\n" + layout)
        parts.append("## Rules\n\n- (add rules the agent can't work out from the code)")
        return [
            _suggestion(
                "add-instructions",
                "instructions",
                "Add a CLAUDE.md",
                "Agents start each session without knowing how to build, test or find things here.",
                ["No CLAUDE.md, AGENTS.md or GEMINI.md in this project"],
                "Less searching at the start of each session.",
                "high",
                {"path": "CLAUDE.md", "content": "\n\n".join(parts) + "\n", "mode": "create"},
            )
        ]
    out = []
    main = p["instructions"][0]
    text = "\n".join(_read(root / n) for n in p["instructions"])
    missing = {k: v for k, v in commands.items() if k != "format" and not _mentions(text, v)}
    if missing:
        out.append(
            _suggestion(
                "add-commands",
                "instructions",
                f"Say how to {' and '.join(missing)} in {main}",
                "An agent that knows the command can check its own work.",
                [f"`{v}` works here but isn't in {main}" for v in missing.values()],
                "Agents check changes without being told how.",
                "high" if "test" in missing else "medium",
                {
                    "path": main,
                    "content": "## Checking your work\n\n" + _command_lines(missing) + "\n",
                    "mode": "append",
                },
            )
        )
    for name in p["instructions"]:
        lines = _read(root / name).count("\n")
        if lines > LONG_INSTRUCTIONS:
            out.append(
                _suggestion(
                    "shorten-" + _slug(name),
                    "instructions",
                    f"Shorten {name}",
                    "It is sent with every session, and long files are followed less reliably.",
                    [f"{name} has {lines} lines; the guidance is under {LONG_INSTRUCTIONS}"],
                    "Fewer tokens in every session.",
                    "medium",
                    steps="Move step-by-step procedures into skills and rules for one part of the"
                    " code into .claude/rules/, which load only when needed.",
                )
            )
    stale = _stale_paths(text, root)
    if stale:
        out.append(
            _suggestion(
                "fix-stale-paths",
                "instructions",
                "Fix paths that no longer exist in your instructions",
                "Wrong paths send agents looking for files that aren't there.",
                [f"`{s}` isn't in the project" for s in stale[:5]],
                "Fewer wasted searches.",
                "medium",
                steps="Update or remove these paths.",
            )
        )
    return out


def _mentions(text: str, command: str) -> bool:
    """Whether instructions name a command, however it is launched (`uv run pytest -q`)."""
    core = re.sub(r"^(uv run|(npm|pnpm|yarn|bun) run) ", "", command).removesuffix(" .")
    if core in ("test", "lint", "format"):  # package.json scripts
        return re.search(rf"\b(npm|pnpm|yarn|bun)( run)? {core}\b", text) is not None
    return core in text


def _stale_paths(text: str, root: Path) -> list[str]:
    found = []
    # Only paths with a folder and a file extension, written as code: anything
    # looser flags examples and generated files.
    for m in re.finditer(r"`((?:[\w.-]+/)+[\w-]+\.[a-z]{1,5})`", text):
        path = m.group(1)
        if path.startswith(("~", "http")) or path in found:
            continue
        if (root / path.split("/")[0]).is_dir() and not (root / path).exists():
            found.append(path)
    return found


def _skills(p: dict, u: dict, root: Path) -> list[dict]:
    flow = u["workflow"]
    if not flow:
        return []
    for md in itertools.chain(root.glob(".claude/skills/*/SKILL.md"), root.glob(".claude/*/*.md")):
        text = _read(md)
        if sum(s in text for s in flow["steps"]) * 3 >= len(flow["steps"]) * 2:
            return []  # already written down
    outward = not all(_LOCAL.fullmatch(s) for s in flow["steps"])
    name = "ship-change" if outward else "check-change"
    if name in p["skills"]:
        return []
    listed = "\n".join(f"{i}. Run `{s}`." for i, s in enumerate(flow["steps"], 1))
    description = f"The steps usually run together in {p['name']}: {', '.join(flow['steps'])}."
    content = (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"  # quoted: valid YAML
        + ("disable-model-invocation: true\n" if outward else "")
        + "---\n\n"
        f"{listed}\n\nStop and report the output if a step fails.\n"
    )
    return [
        _suggestion(
            "skill-" + name,
            "skill",
            f"Turn a repeated workflow into a skill (/{name})",
            "You and your agents run the same steps in many sessions.",
            [
                f"{flow['sessions']} of the last {u['sessions']} sessions ran: "
                + ", ".join(f"`{s}`" for s in flow["steps"])
            ],
            "One command instead of repeating the steps."
            + (" Only you can start it, because it changes things outside." if outward else ""),
            "high" if flow["sessions"] >= 2 * MIN_SESSIONS else "medium",
            {"path": f".claude/skills/{name}/SKILL.md", "content": content, "mode": "create"},
        )
    ]


def _agents(p: dict, u: dict) -> list[dict]:
    out = []
    names = " ".join(p["agents"]).lower()
    if p["source_files"] >= MANY_FILES and "review" not in names:
        content = (
            "---\n"
            "name: reviewer\n"
            "description: Reviews a diff before it is committed. Read-only.\n"
            "tools: Read, Grep, Glob\n"
            "---\n\n"
            "Review the change you are given. Read the surrounding code before judging it.\n"
            "Report only real problems, most serious first: wrong results, missing error\n"
            "handling, security, and missing tests. Give the file, the line and an input that\n"
            "fails. Say so if you find nothing.\n"
        )
        out.append(
            _suggestion(
                "agent-reviewer",
                "agent",
                "Add a review agent",
                "A reviewer with its own context isn't biased by having written the code.",
                [f"{p['source_files']} source files and no review agent"],
                "Catches mistakes before you commit. Each review uses extra tokens.",
                "medium",
                {"path": ".claude/agents/reviewer.md", "content": content, "mode": "create"},
            )
        )
    test = p["commands"].get("test")
    ran = sum("test" in s for s in (u["workflow"] or {}).get("steps", []))
    if test and ran and not re.search(r"qa|test|verif", names):
        checks = "\n".join(f"- `{c}`" for k, c in p["commands"].items() if k != "format")
        content = (
            "---\n"
            "name: qa\n"
            "description: Runs the project's checks after a change and reports failures.\n"
            "tools: Read, Grep, Glob, Bash\n"
            "---\n\n"
            f"Run these from the project root:\n\n{checks}\n\n"
            "Report pass or fail for each, with the exact error lines. Don't change any files.\n"
        )
        out.append(
            _suggestion(
                "agent-qa",
                "agent",
                "Add an agent that runs the checks",
                "Long test output stays out of your main conversation.",
                [f"Tests are part of the steps {u['workflow']['sessions']} sessions repeated"],
                "A shorter main conversation. Each run uses extra tokens.",
                "medium",
                {"path": ".claude/agents/qa.md", "content": content, "mode": "create"},
            )
        )
    return out


def _format_hook(fmt: str, root: Path) -> tuple[str, str, str] | None:
    """(formatter, file pattern, command for "$f") for a project's format command."""
    run = "uv run " if fmt.startswith("uv run ") else ""
    if "ruff format" in fmt:
        return "ruff format", "*.py", f'{run}ruff format --force-exclude "$f"'
    if "black" in fmt:
        return "black", "*.py", f'{run}black -q "$f"'
    if "gofmt" in fmt:
        return "gofmt", "*.go", 'gofmt -w "$f"'
    if "cargo fmt" in fmt:
        # On its own rustfmt assumes the 2015 edition, which can't parse newer code.
        edition = re.search(r'^edition\s*=\s*"(\d{4})"', _read(root / "Cargo.toml"), re.MULTILINE)
        if edition:
            return "rustfmt", "*.rs", f'rustfmt --edition {edition[1]} "$f"'
    return None


def _hooks(p: dict, root: Path) -> list[dict]:
    out = []
    fmt = p["commands"].get("format", "")
    hook = _format_hook(fmt, root)
    if hook and "PostToolUse" not in p["hooks"]:
        shell = (
            "jq -r '.tool_input.file_path // empty' | "
            f'{{ read -r f; case "$f" in {hook[1]}) {hook[2]};; esac; }}'
        )
        data = {
            "hooks": {
                "PostToolUse": [
                    {
                        "matcher": "Edit|Write",
                        "hooks": [{"type": "command", "command": shell}],
                    }
                ]
            }
        }
        out.append(
            _settings_suggestion(
                "hook-format",
                f"Format files after each edit with {hook[0]}",
                "A hook runs every time; an instruction is only usually followed.",
                [f"`{fmt}` is set up here and no hook runs after edits"],
                "No separate formatting step. Runs a command on your machine after each edit;"
                " needs jq and a Unix shell.",
                data,
                root,
            )
        )
    if (root / ".env").is_file():
        texts = [_read(root / ".claude" / n) for n in ("settings.json", "settings.local.json")]
        if not any(".env" in t for t in texts):
            out.append(
                _settings_suggestion(
                    "protect-env",
                    "Stop agents from reading .env",
                    "A rule in settings is enforced; an instruction isn't.",
                    ["There is a .env file and no rule about it in .claude/settings.json"],
                    "Secrets in .env aren't opened by the Read tool. Shell commands need"
                    " their own rules.",
                    {"permissions": {"deny": ["Read(./.env)", "Read(./.env.*)"]}},
                    root,
                )
            )
    return out


def _settings_suggestion(id, title, why, evidence, effect, data, root: Path) -> dict:
    text = json.dumps(data, indent=2) + "\n"
    path = ".claude/settings.json"
    exists = (root / path).exists()
    return _suggestion(
        id,
        "hook",
        title,
        why,
        evidence,
        effect,
        "medium",
        None if exists else {"path": path, "content": text, "mode": "create"},
        f"{path} already exists, so add this to it yourself:\n{text}" if exists else "",
    )


def _habits(p: dict, u: dict) -> list[dict]:
    out = []
    main = p["instructions"][0] if p["instructions"] else "CLAUDE.md"
    if u["corrections"]:
        times = sum(c["count"] for c in u["corrections"])
        out.append(
            _suggestion(
                "keep-corrections",
                "instructions",
                "Write down what you keep telling your agents",
                "You've given these corrections more than once.",
                [f"{c['count']}x: {c['text']}" for c in u["corrections"]],
                "You repeat yourself less.",
                "high" if times >= 6 else "medium",
                steps=f"Run `siftctx learn` to pick the ones to keep, then add them to {main}.",
            )
        )
    if u["errors"]:
        out.append(
            _suggestion(
                "recurring-errors",
                "instructions",
                "Explain errors that keep coming back",
                "Each session works out the same problem again.",
                [f"{e['sessions']} sessions: {e['text']}" for e in u["errors"]],
                "Less time and fewer tokens spent on known problems.",
                "medium",
                steps=f"Fix the cause, or add one line per error to {main} saying what to do.",
            )
        )
    if u["opened"]:
        out.append(
            _suggestion(
                "summarise-files",
                "instructions",
                "Describe the files every session opens",
                "Sessions read these files without changing them, usually to find their way.",
                [f"`{o['path']}`: read in {o['sessions']} sessions" for o in u["opened"]],
                "Fewer full file reads.",
                "low",
                steps=f"Add a line to {main} for each: what it holds and when to open it.",
            )
        )
    return out


def _structure(p: dict) -> list[dict]:
    out = []
    if p["source_files"] >= 5 and not p["tests"]:
        out.append(
            _suggestion(
                "add-tests",
                "structure",
                "Add a first test and a test command",
                "Without tests an agent can't tell whether its change works.",
                [f"{p['source_files']} source files and no test files found"],
                "Agents can check their own work.",
                "medium" if "test" in p["commands"] else "high",
                steps="Start with one test for the most used code, and a single command to run it.",
            )
        )
    if p["large_files"]:
        out.append(
            _suggestion(
                "split-large-files",
                "structure",
                "Consider splitting very large files",
                "Agents read big files in pieces and can miss related code.",
                [f"`{f['path']}`: {f['lines']:,} lines" for f in p["large_files"]],
                "Smaller reads and more reliable edits.",
                "low",
                steps="Split where the file already has clear sections. Leave it if it reads well.",
            )
        )
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def advise(root: Path | str, store: Store | None = None) -> dict:
    """Scan a project and return facts, usage evidence and ranked suggestions."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"not a folder: {root}")
    store = store or default_store()
    p = scan(root)
    u = usage(root.name, root, store)
    found = (
        _instructions(p, root)
        + _skills(p, u, root)
        + _agents(p, u)
        + _hooks(p, root)
        + _habits(p, u)
        + _structure(p)
    )
    found.sort(key=lambda s: -CONFIDENCE[s["confidence"]])  # stable: keeps the order above
    return {"project": p, "usage": u, "suggestions": found}


# ---------------------------------------------------------------- apply


def find(result: dict, id: str) -> dict:
    for s in result["suggestions"]:
        if s["id"] == id:
            return s
    raise ValueError(f"no suggestion called {id!r}")


def apply(root: Path | str, suggestion: dict) -> Path:
    """Write a suggestion's draft. Never replaces existing text."""
    draft = suggestion["draft"]
    if not draft:
        raise ValueError(f"{suggestion['id']} has no draft to write. {suggestion['steps']}".strip())
    root = Path(root).resolve()
    path = root / draft["path"]
    if not path.resolve().is_relative_to(root):  # e.g. .claude is a link to elsewhere
        raise ValueError(f"{draft['path']} is outside the project")
    if draft["mode"] == "append":
        existing = path.read_text(encoding="utf-8")
        if draft["content"] in existing:
            return path
        gap = "" if existing.endswith("\n\n") else "\n" if existing.endswith("\n") else "\n\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(gap + draft["content"])
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as fh:
            fh.write(draft["content"])
    except FileExistsError:
        raise ValueError(f"{draft['path']} already exists; it was left unchanged") from None
    return path


# ---------------------------------------------------------------- text


def render(result: dict, everything: bool = False) -> str:
    p, u, found = result["project"], result["usage"], result["suggestions"]
    langs = ", ".join(list(p["languages"])[:3]) or "no source files found"
    out = [
        f"{p['name']}: {p['source_files']} source files ({langs}), {p['tests']} test files",
        f"Set up: {len(p['instructions'])} instruction files, {len(p['skills'])} skills,"
        f" {len(p['agents'])} agents, {len(p['hooks'])} hook events,"
        f" {len(p['mcp_servers'])} MCP servers",
    ]
    if u["sessions"]:
        out.append(f"Usage: the last {u['sessions']} recorded sessions")
    else:
        out.append(
            "Usage: no recorded sessions, so suggestions come from files only."
            " Turn on session notes with `siftctx sessions on`."
        )
    if not found:
        return "\n".join([*out, "", "No suggestions."])
    shown = found if everything else found[:SHOWN]
    for s in shown:
        out += ["", f"[{s['id']}] {s['title']} ({s['kind']}, {s['confidence']} confidence)"]
        out.append(f"  Why: {s['why']}")
        out += [f"  - {e}" for e in s["evidence"]]
        out.append(f"  Effect: {s['effect']}")
    if len(found) > len(shown):
        out += ["", f"{len(found) - len(shown)} more: siftctx advise --all"]
    out += [
        "",
        "See one in full: siftctx advise --show ID",
        "Write its draft: siftctx advise --apply ID",
    ]
    return "\n".join(out)


def render_one(s: dict) -> str:
    out = [f"{s['title']} ({s['kind']}, {s['confidence']} confidence)", "", s["why"], ""]
    out += [f"- {e}" for e in s["evidence"]]
    out += ["", f"Effect: {s['effect']}"]
    if s["draft"]:
        verb = "Adds to the end of" if s["draft"]["mode"] == "append" else "Creates"
        out += ["", f"{verb} {s['draft']['path']}:", "", s["draft"]["content"].rstrip("\n")]
    if s["steps"]:
        out += ["", s["steps"]]
    return "\n".join(out)
