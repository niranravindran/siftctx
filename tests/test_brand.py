"""Every logo in the repo comes from siftctx/brand.py (scripts/make_brand.py writes them)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image, ImageChops

from siftctx import brand

ROOT = Path(__file__).resolve().parent.parent


def _differ(a, b, tolerance: int = 0) -> bool:
    """Whether two RGBA images differ by more than `tolerance` in any channel."""
    extrema = ImageChops.difference(a, b).getextrema()
    return max(hi for _lo, hi in extrema) > tolerance


def _same_image(path: Path, size: int) -> None:
    on_disk = Image.open(path).convert("RGBA")
    assert on_disk.size == (size, size)
    buf = io.BytesIO()
    brand.tile_image(size).save(buf, "PNG")
    fresh = Image.open(io.BytesIO(buf.getvalue())).convert("RGBA")
    # A little slack: Pillow versions resample edges slightly differently.
    stale = f"{path} is out of date: run scripts/make_brand.py"
    assert not _differ(on_disk, fresh, tolerance=12), stale


def test_png_icons_match_brand():
    _same_image(ROOT / "siftctx/app-icon.png", 512)
    _same_image(ROOT / "editors/vscode/icon.png", 128)
    _same_image(ROOT / "docs/brand/siftctx-logo-512.png", 512)


def test_svg_files_match_brand():
    assert (ROOT / "editors/vscode/media/activity.svg").read_text("utf-8") == brand.glyph_svg()
    assert (ROOT / "docs/brand/siftctx-glyph.svg").read_text("utf-8") == brand.glyph_svg()
    assert (ROOT / "docs/brand/siftctx-logo.svg").read_text("utf-8") == brand.tile_svg() + "\n"


def test_dashboard_and_popover_embed_the_tile():
    dash = (ROOT / "siftctx/dashboard.html").read_text("utf-8")
    assert brand.tile_svg("lg").replace("<svg ", '<svg aria-hidden="true" ', 1) in dash
    assert brand.tile_svg("pg") in (ROOT / "siftctx/popover.html").read_text("utf-8")


def test_vscode_status_bar_logo_is_contributed():
    pkg = json.loads((ROOT / "editors/vscode/package.json").read_text("utf-8"))
    icon = pkg["contributes"]["icons"]["siftctx-logo"]["default"]
    assert icon["fontCharacter"] == "\\E000"
    font = ROOT / "editors/vscode" / icon["fontPath"]
    assert font.read_bytes()[:4] == b"wOFF"


def test_tray_icon_is_the_tile():
    from siftctx.tray import _icon_image

    img = _icon_image()
    assert img.size == (64, 64)
    assert not _differ(img, brand.tile_image(64))
    # With a figure, the tile stays but the mark gives way to the text.
    assert _differ(_icon_image("6.7M"), img)
    assert _differ(img, brand.tile_image(64, mark=False))


def test_glyph_is_one_colour_for_template_use():
    img = brand.glyph_image(36)
    raw = img.convert("RGBA").tobytes()
    pixels = (raw[i : i + 4] for i in range(0, len(raw), 4))
    colours = {tuple(px[:3]) for px in pixels if px[3]}
    assert colours == {(0, 0, 0)}


def test_social_preview_is_github_size():
    img = Image.open(ROOT / "docs/images/social-preview.png")
    assert img.size == (1280, 640)


def test_manifest_and_pages_use_brand_colours():
    for page in ("dashboard.html", "popover.html"):
        html = (ROOT / "siftctx" / page).read_text("utf-8")
        assert f'<meta name="theme-color" content="{brand.ACCENT}">' in html
        assert '<link rel="icon" href="/siftctx/app-icon.png">' in html


def test_terminal_uses_brand_colours(monkeypatch):
    from siftctx import ui

    monkeypatch.setattr(ui, "_color_enabled", lambda stream=None: True)
    assert ui.command("siftctx setup") == "\033[38;5;105msiftctx setup\033[0m"
    assert ui.mint("1.2M") == "\033[38;5;79m1.2M\033[0m"
