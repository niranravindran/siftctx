import json
import zipfile

import pytest

from siftctx import editors


@pytest.fixture
def home(monkeypatch, tmp_path):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(editors.oscompat, "which", lambda name: None)
    monkeypatch.setattr(editors.sys, "platform", "linux")
    return tmp_path


def _only_code(name):
    return "/bin/code" if name == "code" else None


def test_vsix_has_the_manifest_and_files(tmp_path):
    path = editors.build_vsix(tmp_path)
    pkg = json.loads((editors.source_dir() / "package.json").read_text())
    assert path.name == f"siftctx-{pkg['version']}.vsix"
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        manifest = z.read("extension.vsixmanifest").decode()
        packaged = json.loads(z.read("extension/package.json"))
    assert {
        "extension.vsixmanifest",
        "[Content_Types].xml",
        "extension/package.json",
        "extension/extension.js",
        "extension/format.js",
        "extension/readme.md",
        "extension/LICENSE.txt",
        "extension/icon.png",
    } <= names
    assert f'Version="{pkg["version"]}"' in manifest and 'Publisher="siftctx"' in manifest
    assert packaged["main"] == "./extension.js"


def test_status_lists_only_editors_on_this_computer(home, monkeypatch):
    assert editors.status()["editors"] == []
    monkeypatch.setattr(
        editors.oscompat, "which", lambda name: "/bin/code" if name == "code" else None
    )
    (home / ".cursor/extensions/siftctx.siftctx-0.0.1").mkdir(parents=True)
    (home / ".cursor/extensions/siftctx.siftctx-0.0.1/package.json").write_text("{}")
    got = {e["key"]: e for e in editors.status()["editors"]}
    assert got["vscode"]["state"] == "off" and got["vscode"]["can"]
    assert got["cursor"]["state"] == "update" and got["cursor"]["installed"] == "0.0.1"
    assert not got["cursor"]["can"]  # installed, but no launcher to change it with


def test_install_and_remove_use_the_editors_own_cli(home, monkeypatch):
    calls = []
    monkeypatch.setattr(
        editors.oscompat, "which", lambda name: "/bin/code" if name == "code" else None
    )
    monkeypatch.setattr(
        editors.subprocess,
        "run",
        lambda cmd, **kw: calls.append(cmd) or editors.subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    assert "Reload" in editors.install("vscode")
    assert calls[0][:2] == ["/bin/code", "--install-extension"] and calls[0][2].endswith(".vsix")
    assert calls[0][3] == "--force"
    editors.uninstall("vscode")
    assert calls[1] == ["/bin/code", "--uninstall-extension", "siftctx.siftctx"]
    with pytest.raises(editors.EditorError):
        editors.install("cursor")  # no launcher
    with pytest.raises(editors.EditorError):
        editors.install("notepad")


def test_failed_install_is_reported(home, monkeypatch):
    monkeypatch.setattr(editors.oscompat, "which", lambda name: "/bin/code")
    monkeypatch.setattr(
        editors.subprocess,
        "run",
        lambda cmd, **kw: editors.subprocess.CompletedProcess(cmd, 1, "", "boom: no space"),
    )
    with pytest.raises(editors.EditorError, match="boom: no space"):
        editors.install("vscode")


def test_editors_api_needs_the_token(home, monkeypatch):
    from tests.test_ux import _auth, _client

    c = _client()
    assert c.get("/siftctx/api/editors").json()["editors"] == []
    body = {"editor": "vscode", "on": True}
    assert c.post("/siftctx/api/editors", json=body).status_code == 403
    r = c.post("/siftctx/api/editors", headers=_auth(), json=body)
    assert r.status_code == 400 and "launcher" in r.json()["error"]
    assert c.post("/siftctx/api/editors", headers=_auth(), json={"editor": 1}).status_code == 400


def test_health_check_api(monkeypatch):
    from siftctx import doctor
    from tests.test_ux import _auth, _client

    monkeypatch.setattr(
        doctor, "run_checks", lambda port, network, mcp: [doctor.Check("ok", "Python", "3.13")]
    )
    # It runs programs and contacts providers: a page without the token can't start it.
    assert _client().get("/siftctx/api/doctor").status_code == 403
    d = _client().get("/siftctx/api/doctor", headers=_auth()).json()
    assert d == {"checks": [{"status": "ok", "name": "Python", "detail": "3.13"}]}


def test_removed_extension_waiting_for_cleanup_counts_as_removed(home):
    folder = home / ".vscode/extensions"
    (folder / "siftctx.siftctx-0.2.0").mkdir(parents=True)
    (folder / "siftctx.siftctx-0.2.0/package.json").write_text("{}")
    assert editors.installed_version(editors.EDITORS[0]) == "0.2.0"
    (folder / ".obsolete").write_text(json.dumps({"siftctx.siftctx-0.2.0": True}))
    assert editors.installed_version(editors.EDITORS[0]) is None


def test_windows_cmd_launcher_keeps_paths_with_spaces(monkeypatch):
    seen = {}
    monkeypatch.setattr(editors.sys, "platform", "win32")
    monkeypatch.setattr(
        editors.subprocess,
        "run",
        lambda cmd, **kw: seen.update(cmd=cmd) or editors.subprocess.CompletedProcess(cmd, 0),
    )
    cli = r"C:\Users\John Doe\AppData\Local\Programs\Microsoft VS Code\bin\code.cmd"
    editors._run(cli, "--install-extension", r"C:\Users\John Doe\x.vsix")
    assert seen["cmd"].startswith('cmd /d /s /c ""C:\\Users\\John Doe')
    assert seen["cmd"].endswith('x.vsix""')


def test_two_installs_build_separate_files(home, monkeypatch):
    used = []
    monkeypatch.setattr(editors.oscompat, "which", _only_code)
    monkeypatch.setattr(
        editors.subprocess,
        "run",
        lambda cmd, **kw: used.append(cmd[2]) or editors.subprocess.CompletedProcess(cmd, 0),
    )
    editors.install("vscode")
    editors.install("vscode")
    assert len(set(used)) == 2
