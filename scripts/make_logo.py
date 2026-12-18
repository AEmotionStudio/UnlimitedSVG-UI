"""Render the Æmotion Studio mark as terminal text, for src/unlimitedsvg_ui/console/logo.py.

    .venv/bin/python scripts/make_logo.py [WIDTH] [THRESHOLD]

Each character is a 2 x 2 block of quadrants (▘▝▀▖▌▞▛▗▚▐▜▄▙▟█), and a terminal
cell is about twice as tall as wide, so WIDTH columns take WIDTH / 2 rows. Only
near-black ink counts, so the grey hatching inside the ring drops out. Paste the
output into logo.py and tidy any stray quadrant by hand.
"""

import sys
from pathlib import Path

from PIL import Image

LOGO = Path(__file__).resolve().parents[1] / "docs" / "aemotion-studio-logo.png"
QUADRANTS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"     # index: 1 top left, 2 top right, 4 bottom left, 8 bottom right


def render(width=32, threshold=70, path=LOGO):
    rows = width // 2
    image = Image.open(path).convert("L").resize((width * 2, rows * 2), Image.BOX)
    lines = []
    for y in range(0, rows * 2, 2):
        line = ""
        for x in range(0, width * 2, 2):
            bits = 0
            for bit, (dx, dy) in enumerate(((0, 0), (1, 0), (0, 1), (1, 1))):
                if image.getpixel((x + dx, y + dy)) < threshold:
                    bits |= 1 << bit
            line += QUADRANTS[bits]
        lines.append(line.rstrip())
    while lines and not lines[-1]:
        lines.pop()
    return lines


if __name__ == "__main__":
    width = int(sys.argv[1]) if len(sys.argv) > 1 else 32
    threshold = int(sys.argv[2]) if len(sys.argv) > 2 else 70
    print("\n".join(render(width, threshold)))
