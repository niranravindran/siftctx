"""The Project tab finds projects by itself, by name, or by browsing."""

import json
import os
import sys
from pathlib import Path

import pytest

from siftctx import projects


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "home"
    for name in ("Andbri", "shop", "shop-api", "plain", ".hidden"):
        (home / "code" / name).mkdir(parents=True)
    (home / "code" / "shop" / "package.json").write_text("{}")
    (home / "code" / "notes.txt").write_text("x")
    monkeypatch.setattr(projects, "TEMP", (str((home / "code" / "tmp").resolve()),))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    code = home / "code"
    (home / ".claude.json").write_text(
        json.dumps({"projects": {str(code / "Andbri"): {}, str(home): {}, str(code / "gone"): {}}})
    )
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text(
        f"[projects.{json.dumps(str(code / 'shop'))}]\ntrust_level = 'trusted'\n"
        f"[projects.{json.dumps(str(code / 'Andbri'))}]\n"
    )
    (home / ".gemini").mkdir()
    (home / ".gemini" / "projects.json").write_text(
        json.dumps({"projects": {str(code / "shop-api"): "a", home.anchor: "root"}})
    )
    return home


def test_known_projects_come_from_every_agent(home):
    names = [Path(p).name for p in projects.known()]
    assert names == ["Andbri", "shop", "shop-api"]  # no home, root, missing or repeated ones


def test_broken_agent_files_are_skipped(home):
    (home / ".codex" / "config.toml").write_text("not [ toml")
    (home / ".gemini" / "projects.json").write_text("[]")
    assert [Path(p).name for p in projects.known()] == ["Andbri"]


def test_throwaway_folders_are_not_projects(home):
    (home / "code" / "tmp" / "run1").mkdir(parents=True)
    (home / ".gemini" / "projects.json").write_text(
        json.dumps({"projects": {str(home / "code" / "tmp" / "run1"): "r"}})
    )
    assert "run1" not in [Path(p).name for p in projects.known()]


def test_a_project_reached_through_a_link_is_listed_once(home):
    try:
        (home / "link").symlink_to(home / "code", target_is_directory=True)
    except OSError:
        pytest.skip("can't create links here")
    (home / ".gemini" / "projects.json").write_text(
        json.dumps({"projects": {str(home / "link" / "shop"): "s"}})
    )
    assert projects.known().count(str(home / "code" / "shop")) == 1
    assert projects.resolve("shop") == home / "code" / "shop"


def test_a_name_is_enough(home):
    assert projects.resolve("andbri") == home / "code" / "Andbri"
    assert projects.resolve("Shop") == home / "code" / "shop"  # an exact name wins
    assert projects.resolve("-api") == home / "code" / "shop-api"
    with pytest.raises(ValueError, match="Several projects match"):
        projects.resolve("sho")
    with pytest.raises(ValueError, match="No known project"):
        projects.resolve("nope")


def test_browse_lists_folders_only(home):
    top = projects.browse()
    assert top["path"] == str(home.resolve()) and top["parent"]
    d = projects.browse(str(home / "code"))
    assert [(f["name"], f["project"]) for f in d["folders"]] == [
        ("Andbri", False),
        ("plain", False),
        ("shop", True),
        ("shop-api", False),
    ]
    assert projects.browse(home.anchor)["parent"] is None
    for bad in ("relative", str(home / "gone")):
        with pytest.raises(ValueError):
            projects.browse(bad)


@pytest.mark.skipif(os.name == "nt", reason="Windows drops a space at the end")
def test_folder_with_a_space_at_the_end(home):
    (home / "code" / "odd ").mkdir()
    path = str(home / "code" / "odd ")
    assert projects.browse(path)["path"] == path
    assert str(projects.resolve(path)) == path


@pytest.mark.skipif(sys.platform != "linux", reason="needs names that aren't valid text")
def test_a_name_that_is_not_text_does_not_hide_the_others(home):
    os.mkdir(os.fsencode(home / "code") + b"/bad\xff")
    assert len(projects.browse(str(home / "code"))["folders"]) == 4


def test_long_folders_are_cut_and_say_so(home, monkeypatch):
    monkeypatch.setattr(projects, "MAX_FOLDERS", 3)
    d = projects.browse(str(home / "code"))
    assert len(d["folders"]) == 3 and d["more"] == 1


def test_other_drives_are_offered_at_the_top(home, monkeypatch):
    monkeypatch.setattr(projects, "_drives", lambda: ["D:\\"])
    assert projects.browse(home.anchor)["folders"][0]["path"] == "D:\\"
    assert "D:\\" not in [f["path"] for f in projects.browse(str(home))["folders"]]


def test_api(home):
    from starlette.testclient import TestClient

    from siftctx.dashboard_api import dashboard_token
    from siftctx.proxy import build_app

    client = TestClient(build_app(), base_url="http://127.0.0.1:8787")
    head = {"x-siftctx-token": dashboard_token()}
    assert len(client.get("/siftctx/api/projects").json()["projects"]) == 3
    url = "/siftctx/api/folders"
    assert client.post(url, json={}).status_code == 403
    assert client.post(url, json={}, headers=head).json()["path"] == str(home.resolve())
    for bad in ({"path": 1}, {"path": "relative"}, {"path": "\0"}, []):
        assert client.post(url, json=bad, headers=head).status_code == 400
    found = client.post("/siftctx/api/advise", json={"path": "andbri"}, headers=head).json()
    assert found["project"]["name"] == "Andbri"

    app = build_app()
    remote = TestClient(app, base_url="http://127.0.0.1:8787", client=("10.0.0.5", 1234))
    assert remote.get("/siftctx/api/projects").status_code == 403
    assert remote.post(url, json={}, headers=head).status_code == 403
