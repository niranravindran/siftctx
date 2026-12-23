"""Project advisor: suggestions come from evidence, and applying never overwrites."""

import json

import pytest

from siftctx import advise, mcp_server
from siftctx.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s.db")


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "shop"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    for i in range(45):
        (root / "src" / f"m{i}.py").write_text("x = 1\n")
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    (root / "pyproject.toml").write_text('[tool.ruff]\n[project]\ndependencies = ["pytest"]\n')
    (root / "uv.lock").write_text("")
    return root


def record(store, project, commands=(), errors=(), read=(), edited=(), n=1):
    for _ in range(n):
        i = store.execute("SELECT COUNT(*) FROM sessions")[0][0]
        note = {
            "asks": ["do it"], "first_ask": "do it", "read": list(read), "edited": list(edited),
            "commands": list(commands), "command_count": len(commands), "errors": list(errors),
            "tool_calls": 3, "turns": 1, "last_answer": "done",
        }  # fmt: skip
        store.execute(
            "INSERT INTO sessions (id, project, agent, started, updated, title, note, useful,"
            " context) VALUES (?, ?, 't', ?, ?, 'x', ?, 1, '')",
            (f"s{i}", project, i, i, json.dumps(note)),
        )


def ids(result):
    return [s["id"] for s in result["suggestions"]]


def test_bare_project(root, store):
    r = advise.advise(root, store)
    assert {"add-instructions", "agent-reviewer", "hook-format"} <= set(ids(r))
    assert "add-tests" not in ids(r) and not any(i.startswith("skill-") for i in ids(r))
    draft = advise.find(r, "add-instructions")["draft"]
    assert "`uv run pytest`" in draft["content"] and "`src/`" in draft["content"]
    assert "session notes" in advise.render(r)


def test_repeated_workflow_becomes_a_skill(root, store):
    flow = ["cd /x && uv run ruff check .", "uv run pytest -q | tail -3", 'git commit -m "a b"']
    record(store, "shop", flow, n=2)
    assert "skill-check-change" not in ids(advise.advise(root, store))  # not a habit yet
    record(store, "shop", flow, n=2)
    record(store, "other", ["npm publish"], n=9)  # another project's sessions don't count
    r = advise.advise(root, store)
    s = advise.find(r, "skill-check-change")
    assert s["evidence"] == [
        "4 of the last 4 sessions ran: `uv run ruff check`, `uv run pytest`, `git commit`"
    ]
    path = advise.apply(root, s)
    text = path.read_text()
    assert path == root / ".claude/skills/check-change/SKILL.md"
    assert text.startswith("---\nname: check-change\n") and "1. Run `uv run ruff check`." in text
    assert "disable-model-invocation" not in text
    assert "skill-check-change" not in ids(advise.advise(root, store))  # now set up


def test_workflow_that_reaches_outside_is_only_started_by_the_user(root, store):
    record(store, "shop", ["uv run pytest", "git push", "gh pr create --fill"], n=3)
    s = advise.find(advise.advise(root, store), "skill-ship-change")
    assert "disable-model-invocation: true" in s["draft"]["content"]


def test_secrets_in_commands_stay_out(root, store):
    record(store, "shop", ["TOKEN=abc123 deploy --key s3cret", "uv run pytest", "git push"], n=4)
    assert not any(w in json.dumps(advise.advise(root, store)) for w in ("abc123", "s3cret"))


def test_habits(root, store):
    main = root / "src" / "m1.py"
    for i in range(3):
        record(
            store,
            "shop",
            errors=[f"ERROR: port {8000 + i} is already in use"],
            read=[str(main), "/etc/hosts", str(root / "src" / "m2.py")],
            edited=[str(root / "src" / "m2.py")],
        )
    r = advise.advise(root, store)
    assert "3 sessions" in advise.find(r, "recurring-errors")["evidence"][0]
    assert advise.find(r, "summarise-files")["evidence"] == ["`src/m1.py`: read in 3 sessions"]


def test_corrections_come_from_the_filtered_list_only(root, store, monkeypatch):
    rows = [{"text": "Use pnpm", "count": 3, "ids": [1]}, {"text": "once", "count": 1, "ids": [2]}]
    monkeypatch.setattr(advise.learn, "patterns", lambda p, s: rows, raising=False)
    s = advise.find(advise.advise(root, store), "keep-corrections")
    assert s["evidence"] == ["3x: Use pnpm"]


def test_existing_setup_is_respected(root, store):
    (root / ".claude" / "agents").mkdir(parents=True)
    (root / ".claude" / "agents" / "code-review.md").write_text("x")
    (root / ".claude" / "settings.json").write_text('{"hooks": {"PostToolUse": []}}')
    (root / ".env").write_text("A=1")
    (root / "AGENTS.md").write_text("Run `uv run pytest -q` and `ruff check`. See `src/gone.py`.\n")
    r = advise.advise(root, store)
    assert not {"agent-reviewer", "hook-format", "add-instructions", "add-commands"} & set(ids(r))
    assert advise.find(r, "fix-stale-paths")["evidence"] == ["`src/gone.py` isn't in the project"]
    env = advise.find(r, "protect-env")  # settings.json exists: shown, never edited
    assert env["draft"] is None and "Read(./.env)" in env["steps"]
    with pytest.raises(ValueError):
        advise.apply(root, env)


def test_apply_never_overwrites(root, store, tmp_path):
    s = advise.find(advise.advise(root, store), "add-instructions")
    (root / "CLAUDE.md").write_text("mine")
    with pytest.raises(ValueError, match="left unchanged"):
        advise.apply(root, s)
    assert (root / "CLAUDE.md").read_text() == "mine"
    s = advise.find(advise.advise(root, store), "add-commands")
    advise.apply(root, s)
    advise.apply(root, s)
    text = (root / "CLAUDE.md").read_text()
    assert text.startswith("mine\n\n## Checking") and text.count("## Checking") == 1


def test_apply_stays_inside_the_project(root, store, tmp_path):
    s = advise.find(advise.advise(root, store), "agent-reviewer")
    (tmp_path / "elsewhere").mkdir()
    try:
        (root / ".claude").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    except OSError:
        pytest.skip("needs symlinks")
    with pytest.raises(ValueError, match="outside"):
        advise.apply(root, s)


def test_scanning_writes_nothing_and_is_repeatable(root, store):
    before = sorted(p.as_posix() for p in root.rglob("*"))
    assert advise.advise(root, store) == advise.advise(root, store)
    assert sorted(p.as_posix() for p in root.rglob("*")) == before


def test_odd_files_do_not_break_the_scan(root, store):
    (root / "package.json").write_text('["not", "an object"]')
    (root / ".mcp.json").write_text('{"mcpServers": 3}')
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text("{broken")
    (root / "src" / "bin.py").write_bytes(b"\xff\xfe\x00")
    advise.advise(root, store)


def test_mcp_tool(root, store):
    assert "agent-reviewer" in mcp_server.advise_tool(root=str(root), store=store)
    one = mcp_server.advise_tool("agent-reviewer", root=str(root), store=store)
    assert "Creates .claude/agents/reviewer.md" in one
    assert "no suggestion" in mcp_server.advise_tool("nope", root=str(root), store=store)


def test_api_needs_the_page_token(root):
    from starlette.testclient import TestClient

    from siftctx.dashboard_api import dashboard_token
    from siftctx.proxy import build_app

    client = TestClient(build_app(), base_url="http://127.0.0.1:8787")
    url, body = "/siftctx/api/advise", {"path": str(root)}
    assert client.post(url, json=body).status_code == 403
    head = {"x-siftctx-token": dashboard_token()}
    data = client.post(url, json=body, headers=head).json()
    assert data["project"]["name"] == "shop" and data["savings"]["requests"] == 0
    assert client.post(url, json={"path": "relative"}, headers=head).status_code == 400
    assert client.post(url, json={"path": "~nobody-here/x"}, headers=head).status_code == 400
    assert client.post(url, json={"path": str(root / "gone")}, headers=head).status_code == 400


@pytest.mark.parametrize(
    ("command", "steps"),
    [
        ("cd x && uv run pytest tests -q", ["uv run pytest"]),
        ("uv run --extra dev pytest -q", ["uv run pytest"]),
        ("python -m pytest -q", ["python -m pytest"]),
        ("pytest -q 2>&1 | tail", ["pytest"]),
        ("A=1 npm run build; ls", ["npm run build"]),
        ("gh pr create --fill", ["gh pr create"]),
        ("docker compose up -d", ["docker compose up"]),
        ("git status && git commit -m 'x'", ["git commit"]),
        ('git commit -m "docs: explain; npm publish now" && git push', ["git commit", "git push"]),
        (
            'uv run pytest && git commit -m "cut off here; npm publish',
            ["uv run pytest", "git commit"],
        ),
        ("cat > x <<EOF npm publish EOF", []),
        ("uv run --index-url=https://bob:hunter2@pypi.corp/simple pytest", []),
        ("uv run --index-url https://bob:hunter2@pypi.corp/simple pytest", []),
        ("uv run --token hunter2 pytest", []),
        ("npm run --//registry.npmjs.org/:_authToken=npm_abc build", []),
        ("docker compose -f a.yml up", []),
        ("mycli hunter2", []),
        ("uv run mycli hunter2", []),
        ("mysql Passw0rd", []),
        ("./script.sh now", []),
    ],
)
def test_steps(command, steps):
    assert advise._steps(command) == steps


@pytest.mark.parametrize(
    ("steps", "guarded"),
    [
        (["uv run ruff check", "uv run pytest", "git commit"], False),
        (["npm run lint", "npm run test:unit", "npm run build"], False),
        (["uv run pytest", "git commit", "gh pr merge"], True),
        (["uv run pytest", "git commit", "terraform plan"], True),
        (["npm run lint", "npm run test", "npm run ship-it"], True),
    ],
)
def test_only_known_local_workflows_can_be_started_by_the_agent(root, store, steps, guarded):
    record(store, "shop", steps, n=3)
    (s,) = [x for x in advise.advise(root, store)["suggestions"] if x["kind"] == "skill"]
    front = s["draft"]["content"].split("---\n")[1]
    fields = dict(line.split(": ", 1) for line in front.splitlines())
    assert (fields.get("disable-model-invocation") == "true") is guarded
    # An unquoted ": " made the YAML invalid, and Claude Code then ignored every field.
    assert json.loads(fields["description"]).endswith(", ".join(steps) + ".")


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"pyproject.toml": "[tool.black]\n[tool.ruff]\n", "uv.lock": ""}, 'uv run black -q "$f"'),
        ({"pyproject.toml": "[tool.ruff]\n"}, 'ruff format --force-exclude "$f"'),
        ({"Cargo.toml": '[package]\nedition = "2021"\n'}, 'rustfmt --edition 2021 "$f"'),
        ({"Cargo.toml": "[workspace]\n"}, None),
    ],
)
def test_format_hook_matches_the_project(tmp_path, store, files, expected):
    folder = tmp_path / "p"
    folder.mkdir()
    for name, text in files.items():
        (folder / name).write_text(text)
    hooks = [s for s in advise.advise(folder, store)["suggestions"] if s["id"] == "hook-format"]
    assert bool(hooks) is (expected is not None)
    if expected:
        shell = json.loads(hooks[0]["draft"]["content"])["hooks"]["PostToolUse"][0]["hooks"][0]
        assert f") {expected};;" in shell["command"]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("src/lib.rs", "#[cfg(test)]\nmod tests {}\n"),
        ("Shop.Tests/Cart.cs", ""),
        ("Tests/ShopTests/Cart.swift", ""),
        ("app/CartTest.php", ""),
    ],
)
def test_tests_are_found_in_other_languages(tmp_path, store, path, text):
    folder = tmp_path / "p"
    (folder / path).parent.mkdir(parents=True)
    (folder / path).write_text(text)
    for i in range(5):
        (folder / f"m{i}{(folder / path).suffix}").write_text("")
    assert "add-tests" not in ids(advise.advise(folder, store))
