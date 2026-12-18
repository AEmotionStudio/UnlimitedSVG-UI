"""Tests for the parts that do not need the model. Fixtures are real model outputs from the benchmark."""

from pathlib import Path
from xml.etree import ElementTree

import pytest
from PIL import Image

from unlimitedsvg_ui import clean, convert, loops, prepare, repair, score

FIXTURES = Path(__file__).parent / "fixtures"
SVG_OPEN = '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">'


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- loops -----------------------------------------------------------------

def test_exact_loop_is_detected():
    assert loops.looping(fixture("loop_exact.txt"))


def test_counting_loop_is_detected():
    text = fixture("loop_counting_tail.txt")
    assert loops.tail_period(text, max_period=1600, min_repeats=8, min_span=600) is None
    assert loops.looping(text)


@pytest.mark.parametrize("name", ["flowchart.svg", "bar_chart.svg"])
def test_healthy_output_is_never_flagged_while_streaming(name):
    text = fixture(name)
    assert not any(loops.looping(text[:end]) for end in range(200, len(text) + 1, 100))


def test_unrelated_numbers_are_not_a_counting_loop():
    assert not loops.drifting_numbers(" ".join(str((i * 37) % 101) for i in range(400)))


def test_trim_loop_keeps_one_copy():
    unit = '<path d="M1 2H3V4Z"/>\n'
    trimmed = loops.trim_loop("<svg>" + unit * 40)
    assert trimmed.count(unit) <= 2 and trimmed.startswith("<svg>")


# --- repair ----------------------------------------------------------------

def test_intact_svg_is_extracted_unchanged():
    svg = fixture("flowchart.svg")
    assert repair.recover("noise " + svg + " trailing") == (svg, False)


def test_truncated_svg_is_closed():
    cut = SVG_OPEN + '<g id="a"><rect width="5" height="5"/><text x="1">Hi</text><path d="M0 0 L5 5" fill="#f'
    svg, repaired = repair.recover(cut)
    assert repaired and svg.endswith("</text></g></svg>") and repair.parses(svg)


def test_looped_output_is_trimmed_and_closed():
    svg, repaired = repair.recover(fixture("loop_exact.txt"))
    assert repaired and repair.parses(svg)
    assert svg.count('d="M800 445H949L945 455H803Z"') <= 2


def test_duplicate_attribute_is_dropped():
    bad = SVG_OPEN + '<path fill="#dce5a3" opacity=".65" d="M0 0H4V2H0Z" opacity=".35"/></svg>'
    svg, repaired = repair.recover(bad)
    assert repaired and 'opacity=".65"' in svg and 'opacity=".35"' not in svg


def test_missing_opening_tag_is_supplied():
    svg, repaired = repair.recover(fixture("missing_header.txt"))
    assert repaired and svg.startswith(repair.SVG_HEADER) and repair.parses(svg)


def test_text_without_svg_is_rejected():
    assert repair.recover("I cannot draw that. a < b") == (None, True)


# --- clean -----------------------------------------------------------------

def test_plain_rectangle_path():
    assert clean.rect_from_path("M164 479H316V896H164Z") == {"x": "164", "y": "479", "width": "152", "height": "417"}
    assert clean.rect_from_path("M0 0V10H20V0Z") == {"x": "0", "y": "0", "width": "20", "height": "10"}


def test_rounded_rectangle_path():
    d = ("M369 64H655C665 64 671 71 671 81V143C671 153 665 160 655 160H369C359 160 352 153 352 143"
         "V81C352 71 359 64 369 64Z")
    box = clean.rect_from_path(d)
    assert box["x"] == "352" and box["y"] == "64" and box["width"] == "319" and box["height"] == "96"
    assert 15 <= float(box["rx"]) <= 18


@pytest.mark.parametrize("d", [
    "M510 120H514V200H526L512 228 498 200H510Z",   # an arrow
    "M512 404 704 512 512 610 320 512Z",           # a diamond
    "M0 0H10V10H5Z",                               # does not return to its start column
    "m0 0h10v10h-10z",                             # relative commands are left alone
    "",
])
def test_other_paths_are_not_rectangles(d):
    assert clean.rect_from_path(d) is None


def test_clean_keeps_the_picture_and_the_structure():
    original = fixture("flowchart.svg")
    cleaned, notes = clean.clean(original)
    assert "<rect" in cleaned and "data-ocr" not in cleaned and notes
    assert score.same_picture(original, cleaned)
    ids = lambda text: [e.get("id") for e in ElementTree.fromstring(text).iter() if e.get("id")]  # noqa: E731
    assert ids(cleaned) == ids(original)
    assert "ns0:" not in cleaned


def test_crop_to_content_trims_padding_for_wide_images():
    svg = SVG_OPEN + '<rect width="1024" height="1024" fill="#fff"/></svg>'
    cropped, changed = clean.crop_to_content(svg, 2000, 1000)
    root = ElementTree.fromstring(cropped)
    assert changed and root.get("viewBox") == "0 256 1024 512" and root.get("height") == "512"
    assert clean.crop_to_content(svg, 800, 800) == (svg, False)


# --- score -----------------------------------------------------------------

def test_score_is_high_for_a_faithful_svg_and_flags_a_missing_part():
    reference = Image.open(FIXTURES / "flowchart.png")
    svg = fixture("flowchart.svg")
    good = score.compare(svg, reference)
    assert good.ssim > 0.95 and not good.flagged

    root = ElementTree.fromstring(svg)
    for group in list(root):
        if group.get("id") in ("start", "load-image"):
            root.remove(group)
    damaged = score.compare(ElementTree.tostring(root, encoding="unicode"), reference)
    assert damaged.ssim < good.ssim and damaged.flagged
    assert all(row <= 3 for _, row in damaged.flagged)   # the removed boxes are in the top half
    assert damaged.difference.size == damaged.rendered.size


# --- convert, with a scripted engine ------------------------------------------

class FakeEngine:
    """Replays one scripted output per attempt, in small pieces like a stream."""

    def __init__(self, *outputs, tokens=None):
        self.outputs = list(outputs)
        self.tokens = list(tokens or [])
        self.temperatures = []
        self.last_tokens = None

    def stream(self, image, temperature=0.0, max_tokens=30000):
        self.temperatures.append(temperature)
        text = self.outputs.pop(0)
        self.last_tokens = self.tokens.pop(0) if self.tokens else None
        for start in range(0, len(text), 16):
            yield text[start:start + 16]


@pytest.fixture
def flowchart_image():
    return prepare.load(FIXTURES / "flowchart.png")


def test_convert_accepts_a_good_first_attempt(flowchart_image):
    engine = FakeEngine(fixture("flowchart.svg"))
    seen = []
    result = convert.convert(flowchart_image, engine, on_text=seen.append)
    assert result.ok and engine.temperatures == [0.0] and not result.warnings
    assert result.ssim > 0.95 and "<rect" in result.svg and seen


def test_convert_retries_after_a_loop(flowchart_image):
    looped = fixture("flowchart.svg")[:900] + '<path d="M1 2H3V4H1Z"/>\n' * 400
    engine = FakeEngine(looped, fixture("flowchart.svg"))
    result = convert.convert(flowchart_image, engine)
    assert [attempt.status for attempt in result.attempts] == ["looped", "ok"]
    assert engine.temperatures == [0.0, 0.5] and result.ok and not result.warnings
    assert len(engine.outputs) == 0


def test_convert_stops_reading_a_loop_early(flowchart_image):
    looped = SVG_OPEN + '<path d="M1 2H3V4H1Z"/>\n' * 5000
    engine = FakeEngine(looped, fixture("flowchart.svg"))
    seen = []
    convert.convert(flowchart_image, engine, on_text=seen.append)
    assert max(len(text) for text in seen[:-1]) < len(looped) / 4


def test_convert_falls_back_to_the_best_repaired_attempt(flowchart_image):
    cut = fixture("flowchart.svg")[:1800]
    engine = FakeEngine(cut, "nothing useful", "still nothing")
    result = convert.convert(flowchart_image, engine)
    assert result.ok and [a.status for a in result.attempts] == ["invalid", "invalid", "invalid"]
    assert any("repaired" in warning for warning in result.warnings)


def test_convert_reports_failure_when_nothing_is_usable(flowchart_image):
    result = convert.convert(flowchart_image, FakeEngine("no", "no", "no"))
    assert not result.ok and result.svg is None and result.warnings


def test_convert_marks_truncation(flowchart_image):
    engine = FakeEngine(fixture("flowchart.svg")[:1800], fixture("flowchart.svg"), tokens=[30000, 1004])
    result = convert.convert(flowchart_image, engine)
    assert [attempt.status for attempt in result.attempts] == ["truncated", "ok"]

