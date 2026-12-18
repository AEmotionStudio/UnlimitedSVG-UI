"""The Æmotion Studio mark and the UnlimitedSVG-UI wordmark, as terminal text.

MARK and MARK_SMALL come from docs/aemotion-studio-logo.png through
scripts/make_logo.py (32 columns at threshold 80, 24 at 100). They are kept here
as text so starting UnlimitedSVG-UI never reads the picture.
"""

from rich.text import Text

MARK = """\
         ▄▄██████████▄▄
      ▗▟█▛▀▘        ▝▀██▙▖
    ▗▟█▛▘ ▗▄▄▄▄▄▄▄▄▄▄▄▄███▙
   ▗██▘   ███▛▜█████████████▖
  ▗██▘   ▟██▛ ▐███        ▝██
  ▐█▌   ▟██▛  ▐███         ▜█▌
  ██▌  ▟██▛   ▐███████████▌▐█▙
  ██▌ ▟███    ▐███▀▀▀▀▀▀▀▀▘▐█▛
  ▐█▙▟████████████         ▟█▌
   █████▀▀▀▀▀▀▜███        ▗██
   ▝███▘      ▐█████████████▘
     ▜█▙▖     ▝▀▀▀▀▀▀▀▀███▛
      ▝▜██▄▄        ▄▄██▀▘
         ▀▀▜████████▛▀▘""".splitlines()

MARK_SMALL = """\
         ▄▄▄▄▄▖
     ▗▄█▛▀▀▀▀▀▀▜█▄▖
   ▗▟█▀ ▄▄▄▄▄▄▄▄▄██▙▖
  ▗█▛  ▟██▀███▀▀▀▀▜██▖
  █▛  ▟██▘ ██▌      ▜█
 ▐█▌ ▗██▘  ███▄▄▄▄▄▟ █▌
 ▐█▌▄██▙▄▄▄██▛▀▀▀▀▀▀▐█▌
  █▙██▛▀▀▀▜██▌      ▟█
  ▝██▛     ███▄▄▄▄▟██▘
   ▝▜█▄    ▀▀▀▀▀▀██▛▘
     ▝▀██▄▄▄▄▄▄██▀▘
         ▝▀▀▀▀▘""".splitlines()

_LETTERS = {
    "u": ("█   █", "█   █", "▀▄▄▄▀"),
    "s": ("▄▀▀▀▘", "▝▀▀▀▄", "▀▀▀▀ "),
    "v": ("█   █", "▝▙ ▟▘", " ▝█▘ "),
    "g": ("▄▀▀▀▘", "█ ▀▜▌", "▝▀▀▀▘"),
    "-": ("   ", "▄▄▄", "   "),
    "i": ("▀", "█", "█"),
}
# The whole name is too wide beside the mark, so the banner writes it out underneath.
WORDMARK = ["  ".join(_LETTERS[letter][row] for letter in "svg-ui") for row in range(3)]

STUDIO = "Æmotion Studio"
# Violet, blue, cyan.
STOPS = ((0x8B, 0x5C, 0xF6), (0x3B, 0x82, 0xF6), (0x22, 0xD3, 0xEE))


def colour_at(fraction, stops=STOPS):
    """The gradient's colour at 0..1, as #rrggbb."""
    fraction = min(max(fraction, 0.0), 1.0) * (len(stops) - 1)
    index = min(int(fraction), len(stops) - 2)
    part = fraction - index
    start, end = stops[index], stops[index + 1]
    return "#" + "".join(f"{round(a + (b - a) * part):02x}" for a, b in zip(start, end))


def gradient(lines, stops=STOPS, width=None):
    """Lines of art as one Text, coloured left to right with a slight tilt downward."""
    width = width or max((len(line) for line in lines), default=1)
    height = max(len(lines), 1)
    text = Text(no_wrap=True, overflow="crop")
    for row, line in enumerate(lines):
        for column, char in enumerate(line.ljust(width)):
            if char == " ":
                text.append(" ")
            else:
                text.append(char, style=colour_at(0.8 * column / width + 0.2 * row / height, stops))
        if row < len(lines) - 1:
            text.append("\n")
    return text
