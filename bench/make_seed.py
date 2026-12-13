"""Build the benchmark's seed images. Run with the project environment:

    uv run bench/make_seed.py

Writes bench/images/<category>/seed_*.png (model input, 1024 x 1024) and, where
the image comes from a known SVG, bench/truth/<category>/seed_*.svg. Your own
images go in the same bench/images/<category>/ folders, under any other name.
"""

import math
import random
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import resvg_py
from PIL import Image

BENCH = Path(__file__).resolve().parent
SIZE = 1024
FONT = 'font-family="sans-serif"'


def svg(body, background="#ffffff"):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="{SIZE}" height="{SIZE}">'
        f'<rect width="512" height="512" fill="{background}"/>{body}</svg>'
    )


# --- Logos -----------------------------------------------------------------

LOGOS = {
    "wordmark": svg(
        '<circle cx="112" cy="256" r="64" fill="#1f6feb"/>'
        '<path d="M80 270 L112 212 L144 270 Z" fill="#ffffff"/>'
        f'<text x="200" y="278" {FONT} font-size="64" font-weight="700" fill="#0d1117">Nimbus</text>'
    ),
    "badge": svg(
        '<circle cx="256" cy="256" r="190" fill="#14532d"/>'
        '<circle cx="256" cy="256" r="160" fill="none" stroke="#fde68a" stroke-width="6"/>'
        '<path d="M256 130 L300 250 L256 226 L212 250 Z" fill="#fde68a"/>'
        f'<text x="256" y="322" {FONT} font-size="44" font-weight="700" text-anchor="middle" fill="#fde68a">PINE TRAIL</text>'
        f'<text x="256" y="364" {FONT} font-size="24" text-anchor="middle" fill="#fde68a">EST. 1987</text>'
    ),
    "monogram": svg(
        '<rect x="96" y="96" width="320" height="320" rx="56" fill="#7c3aed"/>'
        '<path d="M176 352 V160 H256 A56 56 0 0 1 256 272 H176 M256 272 L336 352" '
        'fill="none" stroke="#ffffff" stroke-width="36" stroke-linecap="round" stroke-linejoin="round"/>',
        background="#f5f3ff",
    ),
    "stacked": svg(
        '<rect x="176" y="96" width="160" height="40" rx="8" fill="#ef4444"/>'
        '<rect x="136" y="152" width="240" height="40" rx="8" fill="#f59e0b"/>'
        '<rect x="96" y="208" width="320" height="40" rx="8" fill="#10b981"/>'
        f'<text x="256" y="330" {FONT} font-size="56" font-weight="700" text-anchor="middle" fill="#111827">Strata</text>'
        f'<text x="256" y="376" {FONT} font-size="26" text-anchor="middle" fill="#6b7280">data platform</text>'
    ),
}

# --- Icons -----------------------------------------------------------------

STROKE = 'fill="none" stroke="#111827" stroke-width="28" stroke-linecap="round" stroke-linejoin="round"'

ICONS = {
    "home": svg(
        f'<path d="M80 256 L256 96 L432 256" {STROKE}/>'
        f'<path d="M128 224 V416 H384 V224" {STROKE}/>'
        f'<rect x="216" y="304" width="80" height="112" {STROKE}/>'
    ),
    "search": svg(
        f'<circle cx="224" cy="224" r="128" {STROKE}/>'
        f'<line x1="320" y1="320" x2="432" y2="432" {STROKE}/>'
    ),
    "settings": svg(
        '<g fill="#111827">'
        + "".join(
            f'<rect x="232" y="64" width="48" height="96" rx="12" transform="rotate({a} 256 256)"/>'
            for a in range(0, 360, 45)
        )
        + '</g><circle cx="256" cy="256" r="136" fill="#111827"/><circle cx="256" cy="256" r="60" fill="#ffffff"/>'
    ),
    "mail": svg(
        '<rect x="64" y="128" width="384" height="256" rx="32" fill="#2563eb"/>'
        '<path d="M96 168 L256 288 L416 168" fill="none" stroke="#ffffff" stroke-width="28" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
    ),
}

# --- Diagrams --------------------------------------------------------------

ARROW = (
    '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
    'orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 Z" fill="#334155"/></marker></defs>'
)


def box(x, y, w, h, label, fill="#e0f2fe", stroke="#0369a1", size=18):
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
        f'<text x="{x + w / 2}" y="{y + h / 2 + size / 3}" {FONT} font-size="{size}" text-anchor="middle" '
        f'fill="#0f172a">{label}</text>'
    )


def arrow(x1, y1, x2, y2):
    return f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#334155" stroke-width="2" marker-end="url(#arrow)"/>'


DIAGRAMS = {
    "flowchart": svg(
        ARROW
        + box(176, 32, 160, 48, "Start", "#dcfce7", "#15803d")
        + arrow(256, 80, 256, 118)
        + box(176, 120, 160, 48, "Load image")
        + arrow(256, 168, 256, 206)
        + '<path d="M256 208 L352 256 L256 304 L160 256 Z" fill="#fef9c3" stroke="#a16207" stroke-width="2"/>'
        f'<text x="256" y="262" {FONT} font-size="18" text-anchor="middle" fill="#0f172a">Valid SVG?</text>'
        + arrow(256, 304, 256, 342)
        + f'<text x="268" y="328" {FONT} font-size="14" fill="#334155">yes</text>'
        + box(176, 344, 160, 48, "Clean up")
        + arrow(256, 392, 256, 430)
        + box(176, 432, 160, 48, "Export", "#dcfce7", "#15803d")
        + arrow(352, 256, 418, 256)
        + f'<text x="372" y="248" {FONT} font-size="14" fill="#334155">no</text>'
        + box(420, 232, 80, 48, "Retry", "#fee2e2", "#b91c1c")
    ),
    "architecture": svg(
        ARROW
        + box(32, 216, 112, 80, "Client")
        + arrow(144, 256, 198, 256)
        + box(200, 216, 112, 80, "API gateway", "#ede9fe", "#6d28d9", 16)
        + arrow(312, 240, 366, 140)
        + arrow(312, 256, 366, 256)
        + arrow(312, 272, 366, 372)
        + box(368, 96, 120, 72, "Auth service", "#fef3c7", "#b45309", 16)
        + box(368, 220, 120, 72, "Job queue", "#fef3c7", "#b45309", 16)
        + box(368, 344, 120, 72, "Database", "#fee2e2", "#b91c1c", 16)
        + f'<text x="256" y="48" {FONT} font-size="24" font-weight="700" text-anchor="middle" fill="#0f172a">'
        "Service overview</text>"
    ),
    "orgchart": svg(
        box(196, 40, 120, 52, "Director", "#dbeafe", "#1d4ed8")
        + '<path d="M256 92 V140 M96 140 H416 M96 140 V180 M256 140 V180 M416 140 V180" fill="none" '
        'stroke="#334155" stroke-width="2"/>'
        + box(36, 180, 120, 52, "Design")
        + box(196, 180, 120, 52, "Engineering", size=16)
        + box(356, 180, 120, 52, "Research")
        + '<path d="M256 232 V280 M176 280 H336 M176 280 V320 M336 280 V320" fill="none" stroke="#334155" '
        'stroke-width="2"/>'
        + box(116, 320, 120, 52, "Platform", "#f1f5f9", "#475569")
        + box(276, 320, 120, 52, "Product", "#f1f5f9", "#475569")
    ),
    "sequence": svg(
        ARROW
        + "".join(
            box(x, 32, 112, 44, name, size=16)
            + f'<line x1="{x + 56}" y1="76" x2="{x + 56}" y2="470" stroke="#94a3b8" stroke-width="2" '
            'stroke-dasharray="6 6"/>'
            for x, name in ((40, "Browser"), (200, "Server"), (360, "Model"))
        )
        + "".join(
            arrow(x1, y, x2, y)
            + f'<text x="{(x1 + x2) / 2}" y="{y - 8}" {FONT} font-size="14" text-anchor="middle" fill="#0f172a">'
            f"{label}</text>"
            for x1, x2, y, label in (
                (96, 254, 140, "upload image"),
                (256, 414, 200, "generate"),
                (416, 258, 300, "SVG tokens"),
                (256, 98, 360, "preview"),
                (256, 98, 430, "final file"),
            )
        )
    ),
}

# --- Illustrations ---------------------------------------------------------

ILLUSTRATIONS = {
    "landscape": svg(
        '<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#38bdf8"/>'
        '<stop offset="1" stop-color="#fde68a"/></linearGradient></defs>'
        '<rect width="512" height="512" fill="url(#sky)"/>'
        '<circle cx="384" cy="136" r="48" fill="#fef08a"/>'
        '<path d="M0 360 L128 200 L224 320 L320 176 L512 368 V512 H0 Z" fill="#475569"/>'
        '<path d="M320 176 L352 208 L330 214 L310 200 L296 212 Z" fill="#f8fafc"/>'
        '<path d="M0 400 Q128 336 256 392 T512 384 V512 H0 Z" fill="#16a34a"/>'
        '<path d="M0 448 Q160 400 320 448 T512 440 V512 H0 Z" fill="#15803d"/>'
        + "".join(
            f'<path d="M{x} {y} l-18 44 h36 Z" fill="#14532d"/><rect x="{x - 3}" y="{y + 44}" width="6" height="12" '
            'fill="#78350f"/>'
            for x, y in ((80, 400), (120, 412), (400, 396), (440, 408))
        )
    ),
    "rocket": svg(
        '<circle cx="96" cy="96" r="3" fill="#fff"/><circle cx="420" cy="140" r="4" fill="#fff"/>'
        '<circle cx="360" cy="60" r="2" fill="#fff"/><circle cx="72" cy="330" r="3" fill="#fff"/>'
        '<circle cx="440" cy="380" r="2" fill="#fff"/>'
        '<g transform="rotate(35 256 256)">'
        '<path d="M256 72 C320 136 328 264 304 344 H208 C184 264 192 136 256 72 Z" fill="#e2e8f0"/>'
        '<path d="M256 72 C286 102 304 142 310 184 H202 C208 142 226 102 256 72 Z" fill="#ef4444"/>'
        '<circle cx="256" cy="232" r="32" fill="#38bdf8" stroke="#475569" stroke-width="8"/>'
        '<path d="M208 280 L152 368 L212 344 Z" fill="#ef4444"/><path d="M304 280 L360 368 L300 344 Z" fill="#ef4444"/>'
        '<path d="M224 344 H288 L272 432 L256 400 L240 432 Z" fill="#f59e0b"/></g>',
        background="#0f172a",
    ),
    "mug": svg(
        '<ellipse cx="256" cy="440" rx="176" ry="24" fill="#e7e5e4"/>'
        '<path d="M360 232 h28 a52 52 0 0 1 0 104 h-36" fill="none" stroke="#b45309" stroke-width="24"/>'
        '<path d="M136 184 H376 V352 A72 72 0 0 1 304 424 H208 A72 72 0 0 1 136 352 Z" fill="#f59e0b"/>'
        '<path d="M136 184 H376 V224 H136 Z" fill="#d97706"/>'
        '<ellipse cx="256" cy="184" rx="120" ry="20" fill="#78350f"/>'
        '<path d="M208 144 q-24 -32 0 -64 M256 136 q-24 -32 0 -64 M304 144 q-24 -32 0 -64" fill="none" '
        'stroke="#a8a29e" stroke-width="10" stroke-linecap="round"/>',
        background="#fafaf9",
    ),
    "cat": svg(
        '<path d="M144 200 L128 88 L224 152 Z" fill="#fb923c"/><path d="M368 200 L384 88 L288 152 Z" fill="#fb923c"/>'
        '<ellipse cx="256" cy="280" rx="152" ry="136" fill="#fb923c"/>'
        '<ellipse cx="256" cy="336" rx="72" ry="52" fill="#ffedd5"/>'
        '<ellipse cx="196" cy="252" rx="20" ry="28" fill="#1c1917"/><ellipse cx="316" cy="252" rx="20" ry="28" '
        'fill="#1c1917"/><circle cx="202" cy="242" r="6" fill="#fff"/><circle cx="322" cy="242" r="6" fill="#fff"/>'
        '<path d="M240 308 H272 L256 328 Z" fill="#be123c"/>'
        '<path d="M256 328 V348 M256 348 q-20 20 -40 4 M256 348 q20 20 40 4" fill="none" stroke="#1c1917" '
        'stroke-width="5" stroke-linecap="round"/>'
        '<path d="M172 320 H84 M176 340 L92 364 M340 320 H428 M336 340 L420 364" stroke="#1c1917" stroke-width="4" '
        'stroke-linecap="round"/>',
        background="#fef3c7",
    ),
}

# --- Sketches (wobbly hand-drawn lines; no clean source SVG is kept as truth) --


def wobble(points, rng, jitter=2.2, step=14):
    """Turn a polyline into a slightly shaky path, as if drawn by hand."""
    out = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        count = max(1, int(math.hypot(x2 - x1, y2 - y1) / step))
        for i in range(count):
            t = i / count
            out.append((x1 + (x2 - x1) * t + rng.uniform(-jitter, jitter),
                        y1 + (y2 - y1) * t + rng.uniform(-jitter, jitter)))
    out.append(points[-1])
    return "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in out)


def circle_points(cx, cy, r, turns=1.06):
    return [(cx + r * math.cos(a / 40 * math.tau), cy + r * math.sin(a / 40 * math.tau))
            for a in range(int(40 * turns) + 1)]


def sketch(shapes, seed):
    rng = random.Random(seed)
    paths = "".join(
        f'<path d="{wobble(points, rng)}" fill="none" stroke="#1f2937" stroke-width="{rng.choice((2.5, 3, 3.5))}" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
        for points in shapes
    )
    return svg(paths, background="#fbf8f1")


SKETCHES = {
    "house": sketch([
        [(120, 420), (120, 240), (392, 240), (392, 420), (120, 420)],
        [(96, 248), (256, 112), (416, 248)],
        [(224, 420), (224, 320), (288, 320), (288, 420)],
        [(152, 280), (200, 280), (200, 328), (152, 328), (152, 280)],
        [(312, 280), (360, 280), (360, 328), (312, 328), (312, 280)],
        [(336, 180), (336, 128), (368, 128), (368, 206)],
        [(40, 424), (472, 420)],
    ], 1),
    "face": sketch([
        circle_points(256, 256, 160),
        circle_points(200, 216, 18), circle_points(312, 216, 18),
        [(256, 240), (244, 292), (268, 292)],
        [(180, 320), (216, 352), (256, 362), (296, 352), (332, 320)],
        [(168, 176), (228, 164)], [(284, 164), (344, 176)],
    ], 2),
    "wireframe": sketch([
        [(64, 64), (448, 64), (448, 448), (64, 448), (64, 64)],
        [(64, 128), (448, 128)],
        [(88, 96), (168, 96)], [(336, 96), (424, 96)],
        [(88, 160), (240, 160), (240, 296), (88, 296), (88, 160)],
        [(88, 160), (240, 296)], [(240, 160), (88, 296)],
        [(272, 176), (424, 176)], [(272, 208), (424, 208)], [(272, 240), (384, 240)],
        [(272, 264), (352, 264), (352, 296), (272, 296), (272, 264)],
        [(88, 336), (424, 336)], [(88, 368), (424, 368)], [(88, 400), (320, 400)],
    ], 3),
    "graph": sketch([
        [(96, 80), (96, 416), (432, 416)],
        [(96, 80), (84, 100)], [(96, 80), (108, 100)],
        [(432, 416), (412, 404)], [(432, 416), (412, 428)],
        [(96, 380), (160, 320), (216, 340), (280, 220), (344, 250), (408, 130)],
        circle_points(160, 320, 7), circle_points(216, 340, 7), circle_points(280, 220, 7),
        circle_points(344, 250, 7), circle_points(408, 130, 7),
    ], 4),
}

# --- Charts (matplotlib; text kept as real <text> in the truth SVG) -----------


def charts():
    plt.rcParams.update({"svg.fonttype": "none", "font.size": 14, "font.family": "sans-serif"})
    figures = {}

    fig, ax = plt.subplots(figsize=(6, 6))
    ax.bar(["Q1", "Q2", "Q3", "Q4"], [42, 58, 51, 73], color=["#2563eb", "#16a34a", "#f59e0b", "#dc2626"])
    ax.set_title("Revenue by quarter")
    ax.set_ylabel("Revenue (thousands)")
    figures["bar"] = fig

    fig, ax = plt.subplots(figsize=(6, 6))
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"]
    ax.plot(months, [12, 18, 15, 24, 30, 28], marker="o", color="#2563eb", label="Signups")
    ax.plot(months, [8, 9, 14, 13, 19, 25], marker="s", color="#dc2626", label="Upgrades")
    ax.set_title("Monthly activity")
    ax.grid(True, alpha=0.3)
    ax.legend()
    figures["line"] = fig

    fig, ax = plt.subplots(figsize=(6, 6))
    ax.pie([45, 25, 20, 10], labels=["Chrome", "Safari", "Firefox", "Other"], autopct="%d%%",
           colors=["#2563eb", "#16a34a", "#f59e0b", "#94a3b8"], startangle=90)
    ax.set_title("Browser share")
    figures["pie"] = fig

    fig, ax = plt.subplots(figsize=(6, 6))
    rng = random.Random(7)
    xs = [rng.uniform(0, 10) for _ in range(40)]
    ax.scatter(xs, [x * 1.8 + rng.gauss(0, 2) for x in xs], color="#7c3aed", alpha=0.8)
    ax.set_title("Latency against load")
    ax.set_xlabel("Requests per second")
    ax.set_ylabel("Latency (ms)")
    figures["scatter"] = fig
    return figures


# --- Photos (bundled scikit-image samples, as a known-hard control) -----------


def photos():
    from skimage import data

    found = {}
    for name in ("coffee", "chelsea"):
        try:
            found[name] = Image.fromarray(getattr(data, name)())
        except Exception as error:  # sample not bundled and no network
            print(f"skipping photo {name}: {error}")
    return found


def main():
    written = 0
    sets = {"logos": LOGOS, "icons": ICONS, "diagrams": DIAGRAMS, "illustrations": ILLUSTRATIONS}
    for category, items in sets.items():
        (BENCH / "images" / category).mkdir(parents=True, exist_ok=True)
        (BENCH / "truth" / category).mkdir(parents=True, exist_ok=True)
        for name, markup in items.items():
            (BENCH / "truth" / category / f"seed_{name}.svg").write_text(markup, encoding="utf-8")
            png = resvg_py.svg_to_bytes(svg_string=markup, width=SIZE, height=SIZE)
            (BENCH / "images" / category / f"seed_{name}.png").write_bytes(bytes(png))
            written += 1

    (BENCH / "images" / "sketches").mkdir(parents=True, exist_ok=True)
    for name, markup in SKETCHES.items():
        png = resvg_py.svg_to_bytes(svg_string=markup, width=SIZE, height=SIZE)
        (BENCH / "images" / "sketches" / f"seed_{name}.png").write_bytes(bytes(png))
        written += 1

    (BENCH / "images" / "charts").mkdir(parents=True, exist_ok=True)
    (BENCH / "truth" / "charts").mkdir(parents=True, exist_ok=True)
    for name, fig in charts().items():
        fig.savefig(BENCH / "truth" / "charts" / f"seed_{name}.svg")
        fig.savefig(BENCH / "images" / "charts" / f"seed_{name}.png", dpi=SIZE / 6)
        plt.close(fig)
        written += 1

    (BENCH / "images" / "photos").mkdir(parents=True, exist_ok=True)
    for name, image in photos().items():
        image.save(BENCH / "images" / "photos" / f"seed_{name}.jpg", quality=92)
        written += 1

    print(f"wrote {written} seed images under {BENCH / 'images'}")


if __name__ == "__main__":
    main()
