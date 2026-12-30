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
    pkg = json.loads((editors.source_dir() / "package.json").read_text(encoding="utf-8"))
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


# ---------------------------------------------------------------- packaging


def _vscode_dir():
    from pathlib import Path

    return Path(__file__).resolve().parent.parent / "editors" / "vscode"


def test_vsix_has_every_runtime_file(tmp_path):
    with zipfile.ZipFile(editors.build_vsix(tmp_path)) as z:
        names = set(z.namelist())
        manifest = z.read("extension.vsixmanifest").decode()
    renamed = {"README.md": "readme.md", "LICENSE": "LICENSE.txt"}
    for name in editors.FILES:
        assert f"extension/{renamed.get(name, name)}" in names
    assert not any("/test/" in n for n in names)
    assert 'Value="workspace"' in manifest


def test_files_cover_everything_the_manifest_and_code_load():
    import re

    src = _vscode_dir()
    pkg = json.loads((src / "package.json").read_text(encoding="utf-8"))
    needed = {pkg["main"].removeprefix("./"), pkg["icon"]}
    for box in pkg["contributes"]["viewsContainers"]["activitybar"]:
        needed.add(box["icon"])
    for walk in pkg["contributes"]["walkthroughs"]:
        for step in walk["steps"]:
            needed.add(step["media"]["markdown"])
    for js in [n for n in editors.FILES if n.endswith(".js")]:
        for dep in re.findall(r'require\("\./([^"]+)"\)', (src / js).read_text(encoding="utf-8")):
            needed.add(dep if dep.endswith(".js") else dep + ".js")
    assert needed <= set(editors.FILES)
    assert all((src / n).exists() for n in editors.FILES)


def test_wheel_ships_the_same_files_as_the_vsix():
    import tomllib

    meta = tomllib.loads(
        (_vscode_dir().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    )
    shipped = meta["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert shipped == {f"editors/vscode/{n}": f"siftctx/vscode/{n}" for n in editors.FILES}


# ---------------------------------------------------------------- siftctx setup


@pytest.fixture
def quiet_setup(monkeypatch):
    """setup.run() with no agents, no tray, no shell rc; editors faked."""
    from siftctx import setup, tray

    calls: list[tuple[str, str]] = []
    found: list[dict] = []
    monkeypatch.setattr(setup, "detect", lambda: ([], []))
    monkeypatch.setattr(setup, "shell_rcs", lambda: [])
    monkeypatch.setattr(tray, "desktop_session", lambda: False)
    monkeypatch.setattr(tray, "_in_container", lambda: False)
    for var in ("CI", "SSH_CONNECTION", "SSH_TTY", "TERM_PROGRAM", "VSCODE_IPC_HOOK_CLI"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(editors, "status", lambda: {"version": "9.9.9", "editors": found})

    def install(key):
        calls.append(("install", key))
        return f"Installed in {key}."

    def uninstall(key):
        calls.append(("uninstall", key))
        return f"Removed from {key}."

    monkeypatch.setattr(editors, "install", install)
    monkeypatch.setattr(editors, "uninstall", uninstall)
    return calls, found


def _ed(key, state="off", can=True, installed=None):
    return {"key": key, "label": key.title(), "state": state, "installed": installed, "can": can}


def test_setup_installs_the_extension_by_default(quiet_setup, capsys):
    from siftctx import setup

    calls, found = quiet_setup
    found += [_ed("vscode"), _ed("cursor", "update", installed="0.1.0"), _ed("windsurf", can=False)]
    assert setup.run() == 0  # stdin isn't a terminal: the default (yes) is taken
    assert calls == [("install", "vscode"), ("install", "cursor")]
    assert "Editor extension" in capsys.readouterr().out


def test_setup_installs_the_extension_with_yes(quiet_setup):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode"))
    setup.run(yes=True)
    assert calls == [("install", "vscode")]


def test_setup_leaves_an_up_to_date_extension_alone(quiet_setup, capsys):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode", "on", installed="9.9.9"))
    setup.run(yes=True)
    assert calls == [] and "Already installed in Vscode" in capsys.readouterr().out


def test_setup_skips_the_extension_without_editors(quiet_setup, capsys):
    from siftctx import setup

    calls, _ = quiet_setup
    setup.run(yes=True)
    assert calls == [] and "Editor extension" not in capsys.readouterr().out


def test_setup_skips_the_extension_in_ci_and_containers(quiet_setup, monkeypatch):
    from siftctx import setup, tray

    calls, found = quiet_setup
    found.append(_ed("vscode"))
    monkeypatch.setenv("CI", "true")
    setup.run(yes=True)
    monkeypatch.delenv("CI")
    monkeypatch.setattr(tray, "_in_container", lambda: True)
    setup.run(yes=True)
    assert calls == []


def test_setup_continues_when_the_extension_fails(quiet_setup, monkeypatch, capsys):
    from siftctx import setup

    _, found = quiet_setup
    found.append(_ed("vscode"))

    def broken(key):
        raise editors.EditorError("code failed: no space")

    monkeypatch.setattr(editors, "install", broken)
    assert setup.run(yes=True) == 0
    out = capsys.readouterr().out
    assert "no space" in out and "Saved preferences" in out


def _quiet_undo(monkeypatch):
    from siftctx import connect, mcp_install, service, setup, tray

    monkeypatch.setattr(connect, "disconnect", lambda agents, remove_service=False: [])
    monkeypatch.setattr(mcp_install, "uninstall", lambda a: "Not registered")
    monkeypatch.setattr(service, "uninstall", lambda: "not installed")
    monkeypatch.setattr(tray, "uninstall_login_item", lambda: "wasn't set")
    monkeypatch.setattr(setup, "remove_aliases", lambda: [])


def test_setup_undo_removes_only_what_setup_installed(quiet_setup, monkeypatch, capsys):
    from siftctx import setup

    calls, found = quiet_setup
    found += [_ed("vscode"), _ed("cursor", "on", installed="0.3.0")]
    setup.run(yes=True)
    assert calls == [("install", "vscode")]
    found[0] = _ed("vscode", "on", installed="9.9.9")  # now installed
    found.append(_ed("windsurf", "on", can=False, installed="1"))
    calls.clear()
    _quiet_undo(monkeypatch)
    assert setup.undo() == 0
    assert calls == [("uninstall", "vscode")]
    out = capsys.readouterr().out
    assert "Left the extension in Cursor" in out and "cursor --uninstall-extension" in out
    assert "Left the extension in Windsurf" in out
    calls.clear()
    setup.undo()  # the record is gone: a second undo removes nothing
    assert calls == []


def test_setup_undo_leaves_user_installed_extensions(quiet_setup, monkeypatch, capsys):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode", "on", installed="0.3.0"))
    _quiet_undo(monkeypatch)
    setup.undo()
    assert calls == []
    assert "code --uninstall-extension siftctx.siftctx" in capsys.readouterr().out


def test_setup_skips_the_extension_over_plain_ssh(quiet_setup, monkeypatch):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode"))
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 51000 10.0.0.1 22")
    setup.run(yes=True)
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.setenv("SSH_TTY", "/dev/pts/1")
    setup.run(yes=True)
    assert calls == []


@pytest.mark.parametrize(
    "var,value", [("TERM_PROGRAM", "vscode"), ("VSCODE_IPC_HOOK_CLI", "/tmp/vscode-ipc.sock")]
)
def test_setup_installs_the_extension_in_a_remote_ssh_terminal(
    quiet_setup, monkeypatch, var, value
):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode"))
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 51000 10.0.0.1 22")
    monkeypatch.setenv(var, value)
    setup.run(yes=True)
    assert calls == [("install", "vscode")]


def test_doctor_lists_the_extension_per_editor(monkeypatch):
    from siftctx import doctor

    found = [_ed("vscode", "on", installed="0.4.0"), _ed("cursor", "update", installed="0.1.0"),
             _ed("windsurf"), _ed("vscodium", can=False),
             _ed("antigravity", "update", can=False, installed="0.1.0")]  # fmt: skip
    monkeypatch.setattr(editors, "status", lambda: {"version": "0.4.0", "editors": found})
    checks = {c.name: c for c in doctor.run_checks(port=1, network=False)}
    assert checks["Extension in Vscode"].status == "ok"
    assert checks["Extension in Cursor"].status == "warn"
    assert "0.1.0" in checks["Extension in Cursor"].detail
    # Optional: not installed is information, not a warning.
    assert checks["Extension in Windsurf"].status == doctor.INFO
    assert "not installed" in checks["Extension in Windsurf"].detail
    assert "siftctx setup" in checks["Extension in Windsurf"].detail
    for name in ("Extension in Vscodium", "Extension in Antigravity"):
        assert "no command-line launcher; install from the editor's extensions view" in (
            checks[name].detail
        )
    assert doctor.print_report(list(checks.values())) == 0


# ---------------------------------------------------------------- API used by the extension


def test_doctor_api_can_skip_the_network(monkeypatch):
    from siftctx import doctor
    from tests.test_ux import _auth, _client

    seen = []
    monkeypatch.setattr(doctor, "run_checks", lambda port, network, mcp: seen.append(network) or [])
    _client().get("/siftctx/api/doctor?network=0", headers=_auth())
    _client().get("/siftctx/api/doctor", headers=_auth())
    assert seen == [False, True]


def test_originals_api_needs_the_token():
    from siftctx.store import default_store
    from tests.test_ux import _auth, _client

    ref = default_store().put("line one\nsecret build log line\nline three")
    c = _client()
    assert c.get(f"/siftctx/api/originals/{ref}").status_code == 403
    assert c.get("/siftctx/api/originals?q=build").status_code == 403
    got = c.get(f"/siftctx/api/originals/{ref}", headers=_auth()).json()
    assert got["found"] and "secret build log line" in got["text"]
    hits = c.get("/siftctx/api/originals?q=build", headers=_auth()).json()["hits"]
    assert [h["ref"] for h in hits] == [ref]
    whole = c.get(f"/siftctx/api/originals/{ref}", headers=_auth()).json()
    assert whole["text"].startswith("line one") and whole["end"] == whole["total"] == 41
    missing = c.get("/siftctx/api/originals/0000", headers=_auth()).json()
    assert missing["found"] is False
    assert c.get("/siftctx/api/originals/a.b", headers=_auth()).status_code == 400
    bad = c.get(f"/siftctx/api/originals/{ref}?offset=x", headers=_auth())
    assert bad.status_code == 400


def test_dedupe_reads_is_a_dashboard_setting():
    from siftctx import config
    from tests.test_ux import _auth, _client

    c = _client()
    rows = {s["key"]: s for s in c.get("/siftctx/api/settings").json()["settings"]}
    assert rows["dedupe_reads"]["value"] is True and not rows["dedupe_reads"]["advanced"]
    c.post("/siftctx/api/settings", headers=_auth(), json={"dedupe_reads": False})
    assert config.load().get("compression", "dedupe_reads", True) is False


def test_originals_api_pages_long_originals(monkeypatch):
    from siftctx import dashboard_api
    from siftctx.store import default_store
    from tests.test_ux import _auth, _client

    monkeypatch.setattr(dashboard_api, "PAGE_CHARS", 10)
    ref = default_store().put("0123456789abcdefghijXYZ")
    c = _client()
    pages, offset = [], 0
    while True:
        p = c.get(f"/siftctx/api/originals/{ref}?offset={offset}", headers=_auth()).json()
        pages.append(p["text"])
        offset = p["end"]
        if offset >= p["total"]:
            break
    assert pages == ["0123456789", "abcdefghij", "XYZ"]


def test_setup_and_undo_survive_a_garbled_record(quiet_setup, monkeypatch):
    from siftctx import setup

    calls, found = quiet_setup
    setup._editors_state().write_bytes(b"\xff\xfe\x00vscode\n\xc3")
    found.append(_ed("vscode"))
    assert setup.run(yes=True) == 0
    _quiet_undo(monkeypatch)
    assert setup.undo() == 0


def test_setup_continues_when_the_record_cant_be_written(quiet_setup, monkeypatch, capsys):
    from siftctx import setup

    calls, found = quiet_setup
    found.append(_ed("vscode"))

    def read_only(*a, **kw):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(setup, "_remember_editor", read_only)
    assert setup.run(yes=True) == 0
    out = capsys.readouterr().out
    assert calls == [("install", "vscode")]
    assert "read-only file system" in out and "Saved preferences" in out


def test_undo_keeps_the_record_of_what_it_couldnt_remove(quiet_setup, monkeypatch):
    from siftctx import setup

    calls, found = quiet_setup
    for key in ("vscode", "cursor", "windsurf"):
        setup._remember_editor(key)
    found += [
        _ed("vscode", "on", installed="1"),
        _ed("cursor", "on", installed="1"),
        _ed("windsurf", "on", can=False, installed="1"),
    ]

    def uninstall(key):
        if key == "cursor":
            raise editors.EditorError("cursor failed: busy")
        calls.append(("uninstall", key))
        return "Removed."

    monkeypatch.setattr(editors, "uninstall", uninstall)
    _quiet_undo(monkeypatch)
    setup.undo()
    assert calls == [("uninstall", "vscode")]
    assert setup._remembered_editors() == ["cursor", "windsurf"]
    # Next time they can be removed: the record goes once nothing is left.
    monkeypatch.setattr(editors, "uninstall", lambda key: calls.append(("uninstall", key)) or "ok")
    found[:] = [_ed("cursor", "on", installed="1")]
    setup.undo()
    assert not setup._editors_state().exists()


def _extension(home, folder, version):
    path = home / folder / f"siftctx.siftctx-{version}"
    path.mkdir(parents=True)
    (path / "package.json").write_text("{}")


def test_insiders_is_separate_from_vscode(home, monkeypatch):
    monkeypatch.setattr(
        editors.oscompat, "which", lambda n: "/bin/ci" if n == "code-insiders" else None
    )
    _extension(home, ".vscode-insiders/extensions", "0.0.1")
    (got,) = editors.status()["editors"]
    assert got["key"] == "vscode-insiders" and got["state"] == "update" and got["can"]


def test_windows_finds_vscode_installed_for_everyone(home, monkeypatch):
    exe = home / "PF/Microsoft VS Code/bin/code.cmd"
    exe.parent.mkdir(parents=True)
    exe.touch()
    monkeypatch.setattr(editors.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(home / "none"))
    monkeypatch.setenv("ProgramFiles", str(home / "PF"))
    assert editors.launcher(editors._editor("vscode")) == str(exe)


def test_update_installed_only_touches_older_copies(home, monkeypatch):
    monkeypatch.setattr(editors.oscompat, "which", lambda name: f"/bin/{name}")
    _extension(home, ".vscode/extensions", "0.0.1")
    _extension(home, ".vscode-insiders/extensions", "0.0.1")
    _extension(home, ".cursor/extensions", editors.bundled_version())
    _extension(home, ".windsurf/extensions", "99.0.0")
    ran = []

    def run(cli, *args):
        ran.append((cli, args[0]))
        if cli == "/bin/code":
            raise editors.EditorError("code failed")

    monkeypatch.setattr(editors, "_run", run)
    results = editors.update_installed()
    # One editor failing doesn't stop the next; current, newer and missing copies are left.
    assert ran == [
        ("/bin/code", "--install-extension"),
        ("/bin/code-insiders", "--install-extension"),
    ]
    assert [worked for worked, _ in results] == [False, True]
