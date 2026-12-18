"""Draw the integration's brand icons: a four-antenna router with an update badge.

Original artwork in GL.iNet's palette (graphite grey, green accent); it doesn't
use GL.iNet's logo. Writes icon.png (256 px), icon@2x.png (512 px) and lighter
dark_ variants for dark themes into the given directory.
"""

from pathlib import Path
import sys

from PIL import Image, ImageDraw

S = 4096  # supersampled canvas (1024 design units x 4)
U = S / 1024

GREEN = (9, 153, 68, 255)  # GL.iNet's accent green
WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)
# prefix: (body, status LEDs)
VARIANTS = {
    "": ((88, 88, 90, 255), WHITE),  # GL.iNet logo graphite
    "dark_": ((178, 178, 182, 255), (40, 40, 42, 255)),  # lighter, for dark themes
}


def box(x0, y0, x1, y1):
    return [x0 * U, y0 * U, x1 * U, y1 * U]


def draw(body: tuple[int, int, int, int], led: tuple[int, int, int, int]) -> Image.Image:
    img = Image.new("RGBA", (S, S), CLEAR)
    d = ImageDraw.Draw(img)

    # Four antennas, like the Flint 2
    for x in (150, 300, 604, 754):
        d.rounded_rectangle(box(x - 32, 250, x + 32, 560), radius=32 * U, fill=body)
    # Wi-Fi symbol between the middle antennas
    cx, cy = 452, 485
    for r in (82, 160):
        d.arc(box(cx - r, cy - r, cx + r, cy + r), start=228, end=312, fill=body, width=int(40 * U))
    d.ellipse(box(cx - 30, cy - 30, cx + 30, cy + 30), fill=body)
    # Body and status LEDs
    d.rounded_rectangle(box(70, 540, 834, 830), radius=80 * U, fill=body)
    for x in (205, 325, 445):
        d.ellipse(box(x - 36, 685 - 36, x + 36, 685 + 36), fill=led)

    # Update badge: a transparent gap ring, then a green disc with an up arrow
    bx, by, br, gap = 780, 780, 205, 42
    d.ellipse(box(bx - br - gap, by - br - gap, bx + br + gap, by + br + gap), fill=CLEAR)
    d.ellipse(box(bx - br, by - br, bx + br, by + br), fill=GREEN)
    d.polygon(
        [
            (bx * U, (by - 130) * U),
            ((bx + 112) * U, (by - 10) * U),
            ((bx - 112) * U, (by - 10) * U),
        ],
        fill=WHITE,
    )
    d.rounded_rectangle(box(bx - 40, by - 30, bx + 40, by + 125), radius=14 * U, fill=WHITE)

    # Trim to the content and centre it on a square canvas.
    img = img.crop(img.getbbox())
    side = max(img.size)
    square = Image.new("RGBA", (side, side), CLEAR)
    square.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
    return square


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for prefix, (body, led) in VARIANTS.items():
        square = draw(body, led)
        for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
            square.resize((size, size), Image.LANCZOS).save(out / f"{prefix}{name}", optimize=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
