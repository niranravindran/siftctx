"""Write every Siftctx logo file from siftctx/brand.py.

    uv run --with fonttools python scripts/make_brand.py

Writes:
  docs/brand/siftctx-logo.svg        tile (full-colour logo)
  docs/brand/siftctx-glyph.svg       one-colour mark
  docs/brand/siftctx-logo-512.png    tile, 512 px
  siftctx/app-icon.png               dashboard favicon and installed-app icon (512 px)
  editors/vscode/icon.png            VS Code / Open VSX listing icon (128 px)
  editors/vscode/media/activity.svg  VS Code activity bar icon
  editors/vscode/media/siftctx.woff  icon font for the VS Code status bar ($(siftctx-logo))
  docs/images/social-preview.png     GitHub social preview (upload in repo settings)

fonttools is only needed here, not at run time. The dashboard embeds
brand.tile_svg() inline; tests/test_brand.py checks every file matches.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from siftctx import brand  # noqa: E402

# The status-bar glyph's code point; package.json's contributes.icons uses it.
GLYPH_CODEPOINT = 0xE000
K = 0.5523  # cubic Bezier handle length for a quarter circle


def _icon_font(path: Path) -> None:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.cu2quPen import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    em = 1000
    descent = 125

    def pt(x: float, y: float) -> tuple[int, int]:
        # 24-unit glyph grid, y down -> font units, y up.
        return round(x / 24 * em), round((24 - y) / 24 * em - descent)

    def circle(pen, cx, cy, r):
        # Clockwise in font coordinates (y up): top, right, bottom, left.
        c = K * r
        pen.moveTo(pt(cx, cy - r))
        pen.curveTo(pt(cx + c, cy - r), pt(cx + r, cy - c), pt(cx + r, cy))
        pen.curveTo(pt(cx + r, cy + c), pt(cx + c, cy + r), pt(cx, cy + r))
        pen.curveTo(pt(cx - c, cy + r), pt(cx - r, cy + c), pt(cx - r, cy))
        pen.curveTo(pt(cx - r, cy - c), pt(cx - c, cy - r), pt(cx, cy - r))
        pen.closePath()

    def stadium(pen, x0, x1, y, w):
        r = w / 2
        c = K * r
        pen.moveTo(pt(x0, y - r))
        pen.lineTo(pt(x1, y - r))
        pen.curveTo(pt(x1 + c, y - r), pt(x1 + r, y - c), pt(x1 + r, y))
        pen.curveTo(pt(x1 + r, y + c), pt(x1 + c, y + r), pt(x1, y + r))
        pen.lineTo(pt(x0, y + r))
        pen.curveTo(pt(x0 - c, y + r), pt(x0 - r, y + c), pt(x0 - r, y))
        pen.curveTo(pt(x0 - r, y - c), pt(x0 - c, y - r), pt(x0, y - r))
        pen.closePath()

    tt = TTGlyphPen(None)
    pen = Cu2QuPen(tt, max_err=1, reverse_direction=False)
    for x0, x1, y in brand.GLYPH_BARS:
        stadium(pen, x0, x1, y, brand.GLYPH_BAR_WIDTH)
    circle(pen, *brand.GLYPH_DOT)
    logo = tt.glyph()
    empty = TTGlyphPen(None).glyph()

    fb = FontBuilder(em, isTTF=True)
    fb.setupGlyphOrder([".notdef", "siftctx-logo"])
    fb.setupCharacterMap({GLYPH_CODEPOINT: "siftctx-logo"})
    fb.setupGlyf({".notdef": empty, "siftctx-logo": logo})
    fb.setupHorizontalMetrics({".notdef": (em, 0), "siftctx-logo": (em, 0)})
    fb.setupHorizontalHeader(ascent=em - descent, descent=-descent)
    fb.setupNameTable({"familyName": "siftctx-icons", "styleName": "Regular"})
    fb.setupOS2(
        sTypoAscender=em - descent,
        sTypoDescender=-descent,
        usWinAscent=em - descent,
        usWinDescent=descent,
    )
    fb.setupPost()
    # Fixed timestamps so the file only changes when the glyph does.
    fb.font["head"].created = fb.font["head"].modified = 0
    fb.font.flavor = "woff"
    fb.save(str(path))


# The social preview's figure: README's build-log example, from `siftctx bench`.
BENCH_LINE = "Build log: 145,062 \u2192 1,159 tokens"


def _font(names: list[str], size: int, index: int = 0):
    from PIL import ImageFont

    for name in names:
        for folder in (
            "/System/Library/Fonts",
            "/System/Library/Fonts/Supplemental",
            "/usr/share/fonts/truetype/dejavu",
            "C:/Windows/Fonts",
        ):
            path = Path(folder) / name
            if path.exists():
                return ImageFont.truetype(str(path), size, index=index)
    return ImageFont.load_default(size)


def _social_preview(path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFilter

    w, h = 1280, 640
    img = Image.new("RGB", (w, h), brand.PAGE_DARK)
    # One faint glow of each brand colour, as on the dashboard.
    glow = Image.new("RGB", (w, h), brand.PAGE_DARK)
    g = ImageDraw.Draw(glow)
    page = brand._rgb(brand.PAGE_DARK)
    g.ellipse((-260, -320, 640, 300), fill=brand._mix(page, brand._rgb(brand.INDIGO_LIGHT), 0.32))
    g.ellipse((820, 380, 1560, 900), fill=brand._mix(page, brand._rgb(brand.MINT), 0.14))
    img = Image.blend(img, glow.filter(ImageFilter.GaussianBlur(140)), 1.0)

    tile = brand.tile_image(132)
    img.paste(tile, (112, 150), tile)
    d = ImageDraw.Draw(img)
    bold_names = ["HelveticaNeue.ttc", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"]
    bold = _font(bold_names, 112, 1)
    body = _font(["HelveticaNeue.ttc", "Arial.ttf", "DejaVuSans.ttf", "arial.ttf"], 34)
    mono = _font(["SFNSMono.ttf", "Menlo.ttc", "DejaVuSansMono.ttf", "consola.ttf"], 40)
    small = _font(["SFNSMono.ttf", "Menlo.ttc", "DejaVuSansMono.ttf", "consola.ttf"], 24)
    d.text((280, 216), "Siftctx", font=bold, fill="#eceef4", anchor="lm")
    d.text(
        (112, 348),
        "Compress coding agents' tool output. Local, open source.",
        font=body,
        fill="#a0a5b4",
    )
    d.text((112, 430), BENCH_LINE, font=mono, fill=brand.MINT)
    d.text((112, 490), "siftctx bench", font=small, fill="#6b7080")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)


def main() -> None:
    out = {
        "docs/brand/siftctx-logo.svg": brand.tile_svg() + "\n",
        "docs/brand/siftctx-glyph.svg": brand.glyph_svg(),
        "editors/vscode/media/activity.svg": brand.glyph_svg(),
    }
    for rel, text in out.items():
        p = ROOT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    brand.tile_image(512).save(ROOT / "docs/brand/siftctx-logo-512.png", optimize=True)
    brand.tile_image(512).save(ROOT / "siftctx/app-icon.png", optimize=True)
    brand.tile_image(128).save(ROOT / "editors/vscode/icon.png", optimize=True)
    _icon_font(ROOT / "editors/vscode/media/siftctx.woff")
    _social_preview(ROOT / "docs/images/social-preview.png")
    print("Logo files written.")


if __name__ == "__main__":
    main()
