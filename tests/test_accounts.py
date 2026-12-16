"""Accounts: add, share with the normal login, remove; CLI shortcut; dashboard API."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from siftctx import accounts, cli, wrap


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    main = tmp_path / ".claude"
    (main / "projects" / "-src-app").mkdir(parents=True)
    (main / "projects" / "-src-app" / "chat.jsonl").write_text("{}\n")
    (main / "CLAUDE.md").write_text("Use tabs.\n")
    (main / "settings.json").write_text("{}")
    (main / "commands").mkdir()
    return tmp_path


def test_add_and_share(home):
    accounts.create("claude", "work")
    acct = home / ".claude-work"
    state = accounts.share_state("claude", "work")
    assert state == {"instructions": "off", "settings": "off", "extras": "off", "history": "off"}

    accounts.set_share("claude", "work", "instructions", True)
    assert (acct / "CLAUDE.md").read_text() == "Use tabs.\n"
    (acct / "projects").mkdir()  # Claude makes an empty one on first start
    accounts.set_share("claude", "work", "history", True)
    assert (acct / "projects" / "-src-app" / "chat.jsonl").exists()  # --continue finds it
    accounts.set_share("claude", "work", "extras", True)  # only commands exists: shared
    state = accounts.share_state("claude", "work")
    assert state["instructions"] == state["history"] == state["extras"] == "on"
    assert state["settings"] == "on"  # shared with history (Claude prunes old chats)

    accounts.set_share("claude", "work", "history", False)
    assert not (acct / "projects").exists()
    assert (home / ".claude/projects/-src-app/chat.jsonl").exists()  # original untouched


def test_never_replaces_the_accounts_own_files(home):
    accounts.create("claude", "work")
    (home / ".claude-work" / "CLAUDE.md").write_text("mine")
    assert accounts.share_state("claude", "work")["instructions"] == "own"
    with pytest.raises(accounts.AccountError, match="already exists"):
        accounts.set_share("claude", "work", "instructions", True)
    accounts.set_share("claude", "work", "instructions", False)  # not ours: left alone
    assert (home / ".claude-work" / "CLAUDE.md").read_text() == "mine"


def test_remove_keeps_shared_originals(home):
    accounts.create("claude", "work")
    accounts.set_share("claude", "work", "history", True)
    accounts.set_share("claude", "work", "instructions", True)
    accounts.remove("claude", "work")
    assert not (home / ".claude-work").exists()
    assert (home / ".claude/projects/-src-app/chat.jsonl").exists()
    assert (home / ".claude/CLAUDE.md").exists()


def test_remove_only_folders_siftctx_made(home):
    (home / ".claude-other").mkdir()
    with pytest.raises(accounts.AccountError):
        accounts.remove("claude", "other")
    with pytest.raises(accounts.AccountError):
        accounts.create("claude", "other")
    with pytest.raises(accounts.AccountError):
        accounts.create("claude", "../x")
    assert (home / ".claude-other").exists()


def test_shortcut_command(home):
    accounts.create("claude", "work")
    assert cli._account_shortcut(["claude", "work", "--continue"]) == [
        "wrap",
        "claude",
        "--account",
        "work",
        "--continue",
    ]
    assert cli._account_shortcut(["claude", "fix the bug"]) == ["wrap", "claude", "fix the bug"]
    assert cli._account_shortcut(["codex", "work"]) == ["wrap", "codex", "work"]  # no such account
    assert cli._account_shortcut(["stats"]) == ["stats"]


def test_accounts_cli(home, capsys):
    assert cli.main(["accounts", "add", "codex", "personal"]) == 0
    assert (home / ".codex-personal" / wrap.PROFILE_MARKER).exists()
    assert "siftctx codex personal" in capsys.readouterr().out
    assert cli.main(["accounts"]) == 0
    assert "personal" in capsys.readouterr().out


def test_dashboard_api(home):
    from tests.test_ux import _auth, _client

    c = _client()
    assert (
        c.post(
            "/siftctx/api/accounts", json={"action": "add", "agent": "claude", "name": "work"}
        ).status_code
        == 403
    )
    d = c.post(
        "/siftctx/api/accounts",
        headers=_auth(),
        json={"action": "add", "agent": "claude", "name": "work"},
    ).json()
    assert d["accounts"][0]["command"] == "siftctx claude work"
    d = c.post(
        "/siftctx/api/accounts",
        headers=_auth(),
        json={"action": "share", "agent": "claude", "name": "work", "what": "history", "on": True},
    ).json()
    assert d["accounts"][0]["share"]["history"] == "on"
    r = c.post(
        "/siftctx/api/accounts",
        headers=_auth(),
        json={"action": "add", "agent": "bash", "name": "x"},
    )
    assert r.status_code == 400
    assert c.get("/siftctx/api/accounts").json()["accounts"][0]["name"] == "work"
    c.post(
        "/siftctx/api/accounts",
        headers=_auth(),
        json={"action": "remove", "agent": "claude", "name": "work"},
    )
    assert not (home / ".claude-work").exists() and os.path.exists(home / ".claude/projects")


def test_linked_account_folder_never_touches_the_real_one(home):
    """~/.claude-work -> ~/.claude (set up by hand): removing must not delete ~/.claude."""
    (home / ".claude-work").symlink_to(home / ".claude")
    with pytest.raises(SystemExit):
        wrap.make_profile_dir("claude", "work")
    (home / ".claude" / wrap.PROFILE_MARKER).touch()  # even with a marker there
    for action in (
        lambda: accounts.remove("claude", "work"),
        lambda: accounts.set_share("claude", "work", "instructions", False),
    ):
        with pytest.raises(accounts.AccountError):
            action()
    assert (home / ".claude/CLAUDE.md").exists() and (home / ".claude/settings.json").exists()


@pytest.mark.parametrize("bad", ["work/projects/..", "../.claude", "a b", ""])
def test_names_are_checked_everywhere(home, bad):
    accounts.create("claude", "work")
    for action in (
        lambda: accounts.set_share("claude", bad, "history", True),
        lambda: accounts.remove("claude", bad),
        lambda: accounts.create("claude", bad),
    ):
        with pytest.raises(accounts.AccountError):
            action()
    assert (home / ".claude/projects/-src-app/chat.jsonl").exists()


def test_history_after_first_login_is_merged_not_blocked(home):
    accounts.create("claude", "work")
    first = home / ".claude-work/projects/-src-app"
    first.mkdir(parents=True)
    (first / "first-session.jsonl").write_text("{}")  # written by the login session
    accounts.set_share("claude", "work", "history", True)
    assert (home / ".claude/projects/-src-app/first-session.jsonl").exists()
    assert (home / ".claude/projects/-src-app/chat.jsonl").exists()
    assert accounts.share_state("claude", "work")["history"] == "on"


def test_history_merge_never_overwrites(home):
    accounts.create("claude", "work")
    clash = home / ".claude-work/projects/-src-app"
    clash.mkdir(parents=True)
    (clash / "chat.jsonl").write_text("account's own")
    with pytest.raises(accounts.AccountError, match="same name"):
        accounts.set_share("claude", "work", "history", True)
    assert (home / ".claude/projects/-src-app/chat.jsonl").read_text() == "{}\n"
    assert (clash / "chat.jsonl").read_text() == "account's own"


def test_dangling_link_can_be_unshared(home):
    accounts.create("claude", "work")
    accounts.set_share("claude", "work", "instructions", True)
    (home / ".claude/CLAUDE.md").unlink()
    assert accounts.share_state("claude", "work")["instructions"] == "on"
    accounts.set_share("claude", "work", "instructions", False)
    assert not (home / ".claude-work/CLAUDE.md").is_symlink()


def test_real_file_in_account_is_never_removed_by_unshare(home):
    accounts.create("claude", "work")
    os.link(home / ".claude/CLAUDE.md", home / ".claude-work/CLAUDE.md")  # hard link, not ours
    accounts.set_share("claude", "work", "instructions", False)
    accounts.remove("claude", "work")
    assert (home / ".claude/CLAUDE.md").read_text() == "Use tabs.\n"


def test_windows_files_need_developer_mode(home, monkeypatch):
    accounts.create("claude", "work")

    def no_symlinks(self, *a, **k):
        raise OSError("privilege not held")

    monkeypatch.setattr(Path, "symlink_to", no_symlinks)
    monkeypatch.setattr(accounts.sys, "platform", "win32")
    with pytest.raises(accounts.AccountError, match="Developer Mode"):
        accounts.set_share("claude", "work", "instructions", True)
    assert not (home / ".claude-work/CLAUDE.md").exists()


def test_agents_own_commands_are_not_account_names(home):
    with pytest.raises(accounts.AccountError, match="commands"):
        accounts.create("codex", "exec")


def test_shortcut_warns_about_unknown_account(home, capsys):
    accounts.create("claude", "work")
    assert cli._account_shortcut(["claude", "Work"]) == ["wrap", "claude", "Work"]
    assert "no claude account named 'Work'" in capsys.readouterr().err


def test_gemini_and_copilot_accounts(home, monkeypatch):
    monkeypatch.setattr(wrap, "_require", lambda name, hint: name)
    monkeypatch.setattr(wrap, "_mcp_available", lambda: False)
    _, env = wrap.gemini_command(8787, [], {"profile": "work"})
    assert env["GEMINI_CLI_HOME"] == str(home / ".gemini-work")
    assert (home / ".gemini-work/.gemini").is_dir()
    _, env = wrap.copilot_command(8787, [], {"profile": "work"})
    assert env["COPILOT_HOME"] == str(home / ".copilot-work")
    (home / ".gemini").mkdir()
    (home / ".gemini/GEMINI.md").write_text("g")
    accounts.set_share("gemini", "work", "instructions", True)
    assert (home / ".gemini-work/.gemini/GEMINI.md").read_text() == "g"
    names = {a["agent"] for a in accounts.overview()["accounts"]}
    assert names == {"gemini", "copilot"}
    assert cli._account_shortcut(["gemini", "work"])[:4] == ["wrap", "gemini", "--account", "work"]


def test_dashboard_api_rejects_bad_bodies(home):
    from tests.test_ux import _auth, _client

    c = _client()
    for body in ("[]", '"x"', "not json"):
        r = c.post(
            "/siftctx/api/accounts",
            headers={**_auth(), "content-type": "application/json"},
            content=body,
        )
        assert r.status_code == 400


def test_history_needs_matching_cleanup(home):
    import json

    accounts.create("claude", "work")
    (home / ".claude/settings.json").write_text(json.dumps({"cleanupPeriodDays": 365}))
    (home / ".claude-work/settings.json").write_text("{}")  # its own, default 30 days
    with pytest.raises(accounts.AccountError, match="cleanupPeriodDays"):
        accounts.set_share("claude", "work", "history", True)
    (home / ".claude-work/settings.json").write_text(json.dumps({"cleanupPeriodDays": 365}))
    assert accounts.set_share("claude", "work", "history", True)["history"] == "on"


def test_settings_stay_shared_while_history_is(home):
    accounts.create("claude", "work")
    accounts.set_share("claude", "work", "history", True)  # shares settings too
    with pytest.raises(accounts.AccountError, match="Stop sharing history first"):
        accounts.set_share("claude", "work", "settings", False)
    accounts.set_share("claude", "work", "history", False)
    assert accounts.set_share("claude", "work", "settings", False)["settings"] == "off"


def test_failed_merge_moves_nothing(home):
    accounts.create("claude", "work")
    own = home / ".claude-work/projects/-src-app"
    own.mkdir(parents=True)
    (own / "chat.jsonl").write_text("clash")
    (own / "new.jsonl").write_text("new")
    with pytest.raises(accounts.AccountError):
        accounts.set_share("claude", "work", "history", True)
    assert (own / "new.jsonl").exists()
    assert not (home / ".claude/projects/-src-app/new.jsonl").exists()


def test_relative_and_windows_style_links_are_recognised(home, monkeypatch):
    accounts.create("claude", "work")
    target = home / ".claude-work/CLAUDE.md"
    target.symlink_to(Path("../.claude/CLAUDE.md"))
    assert accounts.share_state("claude", "work")["instructions"] == "on"
    target.unlink()
    target.symlink_to(home / ".claude/CLAUDE.md")
    real = os.readlink
    prefix = "\\\\?\\"  # what Windows can return; added once even where it already does
    monkeypatch.setattr(accounts.os, "readlink", lambda p: prefix + real(p).removeprefix(prefix))
    assert accounts._ours(target, home / ".claude/CLAUDE.md")


def test_account_api_checks_types(home):
    from tests.test_ux import _auth, _client

    c = _client()
    for body in (
        {"action": "add", "agent": "claude", "name": None},
        {"action": "add", "agent": ["claude"], "name": "x"},
        {"action": "share", "agent": "claude", "name": "x", "what": "history", "on": "false"},
    ):
        assert c.post("/siftctx/api/accounts", headers=_auth(), json=body).status_code == 400
    assert not (home / ".claude-None").exists()
