"""Image compression: downscale oversized images before they're sent.

Providers bill images by pixel count (Anthropic: about width × height / 750
tokens, after scaling the long edge to at most 1568 px). Sending a 4K
screenshot costs the same as sending it already downscaled, but uses more
bandwidth, and some providers bill the full size. Siftctx resizes images whose
long edge is over `max_edge` and re-encodes them, keeping whichever of PNG or
JPEG is smaller (PNG for transparency).

Needs Pillow, which comes with siftctx; without it images are left alone.
Image compression is not reversible: the model only sees the smaller image.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass


@dataclass
class ImageResult:
    data: str  # base64
    media_type: str
    tokens_before: int
    tokens_after: int


def image_tokens(width: int, height: int) -> int:
    return max(1, (width * height) // 750)


def available() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def shrink(b64: str, media_type: str, max_edge: int = 1568) -> ImageResult | None:
    """Return a smaller version of a base64 image, or None if it's already small enough."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        raw = base64.b64decode(b64, validate=False)
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        return None
    w, h = img.size
    if max(w, h) <= max_edge:
        return None
    scale = max_edge / max(w, h)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    if getattr(img, "n_frames", 1) > 1:
        return None  # leave animations alone
    resized = img.convert("RGBA" if _has_alpha(img) else "RGB").resize(size, Image.LANCZOS)

    candidates: list[tuple[bytes, str]] = []
    buf = io.BytesIO()
    # Not optimize=True: it takes 4-6x longer (over half a second for a large
    # screenshot, while the request waits) for a file only a few percent smaller.
    resized.save(buf, format="PNG")
    candidates.append((buf.getvalue(), "image/png"))
    if not _has_alpha(resized):
        buf = io.BytesIO()
        resized.save(buf, format="JPEG", quality=85, optimize=True)
        candidates.append((buf.getvalue(), "image/jpeg"))
    data, kind = min(candidates, key=lambda c: len(c[0]))
    return ImageResult(
        base64.b64encode(data).decode("ascii"),
        kind,
        image_tokens(w, h),
        image_tokens(*size),
    )


def _has_alpha(img) -> bool:
    return img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)


def parse_data_url(url: str) -> tuple[str, str] | None:
    if not url.startswith("data:") or ";base64," not in url:
        return None
    head, data = url.split(";base64,", 1)
    return head[len("data:") :], data
