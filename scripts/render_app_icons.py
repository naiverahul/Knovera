#!/usr/bin/env python3
"""Render YTNA AI Chrome-app / PWA icons.

Matches live Stockflow chrome (base.html): black titlebar, Apple blue accent
#0071e3, white/gray surfaces, continuous squircle radius.
Run: .venv/bin/python scripts/render_app_icons.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "core" / "static" / "core" / "icons"

# Live tokens from core/templates/core/base.html
INK = (0, 0, 0)  # --ink-canvas
GRAPHITE = (39, 39, 41)  # --graphite
BLUE = (0, 113, 227)  # --accent #0071e3
BLUE_DEEP = (0, 102, 204)  # --accent-active
BLUE_SOFT = (41, 151, 255)  # --link-bright
WHITE = (255, 255, 255)
SURFACE = (245, 245, 247)  # --surface
FG = (29, 29, 31)  # --fg

HI = 2048
_FONT_CANDIDATES = (
    ("/System/Library/Fonts/SFNSRounded.ttf", 0),
    ("/System/Library/Fonts/SFNS.ttf", 0),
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


def _draw_y_geo(draw: ImageDraw.ImageDraw, x, y, h, fill):
    """Geometric Y when no TrueType font is available."""
    cx = x + h * 0.5
    thick = max(3, int(h * 0.14))
    top = y + h * 0.22
    fork = y + h * 0.48
    bot = y + h * 0.78
    left = x + h * 0.22
    right = x + h * 0.78
    _capsule(draw, (left, top), (cx, fork), thick, fill)
    _capsule(draw, (right, top), (cx, fork), thick, fill)
    _capsule(draw, (cx, fork), (cx, bot), thick, fill)


def _draw_y(im: Image.Image, x, y, h, fill):
    draw = ImageDraw.Draw(im)
    font = _font(int(h * 0.72))
    if isinstance(font, ImageFont.FreeTypeFont):
        draw.text((x + h / 2, y + h / 2 - h * 0.03), "Y", font=font, fill=fill, anchor="mm")
        return
    _draw_y_geo(draw, x, y, h, fill)


def _squircle(canvas: Image.Image, fill, *, inset: float = 0.0) -> None:
    layer = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pad = HI * inset
    # Continuous corner ≈ Apple app-icon proportion
    _rr(d, (pad, pad, HI - pad, HI - pad), HI * 0.223, fill)
    canvas.alpha_composite(layer)


def render_mark(size: int, *, maskable: bool = False, simple: bool = False) -> Image.Image:
    # Transparent outside for simple favicons; solid black plate for app icons.
    if simple:
        canvas = Image.new("RGBA", (HI, HI), (*BLUE, 255))
        _squircle(canvas, BLUE, inset=0.06)
        # Rebuild on transparent then blue plate so corners are clean when resized small
        canvas = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
        plate = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
        _squircle(plate, BLUE, inset=0.06)
        canvas = Image.alpha_composite(canvas, plate)
        _draw_y(canvas, HI * 0.16, HI * 0.14, HI * 0.68, WHITE)
        return canvas.resize((size, size), Image.Resampling.LANCZOS)

    # Full app icon: black squircle (titlebar ink) + white Y + blue AI spark
    canvas = Image.new("RGBA", (HI, HI), (*SURFACE, 255) if not maskable else (*INK, 255))
    inset = 0.12 if maskable else 0.0

    if not maskable:
        # Soft drop under the plate (border/tone elevation language)
        shadow = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        _rr(
            sd,
            (HI * 0.08, HI * 0.10, HI * 0.92, HI * 0.94),
            HI * 0.20,
            (0, 0, 0, 40),
        )
        canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(int(HI * 0.04))))

    plate = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    _squircle(plate, INK, inset=inset)
    canvas = Image.alpha_composite(canvas, plate)

    # Letter Y
    glyph_box = HI * (0.62 if maskable else 0.68)
    gx = (HI - glyph_box) / 2
    gy = HI * (0.14 if maskable else 0.12)
    _draw_y(canvas, gx, gy, glyph_box, WHITE)

    # Blue AI spark — bottom-right punctuation (accent budget: one blue mark)
    spark_r = HI * (0.055 if maskable else 0.06)
    sx = HI * (0.72 if maskable else 0.74)
    sy = HI * (0.72 if maskable else 0.74)
    spark = Image.new("RGBA", (HI, HI), (0, 0, 0, 0))
    sp = ImageDraw.Draw(spark)
    sp.ellipse((sx - spark_r, sy - spark_r, sx + spark_r, sy + spark_r), fill=(*BLUE, 255))
    # Inner bright rim
    sp.ellipse(
        (sx - spark_r * 0.45, sy - spark_r * 0.45, sx + spark_r * 0.45, sy + spark_r * 0.45),
        fill=(*BLUE_SOFT, 255),
    )
    canvas = Image.alpha_composite(canvas, spark)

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
        # Preserve alpha for favicons; solid RGB for installable icons.
        if name.startswith("favicon"):
            im.save(path, "PNG", optimize=True)
        else:
            im.convert("RGB").save(path, "PNG", optimize=True)
        print(f"wrote {path.relative_to(ROOT)} {im.size}")

    # ICO from solid blue simple mark
    rgb32 = jobs["favicon-32.png"].convert("RGBA")
    ico_path = OUT / "favicon.ico"
    rgb32.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32)])
    print(f"wrote {ico_path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
