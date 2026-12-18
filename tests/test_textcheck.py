"""Tests for checking the SVG's text against the text in the image."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from unlimitedsvg_ui import geometry, textcheck, textfix, tools
from unlimitedsvg_ui.ops import Document, OperationError
from unlimitedsvg_ui.store import Store
from unlimitedsvg_ui.textcheck import Line
from unlimitedsvg_ui.web import app as web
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


# --- writing text drawn as shapes as text ------------------------------------------

LABEL = re.search(r"<text[^>]*>Load image</text>", FLOWCHART).group(0)
# The label drawn as a dark bar in the text's colour, as a model drawing letters as outlines might.
AS_SHAPES = FLOWCHART.replace(LABEL, '<rect x="426" y="276" width="172" height="31" fill="#0b1d25"/>')


def test_the_ink_gives_the_colour_and_box_of_the_letters():
    picture = Image.new("RGB", (200, 100), "white")
    picture.paste((20, 30, 200), (50, 40, 150, 60))
    colour, bold, box = textfix.ink(picture, (0.1, 0.2, 0.8, 0.6))
    assert colour == "#141ec8" and bold
    assert [round(value, 3) for value in box] == [0.25, 0.4, 0.5, 0.2]


def test_text_drawn_as_shapes_is_written_as_text_in_their_place():
    document = Document(AS_SHAPES)
    issue, = textcheck.check(document, textcheck.read_image(IMAGE))
    assert issue.kind == "missing" and issue.image == "Load image"
    add, *removed = textfix.write_ops(document, IMAGE, issue.image, issue.area)
    assert add["op"] == "add" and add["text"] == "Load image" and add["fill"].startswith("#")
    document.apply([add, *removed])
    # The bar went (it is in the ink's colour); the box around the label, in another colour, stayed.
    svg = document.to_svg(export=True)
    assert len(removed) == 1 and 'fill="#0b1d25"/>' not in svg and "M370 240H654" in svg
    # The new text sits over the image's letters, so the check now finds nothing.
    assert textcheck.check(document, textcheck.read_image(IMAGE)) == []
    x, y, width, height = geometry.boxes(document, [document.created[-1]])[document.created[-1]]
    assert abs(x + width / 2 - 512) < 12 and abs(y + height / 2 - 291) < 12


def lettering(*more):
    """The flowchart with its label drawn as a group of letters, and whatever else is put in that group."""
    letters = "".join(f'<rect x="{x}" y="278" width="14" height="26"/>' for x in (430, 460, 490))
    return Document(FLOWCHART.replace(LABEL, f'<g id="label" fill="#0b1d25">{letters}{"".join(more)}</g>'))


def rewritten(document):
    issue, = [issue for issue in textcheck.check(document, textcheck.read_image(IMAGE)) if issue.image == "Load image"]
    document.apply(textfix.write_ops(document, IMAGE, issue.image, issue.area))
    return document.to_svg(export=True)


def test_misshapen_letters_that_stick_out_of_the_line_go_too():
    # One letter hangs below the line, one runs past its end as well, and one points at a shape that does not
    # exist, so it draws nothing.
    svg = rewritten(lettering('<rect x="520" y="280" width="20" height="42"/>',
                              '<rect x="588" y="280" width="20" height="42"/>',
                              '<use href="#letter-d" x="550" y="280"/>'))
    assert 'id="label"' not in svg and "letter-d" not in svg and ">Load image<" in svg


@pytest.mark.parametrize("kept", [
    '<rect x="520" y="280" width="20" height="42" fill="#d0342c"/>',       # another colour
    '<rect x="520" y="300" width="20" height="30"/>',                      # mostly on the line below
    '<rect x="602" y="278" width="26" height="26"/>',                      # an icon beside the text
    '<rect x="440" y="240" width="140" height="90"/>',                     # far larger than a letter
])
def test_other_shapes_grouped_with_the_letters_stay(kept):
    svg = rewritten(lettering(kept))
    assert 'id="label"' in svg and kept.split(" height")[0].split("<rect ")[1] in svg
    assert 'x="430"' not in svg


def test_the_workspace_offers_to_write_the_text_and_the_tool_does(tmp_path):
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                 make_engine=lambda: ScriptedEngine(AS_SHAPES))
    client = TestClient(application)
    job, = _upload(client, "flow.png")
    issue, = _wait(client, job)["text_issues"]
    assert issue["kind"] == "missing" and issue["write"] and issue["fix"] is None
    session = tools.Session(application.state.workspace, job)
    assert "write_as_text, words “Load image”" in tools.call(session, "check_against_image", {})
    said = tools.call(session, "write_as_text", {"words": "load  image"})
    assert said.startswith("Wrote “Load image” as text, in place of 1 shape"), said
    assert client.get(f"/api/jobs/{job}").json()["meta"]["text_issues"] == []
    assert tools.call(session, "write_as_text", {"words": "Nothing"}).startswith("Error: No text")


def test_added_text_can_be_stretched_and_made_bold():
    document = Document(FLOWCHART)
    document.apply([{"op": "add", "shape": "text", "x": 10, "y": 50, "text": "Hi", "length": 80, "weight": "bold"}])
    svg = document.to_svg(export=True)
    assert 'textLength="80"' in svg and 'lengthAdjust="spacingAndGlyphs"' in svg and 'font-weight="bold"' in svg
    for bad in ({"length": 0}, {"weight": "heavy"}):
        with pytest.raises(OperationError):
            document.apply([{"op": "add", "shape": "text", "x": 0, "y": 0, "text": "x", **bad}])


def test_the_text_reader_is_told_not_to_report_its_use(tmp_path):
    # A fresh process: ONNX Runtime looks at the setting once, when it loads, and otherwise leaves a device id here.
    script = ("from PIL import Image; from unlimitedsvg_ui import textcheck; "
              "textcheck.read_image(Image.new('RGB', (64, 64), 'white'))")
    env = {name: value for name, value in os.environ.items() if name not in ("ORT_DISABLE_TELEMETRY", "XDG_CACHE_HOME")}
    subprocess.run([sys.executable, "-c", script], env={**env, "HOME": str(tmp_path)}, check=True, timeout=60)
    assert list(tmp_path.rglob("*")) == []


# --- on the command line -------------------------------------------------------------

def test_the_check_command_reports_picture_and_text(tmp_path, capsys):
    from unlimitedsvg_ui import cli
    good, bad = tmp_path / "good.svg", tmp_path / "bad.svg"
    good.write_text(FLOWCHART)
    bad.write_text(DAMAGED)
    image = str(FIXTURES / "flowchart.png")
    assert cli.main(["check", image, str(good)]) == 0
    assert "The picture and the text match the image." in capsys.readouterr().out
    assert cli.main(["check", image, str(bad)]) == 1
    assert "TEXT: The image says “Load image” where the SVG says “Lood imoge”." in capsys.readouterr().out
    assert cli.main(["check", image, str(bad), "--json", "--no-text-check"]) == 0
    assert '"text_issues": null' in capsys.readouterr().out


def test_convert_runs_the_text_check_unless_told_not_to(tmp_path, capsys, monkeypatch):
    from unlimitedsvg_ui import cli
    monkeypatch.setattr(cli, "_engine", lambda args: ScriptedEngine(DAMAGED))
    source = tmp_path / "flow.png"
    source.write_bytes((FIXTURES / "flowchart.png").read_bytes())
    assert cli.main(["convert", str(source)]) == 0
    out = capsys.readouterr().out
    assert "WARNING: The text differs from the image in 1 place; see TEXT." in out and "TEXT: The image says" in out
    assert cli.main(["convert", str(source), "--force", "--no-text-check", "--json"]) == 0
    assert '"text_issues": null' in capsys.readouterr().out
