"""`siftctx setup`: a guided, one-time setup.

Finds the coding agents on this machine and offers, one question at a time, to:
  1. register Siftctx's tools (retrieve, search, memory) with each agent,
  2. keep the proxy running in the background,
  3. show today's savings in the menu bar or system tray, starting at login,
  4. install the Siftctx extension in VS Code, Cursor, Windsurf and similar editors,
  5. turn on concise answers and shared memories,
  6. add shell aliases so `claude`, `codex`, … always run through Siftctx.
Every change can be undone (`siftctx setup --undo`).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from siftctx import config, mcp_install, oscompat, service, tray, ui

WRAPPABLE = {
    "claude": "Claude Code",
    "codex": "Codex",
    "copilot": "Copilot CLI",
    "gemini": "Gemini CLI",
    "opencode": "OpenCode",
}
# MCP-only agents, detected by their config folder.
MCP_ONLY = {
    "cursor": ("Cursor", Path.home() / ".cursor"),
    "vscode": ("VS Code", mcp_install._vscode_user_dir()),
    "antigravity": ("Antigravity", Path.home() / ".gemini/antigravity"),
    "windsurf": ("Windsurf", Path.home() / ".codeium/windsurf"),
}

BLOCK_START = "# >>> siftctx aliases >>>"
BLOCK_END = "# <<< siftctx aliases <<<"


def detect() -> tuple[list[str], list[str]]:
    wrappable = [a for a in WRAPPABLE if shutil.which(a)]
    mcp_only = [a for a, (_, folder) in MCP_ONLY.items() if folder.exists()]
    return wrappable, mcp_only


def powershell_profiles() -> list[Path]:
    """Every installed PowerShell's profile for this user (all hosts): Windows
    PowerShell 5.1 and PowerShell 7 keep separate ones."""
    found: list[Path] = []
    for exe in ("powershell", "pwsh"):
        path = shutil.which(exe)
        if not path:
            continue
        try:
            out = (
                subprocess.run(
                    [
                        path,
                        "-NoProfile",
                        "-Command",
                        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                        " $PROFILE.CurrentUserAllHosts",
                    ],
                    capture_output=True,
                    timeout=15,
                )
                .stdout.decode("utf-8", "replace")
                .strip()
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if out and "�" not in out and Path(out) not in found:
            found.append(Path(out))
    return found


def shell_rcs() -> list[Path]:
    """Files to add shortcuts to: the shell's rc file, or PowerShell profiles on Windows."""
    if sys.platform == "win32" and not os.environ.get("SHELL"):
        return powershell_profiles()
    shell = os.path.basename(os.environ.get("SHELL", ""))
    home = Path.home()
    if shell == "zsh":
        return [home / ".zshrc"]
    if shell == "bash":
        return [home / (".bash_profile" if sys.platform == "darwin" else ".bashrc")]
    if shell == "fish":
        return [home / ".config/fish/conf.d/siftctx.fish"]
    return []


def shell_rc() -> Path | None:
    rcs = shell_rcs()
    return rcs[0] if rcs else None


def _siftctx_cmd() -> str:
    exe = shutil.which("siftctx")
    if exe and sys.platform == "win32":
        exe = exe.replace("\\", "/")  # Git Bash reads backslashes as escapes
    return shlex.quote(exe) if exe else f"{shlex.quote(sys.executable)} -m siftctx"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _dq(value: str) -> str:
    """Escape for inside double quotes in sh/bash/zsh/fish."""
    return "".join("\\" + c if c in '\\$`"' else c for c in value)


def alias_block(agents: list[str], powershell: bool = False) -> str:
    if powershell:
        # Functions take precedence over claude.exe / claude.cmd; @args passes
        # everything through. `siftctx wrap` itself still finds the real binary.
        exe = shutil.which("siftctx")
        call = f"& {_ps_quote(exe)}" if exe else f"& {_ps_quote(sys.executable)} -m siftctx"
        lines = [f"function {a} {{ {call} wrap {a} @args }}" for a in agents]
    else:
        # Double-quoted body, so a quoted path inside it stays intact.
        cmd = _siftctx_cmd()
        lines = [f'alias {a}="{_dq(f"{cmd} wrap {a}")}"' for a in agents]
    return "\n".join([BLOCK_START, *lines, BLOCK_END]) + "\n"


# Encodings a profile can be in. PowerShell 5.1 writes UTF-16 with `>` and reads a
# BOM-less .ps1 as the ANSI code page, so keep whatever a file already uses.
_BOMS = ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))


def read_rc(path: Path) -> tuple[str, str]:
    """(text, encoding) of a shell rc or PowerShell profile."""
    default = "utf-8-sig" if path.suffix == ".ps1" else "utf-8"
    if not path.exists():
        return "", default
    raw = path.read_bytes()
    for bom, enc in _BOMS:
        if raw.startswith(bom):
            return raw.decode(enc), enc
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        import locale

        enc = locale.getpreferredencoding(False)
        # surrogateescape: bytes that don't decode come back unchanged on write.
        return raw.decode(enc, "surrogateescape"), enc


def write_rc(path: Path, text: str, encoding: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding, "surrogateescape"))


def write_aliases(rc: Path, agents: list[str]) -> None:
    text, enc = read_rc(rc)
    text = remove_block(text)
    if text and not text.endswith("\n"):
        text += "\n"
    write_rc(rc, text + alias_block(agents, powershell=rc.suffix == ".ps1"), enc)
    _remember(rc)


def _state_path() -> Path:
    from siftctx.store import home_dir

    return home_dir() / "setup-shortcuts.txt"


def _remember(rc: Path) -> None:
    """Note which files got shortcuts, so undo finds them even if the shell changed."""
    known = _remembered()
    if rc not in known:
        _state_path().write_text("\n".join(str(p) for p in [*known, rc]) + "\n", encoding="utf-8")


def _remembered() -> list[Path]:
    try:
        lines = _state_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [Path(x) for x in lines if x.strip()]


def remove_aliases() -> list[Path]:
    """Remove the shortcut block from every file it was added to."""
    removed = []
    for rc in dict.fromkeys([*_remembered(), *shell_rcs()]):
        text, enc = read_rc(rc)
        if BLOCK_START in text:
            write_rc(rc, remove_block(text), enc)
            removed.append(rc)
    _state_path().unlink(missing_ok=True)
    return removed


def remove_block(text: str) -> str:
    if BLOCK_START not in text:
        return text
    head, _, rest = text.partition(BLOCK_START)
    _, _, tail = rest.partition(BLOCK_END)
    return head.rstrip("\n") + ("\n" if head.strip() else "") + tail.lstrip("\n")


def editors_to_offer() -> list[dict]:
    """Editors on this computer whose launcher can install the extension. None in CI,
    containers or plain SSH sessions, where nobody would open the editor."""
    if os.environ.get("CI") or tray._in_container():
        return []
    over_ssh = os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY")
    in_vscode = os.environ.get("TERM_PROGRAM") == "vscode" or os.environ.get("VSCODE_IPC_HOOK_CLI")
    if over_ssh and not in_vscode:
        # A plain SSH session: nobody opens an editor here. In a VS Code Remote-SSH
        # terminal, `code` installs into that remote window, which is what's wanted.
        return []
    from siftctx import editors

    try:
        found = editors.status()["editors"]
    except (editors.EditorError, OSError):
        return []
    return [e for e in found if e["can"]]


def run(yes: bool = False, port: int = 8787) -> int:
    assume = True if yes else None
    print(ui.bold("Siftctx setup") + ui.dim("  (press Enter to accept the suggestion in caps)"))
    steps = iter(range(1, 100))  # numbered as shown, so a skipped step leaves no gap

    def step(title: str) -> None:
        ui.step(f"{next(steps)}. {title}")

    wrappable, mcp_only = detect()
    step("Agents on this machine")
    for a, label in WRAPPABLE.items():
        (ui.ok if a in wrappable else ui.warn)(
            f"{label}" + ("" if a in wrappable else ui.dim("  not installed"))
        )
    for a in mcp_only:
        ui.ok(f"{MCP_ONLY[a][0]} " + ui.dim("(tools only; Siftctx can't route its requests)"))
    if not wrappable and not mcp_only:
        ui.warn("No supported agents found. Install one, then run `siftctx setup` again.")

    targets = wrappable + mcp_only
    if targets:
        step("Give agents Siftctx's tools")
        print(ui.dim("   Lets them fetch compressed-away output and share memory between agents."))
        if ui.ask("Register the tools with every agent found?", True, assume):
            for a in targets:
                try:
                    msg = mcp_install.install(a)
                    ui.ok(msg)
                except SystemExit as exc:
                    ui.warn(f"{a}: {exc}")

    step("Always on (terminal and IDE)")
    routable = [a for a in ("claude", "codex") if a in wrappable]
    print(ui.dim("   Runs Siftctx in the background and points your agents' own settings at it,"))
    print(
        ui.dim("   so the VS Code / JetBrains extensions and plain `claude` / `codex` use it too.")
    )
    print(ui.dim("   Without this, only sessions started with `siftctx wrap` are compressed."))
    always_on = False
    if routable and ui.ask(f"Connect {', '.join(routable)} permanently?", True, assume):
        from siftctx import connect

        try:
            for msg in connect.connect(routable, port):
                ui.ok(msg)
            always_on = True
        except SystemExit as exc:
            ui.warn(str(exc))
    elif not routable and ui.ask("Install the background service?", False, False if yes else None):
        try:
            ui.ok(service.install(port))
        except SystemExit as exc:
            ui.warn(str(exc))

    if tray.desktop_session():
        where = "menu bar" if sys.platform == "darwin" else "system tray"
        step(f"Savings in the {where}")
        print(ui.dim(f"   An icon in the {where} with today's tokens saved, starting at login."))
        if ui.ask(f"Show it in the {where}?", True, assume):
            try:
                ui.ok(tray.install_login_item(port))
            except (SystemExit, OSError, subprocess.SubprocessError) as exc:
                ui.warn(f"Couldn't set up the tray icon: {exc}")
                print(ui.dim("   Try again later with `siftctx tray --install`."))

    found = editors_to_offer()
    if found:
        step("Editor extension")
        names = ", ".join(e["label"] for e in found)
        print(ui.dim("   A Siftctx panel in your editor: savings, a setup checklist and help."))
        todo = [e for e in found if e["state"] != "on"]
        if not todo:
            ui.ok(f"Already installed in {names}")
        elif ui.ask(f"Install it in {', '.join(e['label'] for e in todo)}?", True, assume):
            from siftctx import editors

            for e in todo:
                try:
                    ui.ok(editors.install(e["key"]))
                except editors.EditorError as exc:
                    ui.warn(f"{e['label']}: {exc}")
                    print(ui.dim("   Try again later: dashboard, Settings > Editor extension."))
                    continue
                try:
                    _remember_editor(e["key"])
                except OSError as exc:  # read-only data folder, full disk
                    ui.warn(f"Couldn't note the install for `siftctx setup --undo`: {exc}")

    step("Preferences")
    updates: dict[str, dict] = {"steering": {}}
    updates["steering"]["concise"] = ui.ask(
        "Ask agents for shorter answers (saves output tokens)?", False, False if yes else None
    )
    updates["steering"]["inject_memories"] = ui.ask(
        "Give agents your saved memories automatically?", False, False if yes else None
    )
    path = config.save(updates)
    ui.ok(f"Saved preferences to {path}")

    rcs = shell_rcs()
    if wrappable and rcs:
        step("Shortcuts")
        names = ", ".join(wrappable)
        where = " and ".join(str(r) for r in rcs)
        print(
            ui.dim(
                f"   Makes `{wrappable[0]}` mean `siftctx wrap {wrappable[0]}` in new terminals."
            )
        )
        if ui.ask(f"Add shortcuts for {names} to {where}?", False, False if yes else None):
            for rc in rcs:
                write_aliases(rc, wrappable)
            ui.ok("Added shortcuts (open a new terminal to use them; undo: siftctx setup --undo)")
            if any(rc.suffix == ".ps1" for rc in rcs):
                print(
                    ui.dim(
                        "   If PowerShell says running scripts is disabled, it isn't loading your"
                        " profile.\n   Running `Set-ExecutionPolicy -Scope CurrentUser"
                        " RemoteSigned` lets your own\n   scripts run (downloaded ones still"
                        " need a signature). That's your choice to make."
                    )
                )

    ui.step("Done")
    first = wrappable[0] if wrappable else "claude"
    if always_on:
        note = "(Siftctx is always on; open a new terminal)"
        print(f"   Start an agent:   {ui.command(first)}  {note}")
    else:
        print(f"   Start an agent:   {ui.command(f'siftctx wrap {first}')}")
    print(f"   See savings:      {ui.command('siftctx dashboard')}")
    print(f"   Check setup:      {ui.command('siftctx doctor')}")
    return 0


def _editors_state() -> Path:
    from siftctx.store import home_dir

    return home_dir() / "setup-editors.txt"


def _remember_editor(key: str) -> None:
    """Note which editors setup installed the extension in, so undo removes only those."""
    known = _remembered_editors()
    if key not in known:
        _editors_state().write_text("\n".join([*known, key]) + "\n", encoding="utf-8")


def _remembered_editors() -> list[str]:
    try:
        lines = _editors_state().read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return []
    return [x.strip() for x in lines if x.strip()]


def _remove_editor_extension() -> None:
    from siftctx import editors

    try:
        found = editors.status()["editors"]
    except (editors.EditorError, OSError):
        return
    mine = set(_remembered_editors())
    keep: list[str] = []  # setup's installs that are still there: undo can try again
    for e in found:
        if not e["installed"]:
            continue
        if e["key"] not in mine:
            cli = editors._editor(e["key"]).cli
            print(
                ui.dim(
                    f"   Left the extension in {e['label']} (setup didn't install it). Remove "
                    f"it in the editor or with `{cli} --uninstall-extension "
                    f"{editors.EXTENSION_ID}`."
                )
            )
            continue
        if not e["can"]:
            ui.warn(f"Editor extension in {e['label']}: no command-line launcher to remove it with")
            keep.append(e["key"])
            continue
        try:
            ui.ok(editors.uninstall(e["key"]))
        except editors.EditorError as exc:
            ui.warn(f"Editor extension in {e['label']}: {exc}")
            keep.append(e["key"])
    try:
        if keep:
            _editors_state().write_text("\n".join(keep) + "\n", encoding="utf-8")
        else:
            _editors_state().unlink(missing_ok=True)
    except OSError as exc:
        ui.warn(f"Couldn't update {_editors_state()}: {exc}")


def undo(keep_note: bool = True) -> int:
    from siftctx import connect

    print(ui.bold("Undoing Siftctx setup"))
    for agent in connect.AGENTS:
        try:
            for msg in connect.disconnect([agent], remove_service=False):
                if "wasn't connected" not in msg:
                    ui.ok(msg)
        except (OSError, ValueError, AttributeError) as exc:  # e.g. invalid JSON
            ui.fail(f"Couldn't change {agent}'s settings: {exc}")
    for a in mcp_install.ALL_AGENTS:
        try:
            msg = mcp_install.uninstall(a)
            if not msg.startswith("Not registered"):
                ui.ok(msg)
        except SystemExit:
            pass
    ui.ok(f"Background service: {service.uninstall()}")
    try:
        msg = tray.uninstall_login_item()
        if "wasn't" not in msg:
            ui.ok(msg)
    except (SystemExit, OSError, subprocess.SubprocessError) as exc:
        ui.warn(f"Tray icon: {exc}")
    _remove_editor_extension()
    # Windows can't uninstall the package while these have its files open.
    try:
        if oscompat.stop_mcp_servers():
            ui.ok("Stopped the Siftctx tool servers that open agents had started")
        if oscompat.wrapped_sessions():
            ui.warn("Close the agents you started with `siftctx wrap` before removing Siftctx.")
    except OSError:
        ui.warn("Close all agents before removing Siftctx: they may have its files open.")
    for rc in remove_aliases():
        ui.ok(f"Removed shortcuts from {rc}")
    if keep_note:
        print(ui.dim("Your saved memories, history and config were kept (in ~/.siftctx)."))
    return 0
