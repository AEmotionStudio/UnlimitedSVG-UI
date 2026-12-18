"""Tests for exporting: PDF and EPS, no background, icons, colour tokens and themes, React, animation."""

import json
import re

import pytest
from PIL import Image

from unlimitedsvg_ui import export, geometry, palette
from unlimitedsvg_ui.ops import Document
from unlimitedsvg_ui.score import render
from test_workspace import FIXTURES, ScriptedEngine, _client, _upload, _wait

FLOWCHART = (FIXTURES / "flowchart.svg").read_text()
STAR = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#fff"/>'
        '<path d="M50 20 58 42 80 42 62 56 70 78 50 64 30 78 38 56 20 42 42 42Z" fill="#1a1a1a"/></svg>')
DARK = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" fill="#0d0d0d"/>'
        '<text x="10" y="50" fill="#f7f7f7" font-size="12">Hi</text><rect x="10" y="60" width="30" height="20" fill="#d5ff38"/></svg>')


# --- the background --------------------------------------------------------------------------

def test_the_shape_filling_the_sheet_at_the_back_is_the_background():
    document = Document(FLOWCHART)
    found = export.background(document)
    assert found and document.find(found).get("d") == "M0 0H1024V1024H0Z"
    # A shape that does not fill the sheet, or is not at the back, is not.
    assert export.background(Document('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                                       '<rect width="60" height="100"/><rect width="100" height="100" fill="#fff"/></svg>')) is None
    assert export.background(Document('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
                                      '<rect width="100" height="100" fill="none" stroke="#000"/></svg>')) is None


def test_without_its_background_the_sheet_is_transparent():
    png = export.export(FLOWCHART, "png", transparent=True, width=256)
    with Image.open(__import__("io").BytesIO(png)) as picture:
        assert picture.mode == "RGBA" and picture.getpixel((2, 2))[3] == 0


# --- icons --------------------------------------------------------------------------------------

def test_an_icon_is_framed_square_with_room_around_it():
    svg = export.export(STAR, "svg", icon=24, single_colour=True).decode()
    document = Document(svg)
    assert document.root.get("viewBox") == "0 0 24 24" and document.root.get("width") == "24"
    x, y, width, height = geometry.union(geometry.boxes(document, [child.get("data-uid") for child in document.root]).values())
    assert max(width, height) == pytest.approx(20, abs=0.6)                # 2 units of room each side, measured to a pixel
    assert x + width / 2 == pytest.approx(12, abs=0.3) and y + height / 2 == pytest.approx(12, abs=0.3)
    assert 'fill="currentColor"' in svg and "#fff" not in svg               # background gone, colour inherited


def test_only_a_one_colour_drawing_takes_current_colour():
    two = Document('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="5" height="5" fill="#e11d48"/>'
                   '<rect x="5" width="5" height="5" fill="#2563eb"/></svg>')
    assert export.current_colour(two) is None and "currentColor" not in two.to_svg()
    black = Document('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="5" height="5"/>'
                     '<rect x="5" width="5" height="5" fill="#ffffff"/></svg>')
    assert export.current_colour(black) == "#000000" and black.root.get("fill") == "currentColor"


# --- colours -------------------------------------------------------------------------------------

def test_tokens_are_named_by_family_lightest_first():
    named = export.tokens(Document(FLOWCHART))
    assert named["#ffffff"] == "grey-1" and named["#0b1d25"].startswith("grey-")
    assert named["#c81920"].startswith("red-") and named["#006bac"].startswith("blue-")
    assert len(set(named.values())) == len(named)


def test_a_dark_theme_turns_greys_over_and_keeps_strong_colours_readable():
    assert palette.oklab(export.dark("#ffffff"))[0] < 0.25                 # white ground becomes dark
    assert palette.oklab(export.dark("#000000"))[0] > 0.85                 # black text becomes light
    assert export.dark("#d5ff38") == "#d5ff38"                             # a bright accent stays
    pale = export.dark("#ddf0fd")
    assert 0.2 < palette.oklab(pale)[0] < 0.45                             # a pale box stays told apart from the ground
    assert palette.oklab(export.dark("#0d62b8"))[0] >= 0.6                 # dark blue is lifted


def test_a_design_drawn_dark_gets_a_light_theme_instead():
    assert not export.drawn_dark(Document(FLOWCHART)) and export.drawn_dark(Document(DARK))
    css = export.export(DARK, "tokens-css", "dark card").decode()
    assert "It is drawn dark" in css and "@media (prefers-color-scheme: light)" in css
    tokens = json.loads(export.export(DARK, "tokens-json").decode())
    ground = next(token for token, value in tokens["dark"].items() if value["$value"] == "#0d0d0d")
    assert palette.oklab(tokens["light"][ground]["$value"])[0] > 0.8


def test_the_themed_svg_draws_each_colour_from_a_variable():
    svg = export.export(FLOWCHART, "themed-svg").decode()
    assert "@media (prefers-color-scheme:dark)" in svg
    assert not re.search(r' (fill|stroke)="#', svg)                        # every plain colour moved to a variable
    scope = re.search(r'class="(unlimitedsvg-ui-[0-9a-f]{8})"', svg).group(1)
    assert f".{scope}{{" in svg and "fill:var(--grey-1,#ffffff)" in svg


# --- animation and React --------------------------------------------------------------------------

def test_animation_brings_each_layer_in_and_respects_reduced_motion():
    svg = export.export(FLOWCHART, "animated-svg", animation="draw").decode()
    layers = len([child for child in Document(FLOWCHART).root if child.tag.endswith("}g")])
    assert svg.count('class="unlimitedsvg-ui-in"') == layers and "prefers-reduced-motion:reduce" in svg
    assert 'pathLength="1"' in svg and "unlimitedsvg-ui-draw" in svg
    assert "pathLength" not in export.export(FLOWCHART, "animated-svg", animation="fade").decode()
    with pytest.raises(export.ExportError):
        export.export(FLOWCHART, "animated-svg", animation="spin")


def test_a_react_component_draws_the_svg():
    tsx = export.export(FLOWCHART, "react-tsx", "flow chart").decode()
    assert "export default function FlowChart(props: SVGProps<SVGSVGElement>)" in tsx
    assert "{...props}>" in tsx and "textAnchor=" in tsx and "strokeWidth=" in tsx and "fontFamily=" in tsx
    assert "stroke-width" not in tsx and "xmlns" not in tsx
    assert '{"Load image"}' in tsx                                            # text goes in as a string
    jsx = export.export('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><g class="a" style="fill-opacity: .5; --x: 1"/></svg>',
                        "react-jsx", "3d box").decode()
    assert "function Svg3dBox(props)" in jsx and 'className="a"' in jsx
    assert 'style={{"fillOpacity": ".5", "--x": "1"}}' in jsx


# --- PDF and EPS, and where they are offered ------------------------------------------------------------

def test_pdf_and_eps_are_vector_files():
    assert export.export(FLOWCHART, "pdf").startswith(b"%PDF")
    assert export.export(FLOWCHART, "eps").startswith(b"%!PS-Adobe")


def test_the_workspace_exports_every_format(tmp_path):
    client = _client(tmp_path, ScriptedEngine(FLOWCHART))
    job, = _upload(client, "flow.png")
    _wait(client, job)
    for name, (media, ending, _) in export.FORMATS.items():
        response = client.get(f"/api/jobs/{job}/export", params={"format": name})
        assert response.status_code == 200, (name, response.text)
        assert response.headers["content-type"].startswith(media) and ending in response.headers["content-disposition"]
    assert 'filename="Flow.tsx"' in client.get(f"/api/jobs/{job}/export", params={"format": "react-tsx"}).headers["content-disposition"]
    icon = client.get(f"/api/jobs/{job}/export", params={"format": "svg", "icon": 24, "single_colour": True}).text
    assert 'viewBox="0 0 24 24"' in icon
    assert client.get(f"/api/jobs/{job}/export", params={"format": "gif"}).status_code == 400
    assert client.get(f"/api/jobs/{job}/export", params={"format": "svg", "icon": 3}).status_code == 400


def test_the_command_line_exports_and_makes_icons(tmp_path, capsys):
    from unlimitedsvg_ui import cli
    source = tmp_path / "flow.svg"
    source.write_text(FLOWCHART)
    assert cli.main(["export", str(source), "--format", "pdf"]) == 0
    assert (tmp_path / "flow.pdf").read_bytes().startswith(b"%PDF")
    with pytest.raises(SystemExit, match="already exists"):
        cli.main(["export", str(source), "--format", "pdf"])
    folder = tmp_path / "icons-in"
    folder.mkdir()
    (folder / "star.svg").write_text(STAR)
    assert cli.main(["icons", str(folder), "-o", str(tmp_path / "icons"), "--react", "tsx"]) == 0
    assert 'viewBox="0 0 24 24"' in (tmp_path / "icons" / "star.svg").read_text()
    assert "export default function Star" in (tmp_path / "icons" / "Star.tsx").read_text()
    assert "1 icons made, 0 failed" in capsys.readouterr().out


def test_mcp_clients_can_save_in_any_format(tmp_path):
    from fastapi.testclient import TestClient
    from unlimitedsvg_ui import tools
    from unlimitedsvg_ui.store import Store
    from unlimitedsvg_ui.web import app as web
    application = web.create_app("http://engine.invalid/v1", store=Store(tmp_path / "history"),
                                 make_engine=lambda: ScriptedEngine(FLOWCHART))
    client = TestClient(application)
    job, = _upload(client, "flow.png")
    _wait(client, job)
    session = tools.Session(application.state.workspace, job)
    said = tools.call(session, "save_as", {"path": str(tmp_path / "flow.pdf"), "format": "pdf", "transparent": "yes"})
    assert said.startswith("Wrote PDF to") and (tmp_path / "flow.pdf").read_bytes().startswith(b"%PDF")
    assert "already exists" in tools.call(session, "save_as", {"path": str(tmp_path / "flow.pdf"), "format": "pdf"})
