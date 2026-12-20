"""Draw docs/images/social-preview.png (1280x640) for GitHub's social preview.

macOS only (uses system fonts). Run: uv run python scripts/social_preview.py
Upload the result in the repository's Settings > General > Social preview.
The headline must match `siftctx bench` with exact counts (siftctx[all]).
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "docs/images/social-preview.png"
SANS = "/System/Library/Fonts/HelveticaNeue.ttc"
MONO = "/System/Library/Fonts/Menlo.ttc"

W, H = 1280, 640
BG, FG, DIM, ACCENT = "#0d1117", "#f0f6fc", "#8b949e", "#58a6ff"


def font(path: str, size: int, index: int = 0) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size, index=index)


def main() -> None:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    x = 96
    d.rectangle((x, 150, x + 12, 270), fill=ACCENT)
    d.text((x + 44, 140), "Siftctx", font=font(SANS, 120, index=1), fill=FG)
    d.text(
        (x + 44, 300),
        "Compress coding agents' tool output. Local, open source.",
        font=font(SANS, 40),
        fill=FG,
    )
    d.text((x + 44, 410), "Build log: 145,062 → 1,159 tokens", font=font(MONO, 44), fill=ACCENT)
    d.text((x + 44, 474), "siftctx bench", font=font(MONO, 26), fill=DIM)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, optimize=True)
    print(OUT)


if __name__ == "__main__":
    main()
