"""Draw the app icons (static/hub/icon-*.png) from the favicon's house shape.

    uv run python scripts/make-icons.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

TEAL, PAPER = "#0F766E", "#FFFDFA"
HOUSE = [(8, 15.5), (16, 9), (24, 15.5), (24, 24), (18.5, 24), (18.5, 19), (13.5, 19), (13.5, 24), (8, 24)]
OUT = Path(__file__).resolve().parent.parent / "static" / "hub"


def draw(size, *, rounded, scale):
    big = size * 4  # draw large, then downsample for smooth edges
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if rounded:
        d.rounded_rectangle([0, 0, big - 1, big - 1], radius=big // 4, fill=TEAL)
    else:
        d.rectangle([0, 0, big, big], fill=TEAL)
    unit = big / 32 * scale
    off = big / 2 - 16 * unit
    d.polygon([(off + x * unit, off + (y - 0.5) * unit) for x, y in HOUSE], fill=PAPER)
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    draw(192, rounded=True, scale=1).save(OUT / "icon-192.png")
    draw(512, rounded=True, scale=1).save(OUT / "icon-512.png")
    # Maskable: full bleed, house inside the 80% safe zone.
    draw(512, rounded=False, scale=0.8).save(OUT / "icon-maskable-512.png")
    # iOS rounds the corners itself and dislikes transparency.
    draw(180, rounded=False, scale=0.85).convert("RGB").save(OUT / "apple-touch-icon.png")
    print("wrote icons to", OUT)
