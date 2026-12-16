"""`siftctx setup`: a guided, one-time setup.

Finds the coding agents on this machine and offers, one question at a time, to:
  1. register Siftctx's tools (retrieve, search, memory) with each agent,
  2. keep the proxy running in the background,
  3. turn on concise answers and shared memories,
  4. add shell aliases so `claude`, `codex`, … always run through Siftctx.
Every change can be undone (`siftctx setup --undo`).
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from siftctx import config, mcp_install, service, ui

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


def powershell_profile() -> Path | None:
    """The PowerShell profile that applies to every PowerShell host for this user."""
    for exe in ("pwsh", "powershell"):
        path = shutil.which(exe)
        if not path:
            continue
        try:
            out = subprocess.run(
                [path, "-NoProfile", "-Command", "$PROFILE.CurrentUserAllHosts"],
                capture_output=True,
                text=True,
                timeout=15,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if out:
            return Path(out)
    return None


def shell_rc() -> Path | None:
    if sys.platform == "win32" and not os.environ.get("SHELL"):
        return powershell_profile()
    shell = os.path.basename(os.environ.get("SHELL", ""))
    home = Path.home()
    if shell == "zsh":
        return home / ".zshrc"
    if shell == "bash":
        return home / (".bash_profile" if sys.platform == "darwin" else ".bashrc")
    if shell == "fish":
        return home / ".config/fish/conf.d/siftctx.fish"
    return None


def _siftctx_cmd() -> str:
    exe = shutil.which("siftctx")
    return shlex.quote(exe) if exe else f"{shlex.quote(sys.executable)} -m siftctx"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def alias_block(agents: list[str], powershell: bool = False) -> str:
    if powershell:
        # Functions take precedence over claude.exe / claude.cmd; @args passes
        # everything through. `siftctx wrap` itself still finds the real binary.
        exe = shutil.which("siftctx")
        call = f"& {_ps_quote(exe)}" if exe else f"& {_ps_quote(sys.executable)} -m siftctx"
        lines = [f"function {a} {{ {call} wrap {a} @args }}" for a in agents]
    else:
        cmd = _siftctx_cmd()
        lines = [f"alias {a}='{cmd} wrap {a}'" for a in agents]
    return "\n".join([BLOCK_START, *lines, BLOCK_END]) + "\n"


def write_aliases(rc: Path, agents: list[str]) -> None:
    text = rc.read_text(encoding="utf-8-sig") if rc.exists() else ""
    text = remove_block(text)
    if text and not text.endswith("\n"):
        text += "\n"
    rc.parent.mkdir(parents=True, exist_ok=True)
    rc.write_text(text + alias_block(agents, powershell=rc.suffix == ".ps1"), encoding="utf-8")


def remove_block(text: str) -> str:
    if BLOCK_START not in text:
        return text
    head, _, rest = text.partition(BLOCK_START)
    _, _, tail = rest.partition(BLOCK_END)
    return head.rstrip("\n") + ("\n" if head.strip() else "") + tail.lstrip("\n")


def run(yes: bool = False, port: int = 8787) -> int:
    assume = True if yes else None
    print(ui.bold("Siftctx setup") + ui.dim("  (press Enter to accept the suggestion in caps)"))

    wrappable, mcp_only = detect()
    ui.step("1. Agents on this machine")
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
        ui.step("2. Give agents Siftctx's tools")
        print(ui.dim("   Lets them fetch compressed-away output and share memory between agents."))
        if ui.ask("Register the tools with every agent found?", True, assume):
            for a in targets:
                try:
                    msg = mcp_install.install(a)
                    ui.ok(msg)
                except SystemExit as exc:
                    ui.warn(f"{a}: {exc}")

    ui.step("3. Always on (terminal and IDE)")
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

    ui.step("4. Preferences")
    updates: dict[str, dict] = {"steering": {}}
    updates["steering"]["concise"] = ui.ask(
        "Ask agents for shorter answers (saves output tokens)?", False, False if yes else None
    )
    updates["steering"]["inject_memories"] = ui.ask(
        "Give agents your saved memories automatically?", False, False if yes else None
    )
    path = config.save(updates)
    ui.ok(f"Saved preferences to {path}")

    rc = shell_rc()
    if wrappable and rc:
        ui.step("5. Shortcuts")
        names = ", ".join(wrappable)
        print(
            ui.dim(
                f"   Makes `{wrappable[0]}` mean `siftctx wrap {wrappable[0]}` in new terminals."
            )
        )
        if ui.ask(f"Add aliases for {names} to {rc}?", False, False if yes else None):
            write_aliases(rc, wrappable)
            ui.ok("Added aliases (open a new terminal to use them; undo: siftctx setup --undo)")
            if rc.suffix == ".ps1":
                print(
                    ui.dim(
                        "   If PowerShell says running scripts is disabled, allow your own profile"
                        " with:\n   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned"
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


def undo() -> int:
    from siftctx import connect

    print(ui.bold("Undoing Siftctx setup"))
    for msg in connect.disconnect(remove_service=False):
        if "wasn't connected" not in msg:
            ui.ok(msg)
    for a in mcp_install.ALL_AGENTS:
        try:
            msg = mcp_install.uninstall(a)
            if not msg.startswith("Not registered"):
                ui.ok(msg)
        except SystemExit:
            pass
    ui.ok(f"Background service: {service.uninstall()}")
    rc = shell_rc()
    if rc and rc.exists() and BLOCK_START in rc.read_text():
        rc.write_text(remove_block(rc.read_text()))
        ui.ok(f"Removed aliases from {rc}")
    print(ui.dim("Your saved memories, history and config were kept (in ~/.siftctx)."))
    return 0
