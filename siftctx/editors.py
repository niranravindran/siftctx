"""Install the Siftctx extension into VS Code and editors built on it.

The extension's files ship inside the Python package (siftctx/vscode, from
editors/vscode in the repo). This builds the .vsix from them (a zip with a
manifest; no npm needed) and installs it with the editor's own command line
(`code --install-extension`). Nothing is downloaded.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as _escape

from siftctx import oscompat

EXTENSION_ID = "siftctx.siftctx"


def escape(value: str) -> str:
    """XML text and attribute values."""
    return _escape(value, {'"': "&quot;"})


# Everything the extension needs at run time. pyproject.toml ships the same list in
# the wheel (tests/test_editors.py checks they match); tests stay out.
FILES = (
    "package.json",
    "extension.js",
    "format.js",
    "api.js",
    "views.js",
    "help.js",
    "README.md",
    "LICENSE",
    "icon.png",
    "media/activity.svg",
    "media/siftctx.woff",
    "media/install.md",
    "media/setup.md",
    "media/connect.md",
    "media/dashboard.md",
)


class EditorError(Exception):
    pass


@dataclass(frozen=True)
class Editor:
    key: str
    label: str
    cli: str  # command-line launcher name
    app: str  # macOS app bundle name
    folder: str  # extensions folder under the home folder
    windows: tuple[str, ...] = ()  # launcher paths under %LOCALAPPDATA% or %ProgramFiles%


EDITORS = (
    Editor("vscode", "VS Code", "code", "Visual Studio Code", ".vscode/extensions",
           ("Programs/Microsoft VS Code/bin/code.cmd", "Microsoft VS Code/bin/code.cmd")),
    Editor("vscode-insiders", "VS Code Insiders", "code-insiders",
           "Visual Studio Code - Insiders", ".vscode-insiders/extensions",
           ("Programs/Microsoft VS Code Insiders/bin/code-insiders.cmd",
            "Microsoft VS Code Insiders/bin/code-insiders.cmd")),
    Editor("cursor", "Cursor", "cursor", "Cursor", ".cursor/extensions",
           ("Programs/cursor/resources/app/bin/cursor.cmd",)),
    Editor("antigravity", "Antigravity", "antigravity", "Antigravity", ".antigravity/extensions",
           ("Programs/Antigravity/bin/antigravity.cmd",)),
    Editor("antigravity-ide", "Antigravity IDE", "antigravity-ide", "Antigravity IDE",
           ".antigravity-ide/extensions"),
    Editor("windsurf", "Windsurf", "windsurf", "Windsurf", ".windsurf/extensions",
           ("Programs/Windsurf/bin/windsurf.cmd",)),
    Editor("vscodium", "VSCodium", "codium", "VSCodium", ".vscode-oss/extensions",
           ("Programs/VSCodium/bin/codium.cmd",)),
)  # fmt: skip


def source_dir() -> Path:
    """The extension's files: inside the installed package, or editors/vscode in a clone."""
    packaged = Path(__file__).with_name("vscode")
    if (packaged / "package.json").exists():
        return packaged
    repo = Path(__file__).resolve().parent.parent / "editors" / "vscode"
    if (repo / "package.json").exists():
        return repo
    raise EditorError("The extension's files aren't in this install of Siftctx.")


def bundled_version() -> str:
    return json.loads((source_dir() / "package.json").read_text("utf-8"))["version"]


def launcher(editor: Editor) -> str | None:
    found = oscompat.which(editor.cli)
    if found:
        return found
    if sys.platform == "darwin":
        for apps in (Path("/Applications"), Path.home() / "Applications"):
            path = apps / f"{editor.app}.app" / "Contents/Resources/app/bin" / editor.cli
            if path.exists():
                return str(path)
    if sys.platform == "win32":
        for var in ("LOCALAPPDATA", "ProgramFiles"):  # installed for this user, for everyone
            for rel in editor.windows if os.environ.get(var) else ():
                path = Path(os.environ[var]) / rel
                if path.exists():
                    return str(path)
    return None


def installed_version(editor: Editor) -> str | None:
    """The newest Siftctx extension version in the editor's extensions folder, if any."""
    folder = Path.home() / editor.folder
    # Uninstalled extensions stay on disk for a while, listed in .obsolete.
    try:
        obsolete = json.loads((folder / ".obsolete").read_text("utf-8"))
    except (OSError, ValueError):
        obsolete = {}
    if not isinstance(obsolete, dict):
        obsolete = {}
    versions = []
    try:
        for entry in folder.iterdir():
            if obsolete.get(entry.name):
                continue
            if entry.name.startswith(EXTENSION_ID + "-") and (entry / "package.json").exists():
                versions.append(entry.name[len(EXTENSION_ID) + 1 :].split("-")[0])
    except OSError:
        return None
    if not versions:
        return None
    return max(versions, key=lambda v: tuple(int(p) if p.isdigit() else 0 for p in v.split(".")))


def status() -> dict:
    try:
        bundled = bundled_version()
    except (EditorError, OSError, ValueError, KeyError):
        bundled = None
    editors = []
    for ed in EDITORS:
        cli = launcher(ed)
        have = installed_version(ed)
        if not cli and not have:
            continue  # not on this computer
        if have is None:
            state = "off"
        elif bundled and _newer(bundled, have):
            state = "update"
        else:
            state = "on"
        editors.append(
            {"key": ed.key, "label": ed.label, "state": state, "installed": have, "can": bool(cli)}
        )
    return {"version": bundled, "editors": editors}


def _newer(a: str, b: str) -> bool:
    def parts(v: str) -> tuple:
        return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))

    return parts(a) > parts(b)


def _manifest(pkg: dict) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="{escape(pkg["name"])}" Version="{escape(pkg["version"])}" Publisher="{escape(pkg["publisher"])}" />
    <DisplayName>{escape(pkg["displayName"])}</DisplayName>
    <Description xml:space="preserve">{escape(pkg["description"])}</Description>
    <Categories>Other</Categories>
    <Properties>
      <Property Id="Microsoft.VisualStudio.Code.Engine" Value="{escape(pkg["engines"]["vscode"])}" />
      <Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="workspace" />
      <Property Id="Microsoft.VisualStudio.Services.Links.Source" Value="https://github.com/niranravindran/siftctx" />
    </Properties>
    <License>extension/LICENSE.txt</License>
    <Icon>extension/icon.png</Icon>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/readme.md" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Content.License" Path="extension/LICENSE.txt" Addressable="true" />
    <Asset Type="Microsoft.VisualStudio.Services.Icons.Default" Path="extension/icon.png" Addressable="true" />
  </Assets>
</PackageManifest>
"""  # noqa: E501


CONTENT_TYPES = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension=".json" ContentType="application/json"/>'
    '<Default Extension=".js" ContentType="application/javascript"/>'
    '<Default Extension=".md" ContentType="text/markdown"/>'
    '<Default Extension=".png" ContentType="image/png"/>'
    '<Default Extension=".svg" ContentType="image/svg+xml"/>'
    '<Default Extension=".txt" ContentType="text/plain"/>'
    '<Default Extension=".vsixmanifest" ContentType="text/xml"/>'
    '<Default Extension=".woff" ContentType="font/woff"/>'
    "</Types>\n"
)


def build_vsix(out_dir: Path) -> Path:
    """Write siftctx-<version>.vsix from the bundled files and return its path."""
    src = source_dir()
    pkg = json.loads((src / "package.json").read_text("utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"siftctx-{pkg['version']}.vsix"
    names = {"README.md": "readme.md", "LICENSE": "LICENSE.txt"}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension.vsixmanifest", _manifest(pkg))
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        for name in FILES:
            z.write(src / name, f"extension/{names.get(name, name)}")
    return path


def _run(cli: str, *args: str) -> None:
    cmd: list[str] | str = [cli, *args]
    if sys.platform == "win32" and cli.lower().endswith(".cmd"):
        # cmd /c strips only the outer quotes; /s plus one quoted line keeps paths with spaces.
        cmd = f'cmd /d /s /c "{subprocess.list2cmdline(cmd)}"'
    try:
        out = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=180,
            env=oscompat.tool_env(),
            creationflags=oscompat.NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EditorError(f"Couldn't run {Path(cli).name}: {exc}") from exc
    if out.returncode != 0:
        detail = (out.stderr or out.stdout).strip().splitlines()[-1:] or ["no details"]
        raise EditorError(f"{Path(cli).name} failed: {detail[0][:200]}")


def _editor(key: str) -> Editor:
    for ed in EDITORS:
        if ed.key == key:
            return ed
    raise EditorError(f"Unknown editor: {key}")


def _run_dir(home: Path) -> Path:
    path = home / "run"
    path.mkdir(parents=True, exist_ok=True)
    return path


def install(key: str) -> str:
    from siftctx.store import home_dir

    ed = _editor(key)
    cli = launcher(ed)
    if not cli:
        raise EditorError(f"Couldn't find {ed.label}'s command-line launcher.")
    import tempfile

    # Its own folder per install: two editors installing at once mustn't share a file.
    with tempfile.TemporaryDirectory(dir=_run_dir(home_dir())) as tmp:
        vsix = build_vsix(Path(tmp))
        _run(cli, "--install-extension", str(vsix), "--force")
    return f"Installed in {ed.label}. Reload its window to see it (Developer: Reload Window)."


def update_installed() -> list[tuple[bool, str]]:
    """Bring older copies of the extension up to the bundled version: (worked, message).

    VS Code only updates extensions from Microsoft's Marketplace by itself, and this one
    isn't there. Editors without the extension are left alone.
    """
    results = []
    for ed in status()["editors"]:
        if ed["state"] != "update" or not ed["can"]:
            continue
        try:
            results.append((True, install(ed["key"])))
        except (EditorError, OSError) as exc:
            results.append((False, f"{ed['label']}: {exc}"))
    return results


def uninstall(key: str) -> str:
    ed = _editor(key)
    cli = launcher(ed)
    if not cli:
        raise EditorError(f"Couldn't find {ed.label}'s command-line launcher.")
    _run(cli, "--uninstall-extension", EXTENSION_ID)
    return f"Removed from {ed.label}."
