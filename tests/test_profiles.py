"""`siftctx wrap claude|codex --profile NAME`: separate logins, switched by name."""

from __future__ import annotations

from pathlib import Path

import pytest

from siftctx import cli, wrap
from siftctx.pipeline import CompressResult
from siftctx.store import Store


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(wrap, "_require", lambda name, hint: name)
    monkeypatch.setattr(wrap, "_mcp_available", lambda: False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    return tmp_path


def test_claude_profile_uses_its_own_config_dir(home):
    _, env = wrap.claude_command(8787, [], {"profile": "work"})
    assert env["CLAUDE_CONFIG_DIR"] == str(home / ".claude-work")
    assert (home / ".claude-work").is_dir()
    assert "X-Siftctx-Profile: work" in env["ANTHROPIC_CUSTOM_HEADERS"]


def test_no_profile_keeps_the_normal_login(home):
    _, env = wrap.claude_command(8787, [], {})
    assert "CLAUDE_CONFIG_DIR" not in env
    assert "X-Siftctx-Profile" not in env["ANTHROPIC_CUSTOM_HEADERS"]
    cmd, env = wrap.codex_command(8787, [], {})
    assert "CODEX_HOME" not in env and "X-Siftctx-Profile" not in " ".join(cmd)


def test_nested_wrap_drops_inherited_siftctx_headers(home, monkeypatch):
    outer = "X-Siftctx-Project: outer\nX-Siftctx-Profile: personal\nX-Other: keep"
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", outer)
    _, env = wrap.claude_command(8787, [], {})
    headers = env["ANTHROPIC_CUSTOM_HEADERS"].splitlines()
    assert "X-Other: keep" in headers
    assert not any(h.startswith("X-Siftctx-Profile") for h in headers)
    assert sum(h.startswith("X-Siftctx-Project") for h in headers) == 1


def test_codex_profile_uses_its_own_home(home):
    cmd, env = wrap.codex_command(8787, [], {"profile": "personal"})
    assert env["CODEX_HOME"] == str(home / ".codex-personal")
    provider = next(c for c in cmd if c.startswith("model_providers.siftctx="))
    assert '"X-Siftctx-Profile"="personal"' in provider


@pytest.mark.parametrize("bad", ["../x", "a b", "-x", "x" * 33, "a/b"])
def test_bad_profile_names_are_refused(bad):
    with pytest.raises(SystemExit):
        wrap.check_profile(bad)


def test_cli_parses_profile_before_or_after_agent(monkeypatch):
    seen = {}
    monkeypatch.setattr(wrap, "wrap", lambda agent, port, extra, opts: seen.update(opts) or 0)
    cli.main(["wrap", "--account", "work", "claude"])
    assert seen["profile"] == "work"
    cli.main(["wrap", "codex", "--account=home", "--", "exec", "hi"])
    assert seen["profile"] == "home"
    with pytest.raises(SystemExit):
        cli.main(["wrap", "opencode", "--account", "work"])


def test_list_profiles(home):
    wrap.make_profile_dir("claude", "work")
    wrap.make_profile_dir("claude", "personal")
    wrap.make_profile_dir("codex", "work")
    (home / ".claude-code-router").mkdir()  # someone else's folder, not an account
    assert wrap.list_profiles() == {"claude": ["personal", "work"], "codex": ["work"]}


def test_dashboard_splits_usage_by_profile(tmp_path):
    store = Store(tmp_path / "s.db")
    r = CompressResult(messages=[], items=[], tokens_before=100, tokens_after=40)
    store.record("claude", "anthropic", "m", r, profile="work")
    store.record("claude", "anthropic", "m", r, profile="")
    store.record("claude", "anthropic", "m", r, profile="work")
    names = {g["name"]: g["count"] for g in store.dashboard(0, 3600)["by_agent"]}
    assert names == {"claude:work": 2, "claude": 1}


def test_accounts_command(home, capsys):
    cli.main(["accounts"])
    assert "No accounts yet" in capsys.readouterr().out
    wrap.make_profile_dir("claude", "work")
    cli.main(["accounts"])
    assert "work" in capsys.readouterr().out


def test_codex_flag_profile_still_reaches_codex(monkeypatch):
    """Codex's own --profile picks a config.toml section; Siftctx must not take it."""
    seen = {}
    monkeypatch.setattr(
        wrap, "wrap", lambda agent, port, extra, opts: seen.update(opts, extra=extra) or 0
    )
    cli.main(["wrap", "codex", "--profile", "o3"])
    assert seen["profile"] == "" and seen["extra"] == ["--profile", "o3"]


def test_codex_account_ignores_api_key(home, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    cmd, _ = wrap.codex_command(8787, [], {"profile": "work"})
    provider = next(c for c in cmd if c.startswith("model_providers.siftctx="))
    assert "requires_openai_auth=true" in provider and "env_key" not in provider


def test_account_name_recorded_but_not_forwarded():
    from siftctx.store import default_store
    from tests.test_features import client_for

    client, seen = client_for()
    for name in ("work", "bad name!"):
        client.post(
            "/v1/messages",
            json={"model": "c", "messages": [{"role": "user", "content": "hi"}]},
            headers={"anthropic-version": "1", "x-siftctx-profile": name},
        )
        assert "x-siftctx-profile" not in seen["headers"]
    rows = default_store().execute("SELECT profile FROM request_log ORDER BY ts")
    assert [r[0] for r in rows] == ["work", ""]


def test_statusline_check_follows_claude_config_dir(home, monkeypatch, tmp_path):
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "settings.json").write_text('{"statusLine": {}}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    assert wrap._claude_has_statusline()
