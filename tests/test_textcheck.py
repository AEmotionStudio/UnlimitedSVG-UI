"""Tests for checking the SVG's text against the text in the image."""

from pathlib import Path

from PIL import Image

from usvg import textcheck
from usvg.ops import Document
from usvg.textcheck import Line
from test_workspace import ScriptedEngine, _client, _upload, _wait

FIXTURES = Path(__file__).parent / "fixtures"
FLOWCHART = (FIXTURES / "flowchart.svg").read_text()
IMAGE = Image.open(FIXTURES / "flowchart.png").convert("RGB")
DAMAGED = FLOWCHART.replace(">Load image<", ">Lood imoge<")


def kinds(issues):
    return [(issue.kind, issue.image, issue.svg) for issue in issues]


# --- pairing and comparing, without OCR ------------------------------------------------

def test_matching_text_in_the_same_place_is_no_issue():
    image = [Line("2,447", (0.1, 0.2, 0.3, 0.05))]
    svg = [Line("2,447", (0.11, 0.2, 0.29, 0.05), "e1")]
    assert textcheck.compare(image, svg) == []


def test_wrong_missing_and_invented_text_are_told_apart():
    image = [Line("2,447", (0.1, 0.2, 0.3, 0.05)), Line("CREEM", (0.7, 0.9, 0.2, 0.03))]
    svg = [Line("2-47", (0.1, 0.2, 0.3, 0.05), "e1"), Line("Keys", (0.1, 0.8, 0.1, 0.02), "e2")]
    assert kinds(textcheck.compare(image, svg)) == [
        ("different", "2,447", "2-47"), ("extra", None, "Keys"), ("missing", "CREEM", None)]
    assert textcheck.compare(image, svg)[0].uids == ("e1",)


def test_a_line_split_differently_on_each_side_still_matches():
    # OCR reads one line as two pieces; the model wrote it as one element, with different spacing.
    image = [Line("My2", (0.30, 0.05, 0.1, 0.06)), Line("2026", (0.42, 0.05, 0.15, 0.06))]
    svg = [Line("My 2026", (0.30, 0.05, 0.27, 0.06), "e1")]
    assert textcheck.compare(image, svg) == []


def test_case_spaces_quotes_and_compatible_forms_do_not_count():
    assert textcheck.same("Top 1%", "TOP 1 %")
    assert textcheck.same("“quoted” — dash", '"quoted" - dash')
    assert textcheck.same("ﬁle", "file")
    assert not textcheck.same("2,447", "2,941")


def test_tiny_svg_text_is_not_reported_as_invented():
    svg = [Line("x", (0.5, 0.5, 0.002, 0.003), "e1")]
    assert textcheck.compare([], svg) == []


# --- with OCR ---------------------------------------------------------------------------

def test_the_flowchart_reads_the_same_as_its_svg():
    lines = textcheck.read_image(IMAGE)
    assert {"Start", "Load image", "Export"} <= {line.text for line in lines}
    assert textcheck.check(Document(FLOWCHART), lines) == []


def test_a_misspelt_label_is_found_with_its_element():
    issues = textcheck.check(Document(DAMAGED), textcheck.read_image(IMAGE))
    assert kinds(issues) == [("different", "Load image", "Lood imoge")]
    assert len(issues[0].uids) == 1


def test_the_workspace_reports_text_issues_and_one_click_fixes_them(tmp_path):
    client = _client(tmp_path, ScriptedEngine(DAMAGED))
    job, = _upload(client, "flow.png")
    meta = _wait(client, job)
    issue, = meta["text_issues"]
    assert issue["kind"] == "different" and issue["image"] == "Load image" and issue["fix"]
    assert "Lood imoge" in issue["sentence"]

    client.post(f"/api/jobs/{job}/ops", json={"ops": [{"op": "set_text", "uid": issue["fix"], "text": issue["image"]}]})
    assert client.post(f"/api/jobs/{job}/check").json()["text_issues"] == []
    assert (tmp_path / "history" / job / "ocr.json").exists()          # read once, kept with the job
