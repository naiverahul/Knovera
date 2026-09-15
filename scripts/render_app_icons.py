#!/usr/bin/env python3
"""Render YTNA Chrome-app / PWA icons (Clay stacked tiles + mark).

Excel-style stacked tiles in Clay terracotta, charcoal badge.
Run: .venv/bin/python scripts/render_app_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "core" / "static" / "core" / "icons"

# DESIGN.md clay tokens
CLAY = (180, 106, 70)  # #b46a46
CLAY_LIGHT = (201, 132, 90)
CLAY_PALE = (234, 214, 199)  # --surface-2
CLAY_DEEP = (122, 68, 44)
INK = (43, 33, 28)  # #2b211c
CREAM = (250, 246, 240)  # --bg
PAPER = (255, 248, 241)  # --surface-warm

HI = 2048
_FONT_CANDIDATES = (
    ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 0),
    ("/System/Library/Fonts/Helvetica.ttc", 1),
    ("/Library/Fonts/Arial Unicode.ttf", 0),
)


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path, index in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size=size, index=index)
        except OSError:
            continue
    return ImageFont.load_default()


def _rr(draw: ImageDraw.ImageDraw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def _capsule(draw: ImageDraw.ImageDraw, a, b, width, fill):
    draw.line([a, b], fill=fill, width=width)
    r = width / 2
    for x, y in (a, b):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _draw_k_geo(draw: ImageDraw.ImageDraw, x, y, h, fill):
    stem_x = x + h * 0.28
    top, bot = y + h * 0.22, y + h * 0.78
    mid_y = (top + bot) / 2
    thick = max(3, int(h * 0.13))
    right = x + h * 0.74
    _capsule(draw, (stem_x, top), (stem_x, bot), thick, fill)
    _capsule(draw, (stem_x, mid_y), (right, top + thick * 0.15), thick, fill)
    _capsule(draw, (stem_x, mid_y), (right, bot - thick * 0.15), thick, fill)


def _draw_k(im: Image.Image, x, y, h, fill):
    draw = ImageDraw.Draw(im)
    font = _font(int(h * 0.72))
    if isinstance(font, ImageFont.FreeTypeFont):
        draw.text((x + h / 2, y + h / 2 - h * 0.02), "K", font=font, fill=fill, anchor="mm")
        return
    _draw_k_geo(draw, x, y, h, fill)


def render_mark(size: int, *, maskable: bool = False, simple: bool = False) -> Image.Image:
    bg = CLAY if (maskable or simple) else CREAM
    canvas = Image.new("RGBA", (HI, HI), (*bg, 255))

    if simple:
        pad = HI * 0.06
        layer = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        _rr(d, (pad, pad, HI - pad, HI - pad), HI * 0.22, CLAY)
        canvas = Image.alpha_composite(canvas, layer)
        _draw_k(canvas, HI * 0.18, HI * 0.16, HI * 0.64, PAPER)
        return canvas.resize((size, size), Image.Resampling.LANCZOS)

    # Excel construction: overlapping squircles, glyph badge bottom-left.
    # Maskable keeps the stack inside the centre 80%.
    inset = HI * 0.14 if maskable else HI * 0.07
    tile = (HI - inset * 2) * 0.78
    radius = tile * 0.24
    shift = tile * 0.11

    front = (inset, inset + shift * 2, inset + tile, inset + shift * 2 + tile)
    mid = (inset + shift, inset + shift, inset + shift + tile, inset + shift + tile)
    back = (inset + shift * 2, inset, inset + shift * 2 + tile, inset + tile)

    shadow = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    _rr(
        sd,
        (front[0] + HI * 0.015, front[1] + HI * 0.03, front[2] + HI * 0.015, front[3] + HI * 0.03),
        radius,
        (43, 33, 28, 55),
    )
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(int(HI * 0.03))))

    sheets = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheets)
    _rr(d, back, radius, CLAY_PALE)
    _rr(d, mid, radius, CLAY_LIGHT)
    _rr(d, front, radius, CLAY)
    canvas = Image.alpha_composite(canvas, sheets)

    hi = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi)
    fx0, fy0, fx1, fy1 = front
    _rr(
        hd,
        (fx0 + tile * 0.06, fy0 + tile * 0.05, fx1 - tile * 0.06, fy0 + tile * 0.20),
        radius * 0.4,
        (255, 255, 255, 32),
    )
    canvas = Image.alpha_composite(canvas, hi)

    bs = tile * 0.46
    bx = fx0 + tile * 0.07
    by = fy1 - bs - tile * 0.07
    badge = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    _rr(bd, (bx, by, bx + bs, by + bs), bs * 0.22, INK)
    canvas = Image.alpha_composite(canvas, badge)
    _draw_k(canvas, bx, by, bs, PAPER)

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    jobs = {
        "favicon-16.png": render_mark(16, simple=True),
        "favicon-32.png": render_mark(32, simple=True),
        "apple-touch-icon.png": render_mark(180),
        "icon-192.png": render_mark(192),
        "icon-512.png": render_mark(512),
        "icon-512-maskable.png": render_mark(512, maskable=True),
    }
    for name, im in jobs.items():
        path = OUT / name
        im.convert("RGB").save(path, "PNG", optimize=True)
        print(f"wrote {path.relative_to(ROOT)} {im.size}")

    rgb32 = jobs["favicon-32.png"].convert("RGB")
    ico_path = OUT / "favicon.ico"
    rgb32.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32)])
    print(f"wrote {ico_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
