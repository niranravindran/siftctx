"""The Siftctx logo, defined once.

The mark is two bars that narrow into a dot: wide context sifted down to what
matters. It comes in two forms:

- the tile: the mark in white on an indigo gradient square, with a mint dot
  (app icon, dashboard, VS Code extension icon, Windows/Linux tray);
- the glyph: the mark alone in one colour (VS Code activity bar and status bar,
  macOS menu bar, where the system tints it).

`scripts/make_brand.py` writes every logo file in the repo from this module, and
the tray draws its icon from it at run time, so the geometry lives only here.
"""

from __future__ import annotations

from functools import lru_cache

INDIGO_LIGHT = "#6366f1"
INDIGO_DARK = "#3730a3"
MINT = "#5eead4"
WHITE = "#ffffff"
# UI colours derived from the logo (.claude/skills/siftctx-design/SKILL.md).
ACCENT = "#4f46e5"  # browser theme colour, primary buttons
PAGE_DARK = "#0b0c12"  # dark page background, installed-app splash

# Tile geometry on a 32-unit square.
TILE_RADIUS = 7.5
TILE_BARS = ((8.0, 24.0, 10.6), (11.5, 20.5, 16.0))  # (x0, x1, y) of each bar
TILE_BAR_WIDTH = 3.4
TILE_DOT = (16.0, 21.9, 2.2)  # (cx, cy, r)

# Glyph geometry on a 24-unit square (no tile, so the mark fills more of it).
GLYPH_BARS = ((3.0, 21.0, 6.0), (7.0, 17.0, 12.0))
GLYPH_BAR_WIDTH = 3.2
GLYPH_DOT = (12.0, 18.2, 2.5)


def _num(v: float) -> str:
    return f"{v:g}"


def tile_svg(gradient_id: str = "siftctx-g") -> str:
    """The tile as a self-contained SVG (32x32 viewBox)."""
    bars = "".join(f'<path d="M{_num(x0)} {_num(y)}H{_num(x1)}"/>' for x0, x1, y in TILE_BARS)
    cx, cy, r = TILE_DOT
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        f'<defs><linearGradient id="{gradient_id}" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{INDIGO_LIGHT}"/>'
        f'<stop offset="1" stop-color="{INDIGO_DARK}"/></linearGradient></defs>'
        f'<rect width="32" height="32" rx="{_num(TILE_RADIUS)}" fill="url(#{gradient_id})"/>'
        f'<g stroke="{WHITE}" stroke-width="{_num(TILE_BAR_WIDTH)}" stroke-linecap="round">'
        f"{bars}</g>"
        f'<circle cx="{_num(cx)}" cy="{_num(cy)}" r="{_num(r)}" fill="{MINT}"/>'
        "</svg>"
    )


def glyph_svg(color: str = "currentColor") -> str:
    """The one-colour mark as an SVG (24x24 viewBox)."""
    bars = "".join(f'<path d="M{_num(x0)} {_num(y)}H{_num(x1)}"/>' for x0, x1, y in GLYPH_BARS)
    cx, cy, r = GLYPH_DOT
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
        f'<g stroke="{color}" stroke-width="{_num(GLYPH_BAR_WIDTH)}" stroke-linecap="round">'
        f"{bars}</g>"
        f'<circle cx="{_num(cx)}" cy="{_num(cy)}" r="{_num(r)}" fill="{color}"/>'
        "</svg>\n"
    )


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _bar(draw, x0, x1, y, width, scale, fill):
    half = width / 2
    draw.rounded_rectangle(
        ((x0 - half) * scale, (y - half) * scale, (x1 + half) * scale, (y + half) * scale),
        radius=half * scale,
        fill=fill,
    )


def _dot(draw, cx, cy, r, scale, fill):
    draw.ellipse(
        ((cx - r) * scale, (cy - r) * scale, (cx + r) * scale, (cy + r) * scale), fill=fill
    )


@lru_cache(maxsize=8)
def _tile_background(size: int):
    """The gradient square with rounded corners, drawn at 4x and scaled down."""
    from PIL import Image, ImageDraw

    big = size * 4
    a, b = _rgb(INDIGO_LIGHT), _rgb(INDIGO_DARK)
    # Diagonal gradient: build one row/column ramp and let resize interpolate.
    ramp = Image.new("RGB", (2, 2))
    ramp.putdata([a, _mix(a, b, 0.5), _mix(a, b, 0.5), b])
    grad = ramp.resize((big, big), Image.Resampling.BILINEAR)
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, big - 1, big - 1), radius=TILE_RADIUS / 32 * big, fill=255
    )
    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    return out


def _mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=True))


def tile_image(size: int, mark: bool = True):
    """The tile as a Pillow RGBA image of `size` pixels; `mark=False` leaves it blank
    (the tray draws today's figure on it instead)."""
    from PIL import Image, ImageDraw

    img = _tile_background(size).copy()
    if mark:
        d = ImageDraw.Draw(img)
        scale = img.width / 32
        for x0, x1, y in TILE_BARS:
            _bar(d, x0, x1, y, TILE_BAR_WIDTH, scale, WHITE)
        _dot(d, *TILE_DOT, scale, MINT)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def glyph_image(size: int, color: str = "#000000"):
    """The one-colour mark as a Pillow RGBA image of `size` pixels."""
    from PIL import Image, ImageDraw

    big = size * 4
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    scale = big / 24
    for x0, x1, y in GLYPH_BARS:
        _bar(d, x0, x1, y, GLYPH_BAR_WIDTH, scale, color)
    _dot(d, *GLYPH_DOT, scale, color)
    return img.resize((size, size), Image.Resampling.LANCZOS)
