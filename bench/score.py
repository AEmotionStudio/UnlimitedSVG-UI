"""Score benchmark runs and write the side-by-side report. Run with the project environment:

    uv run bench/score.py --runs hf=bench/out/hf vllm=bench/out/vllm

Traces every image with vtracer as a baseline, renders every SVG, compares it
with its input, measures how editable it is, and writes bench/out/report.html.
After rating the images in the report, pass the exported file back with
--ratings to get the go / no-go summary.
"""

import argparse
import html
import io
import json
import re
import statistics
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import resvg_py
import vtracer
from PIL import Image
from skimage.metrics import structural_similarity

from common import extract_svg, list_images, prepare, repair_svg

ROOT = Path(__file__).resolve().parent.parent
COMPARE = 512
BASIC_SHAPES = {"rect", "circle", "ellipse", "line", "polyline", "polygon"}
DRAWN = BASIC_SHAPES | {"path", "text", "image", "use"}
TARGET_CATEGORIES = {"diagrams", "charts", "logos", "icons"}
PASS = {"usable_share": 0.70, "median_seconds": 60, "peak_gpu_mb": 10.5 * 1024}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def words(text):
    return re.sub(r"\s+", " ", text).strip().lower()


def structure(svg_text, truth_text=None):
    """Editability measures for one SVG. truth_text is the source SVG, when known."""
    root = ElementTree.fromstring(svg_text)
    tags = [local(element.tag) for element in root.iter()]
    drawn = [tag for tag in tags if tag in DRAWN]
    nodes = sum(
        len(re.findall(r"[MLHVCSQTAZmlhvcsqtaz]", element.get("d", "")))
        for element in root.iter() if local(element.tag) == "path"
    )
    texts = [words("".join(element.itertext())) for element in root.iter() if local(element.tag) == "text"]
    result = {
        "elements": len(drawn),
        "path_nodes": nodes,
        "basic_share": round(sum(tag in BASIC_SHAPES for tag in drawn) / len(drawn), 2) if drawn else 0.0,
        "texts": len([text for text in texts if text]),
        "groups": tags.count("g"),
        "kilobytes": round(len(svg_text.encode()) / 1024, 1),
        "text_recall": None,
    }
    if truth_text:
        truth_root = ElementTree.fromstring(truth_text)
        wanted = {words("".join(e.itertext())) for e in truth_root.iter() if local(e.tag) == "text"} - {""}
        if wanted:
            joined = " ".join(texts)
            result["text_recall"] = round(sum(item in joined for item in wanted) / len(wanted), 2)
    return result


def render(svg_text):
    """Render an SVG to a COMPARE-sized RGB image on white, keeping its aspect ratio."""
    png = bytes(resvg_py.svg_to_bytes(svg_string=svg_text, width=COMPARE, background="#ffffff"))
    image = Image.open(io.BytesIO(png)).convert("RGB")
    if image.size != (COMPARE, COMPARE):
        image = image.resize((COMPARE, COMPARE), Image.Resampling.BICUBIC)
    return image


def similarity(rendered, reference):
    a = np.asarray(rendered.convert("L"), dtype=np.float64)
    b = np.asarray(reference.convert("L"), dtype=np.float64)
    return round(float(structural_similarity(a, b, data_range=255)), 3)


def trace(image, target):
    """vtracer baseline on the same padded image the model sees."""
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        target.write_text(vtracer.convert_bytes(buffer.getvalue(), format="png"), encoding="utf-8")
    return target.read_text(encoding="utf-8")


def load_run(run_dir):
    path = Path(run_dir) / "metrics.json"
    if not path.exists():
        return {"meta": {}, "images": {}}
    data = json.loads(path.read_text())
    return {"meta": data["meta"], "images": {record["image"]: record for record in data["images"]}}


def score_one(svg_text, reference, truth_text, render_path):
    try:
        picture = render(svg_text)
        picture.save(render_path)
        return {"ssim": similarity(picture, reference), **structure(svg_text, truth_text)}
    except (ValueError, ElementTree.ParseError) as error:
        return {"error": str(error)[:120]}


def median(values):
    values = [value for value in values if value is not None]
    return round(statistics.median(values), 2) if values else None


def summarise(rows, systems, runs, ratings):
    """Per-category and overall figures, plus the pass criteria when ratings are given."""
    summary = {}
    categories = sorted({row["category"] for row in rows})
    for scope in categories + ["target types", "all"]:
        chosen = [row for row in rows if scope == "all" or row["category"] == scope
                  or (scope == "target types" and row["category"] in TARGET_CATEGORIES)]
        entry = {"images": len(chosen)}
        for system in systems:
            cells = [row["systems"][system] for row in chosen if system in row["systems"]]
            scored = [cell for cell in cells if "ssim" in cell]
            entry[system] = {
                "scored": len(scored),
                "ssim": median([cell["ssim"] for cell in scored]),
                "path_nodes": median([cell["path_nodes"] for cell in scored]),
                "elements": median([cell["elements"] for cell in scored]),
                "texts": median([cell["texts"] for cell in scored]),
                "text_recall": median([cell.get("text_recall") for cell in scored]),
            }
            if system in runs:
                records = [cell["run"] for cell in cells if "run" in cell]
                entry[system].update(
                    seconds=median([record["seconds"] for record in records]),
                    tokens=median([record["tokens"] for record in records]),
                    tokens_per_second=median([record["tokens_per_second"] for record in records]),
                    peak_gpu_mb=max([record["peak_gpu_mb"] for record in records if record.get("peak_gpu_mb")],
                                    default=None),
                    ok=sum(record["status"] == "ok" for record in records),
                    looped=sum(record["status"] == "looped" for record in records),
                    truncated=sum(record["status"] == "truncated" for record in records),
                    invalid=sum(record["status"] == "invalid" for record in records),
                )
        summary[scope] = entry

    verdict = None
    if ratings:
        target = [row for row in rows if row["category"] in TARGET_CATEGORIES]
        rated = [ratings[row["image"]] for row in target if row["image"] in ratings]
        usable = sum(value >= 2 for value in rated) / len(rated) if rated else 0.0
        verdict = {"rated": len(rated), "of": len(target), "usable_share": round(usable, 2),
                   "usable_pass": bool(rated) and usable >= PASS["usable_share"]}
        speed_system = "vllm" if "vllm" in runs else next(iter(runs), None)
        if speed_system:
            figures = summary["target types"][speed_system]
            verdict.update(
                speed_measured_on=speed_system,
                median_seconds=figures.get("seconds"),
                seconds_pass=figures.get("seconds") is not None and figures["seconds"] <= PASS["median_seconds"],
                peak_gpu_mb=summary["all"][speed_system].get("peak_gpu_mb"),
            )
            peak = verdict["peak_gpu_mb"]
            verdict["memory_pass"] = peak is not None and peak <= PASS["peak_gpu_mb"]
    return summary, verdict


CSS = """
body{font:14px/1.45 system-ui,sans-serif;margin:24px;color:#111;background:#fafafa}
h1{font-size:22px} h2{font-size:17px;margin-top:32px}
table{border-collapse:collapse;margin:12px 0} th,td{border:1px solid #d4d4d4;padding:6px 8px;vertical-align:top}
th{background:#f0f0f0;text-align:left} td.num{text-align:right;font-variant-numeric:tabular-nums}
.card{background:#fff;border:1px solid #d4d4d4;border-radius:6px;padding:12px;margin:16px 0}
.cells{display:flex;gap:12px;flex-wrap:wrap} .cell{width:300px}
.cell img{width:300px;height:300px;object-fit:contain;border:1px solid #d4d4d4;background:#fff}
.cell dl{display:grid;grid-template-columns:auto auto;gap:0 10px;margin:6px 0 0}
.cell dt{color:#555} .cell dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}
.bad{color:#b91c1c;font-weight:600} .ok{color:#15803d;font-weight:600} .none{color:#777}
.rate{margin-top:8px} button{font:inherit;padding:6px 12px}
"""

SCRIPT = """
const KEY='usvg-ratings';
const saved=JSON.parse(localStorage.getItem(KEY)||'{}');
document.querySelectorAll('select[data-image]').forEach(s=>{
  if(saved[s.dataset.image]) s.value=saved[s.dataset.image];
  s.addEventListener('change',()=>{ if(s.value) saved[s.dataset.image]=+s.value; else delete saved[s.dataset.image];
    localStorage.setItem(KEY,JSON.stringify(saved)); });
});
document.getElementById('export').addEventListener('click',()=>{
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([JSON.stringify(saved,null,1)],{type:'application/json'}));
  a.download='ratings.json'; a.click();
});
"""


def show(value, unit=""):
    return '<span class="none">–</span>' if value is None else f"{html.escape(str(value))}{unit}"


def cell_html(title, cell):
    if cell is None:
        return f'<div class="cell"><b>{html.escape(title)}</b><p class="none">not run</p></div>'
    parts = [f'<div class="cell"><b>{html.escape(title)}</b>']
    if "render" in cell:
        parts.append(f'<br><img src="{html.escape(cell["render"])}" alt="{html.escape(title)} output">')
    facts = []
    run = cell.get("run")
    if run:
        status = run["status"] + (" (repaired)" if cell.get("repaired") else "")
        facts.append(("Status", f'<span class="{"ok" if run["status"] == "ok" else "bad"}">{status}</span>'))
        facts.append(("Time", show(run["seconds"], " s")))
        facts.append(("Tokens", show(run["tokens"])))
        facts.append(("Tokens per second", show(run["tokens_per_second"])))
        facts.append(("Peak GPU memory", show(run.get("peak_gpu_mb"), " MiB")))
    if "error" in cell:
        facts.append(("Render", f'<span class="bad">{html.escape(cell["error"])}</span>'))
    if "ssim" in cell:
        facts += [
            ("Similarity (SSIM)", show(cell["ssim"])), ("Drawn elements", show(cell["elements"])),
            ("Path nodes", show(cell["path_nodes"])), ("Basic-shape share", show(cell["basic_share"])),
            ("Text elements", show(cell["texts"])), ("Text recall", show(cell["text_recall"])),
            ("Groups", show(cell["groups"])), ("File size", show(cell["kilobytes"], " kB")),
        ]
    parts.append("<dl>" + "".join(f"<dt>{name}</dt><dd>{value}</dd>" for name, value in facts) + "</dl></div>")
    return "".join(parts)


def report(rows, systems, runs, summary, verdict):
    out = [f"<!doctype html><meta charset='utf-8'><title>Unlimited-SVG benchmark</title><style>{CSS}</style>",
           "<h1>Unlimited-SVG benchmark</h1>",
           "<p>Each card shows the input, then each system's output rendered at the same size. "
           "Rate the model's output for every image, then export the ratings and pass the file to "
           "<code>score.py --ratings</code>.</p>",
           "<p><b>Rating:</b> 3 = usable as is, 2 = usable with light cleanup, 1 = not usable.</p>",
           '<p><button id="export">Export ratings</button></p>']

    if verdict:
        def mark(flag):
            return '<span class="ok">pass</span>' if flag else '<span class="bad">fail</span>'
        out.append("<h2>Pass criteria</h2><table><tr><th>Criterion</th><th>Result</th><th></th></tr>")
        out.append(f"<tr><td>Target-type outputs rated usable (at least 70%)</td><td>{verdict['usable_share']:.0%} "
                   f"({verdict['rated']} of {verdict['of']} rated)</td><td>{mark(verdict['usable_pass'])}</td></tr>")
        if "median_seconds" in verdict:
            out.append(f"<tr><td>Median time on target types, measured on {verdict['speed_measured_on']} "
                       f"(60 s or less)</td><td>{show(verdict['median_seconds'], ' s')}</td>"
                       f"<td>{mark(verdict['seconds_pass'])}</td></tr>")
            out.append(f"<tr><td>Peak GPU memory (10.5 GB or less)</td><td>{show(verdict['peak_gpu_mb'], ' MiB')}</td>"
                       f"<td>{mark(verdict['memory_pass'])}</td></tr>")
        out.append("</table><p>Editability against the tracer is judged from the summary table below.</p>")

    out.append("<h2>Summary (medians)</h2><table><tr><th>Scope</th><th>System</th><th>Images scored</th>"
               "<th>SSIM</th><th>Path nodes</th><th>Elements</th><th>Text elements</th><th>Text recall</th>"
               "<th>Time (s)</th><th>Tokens</th><th>Tokens/s</th><th>Peak GPU (MiB)</th><th>Outcomes</th></tr>")
    for scope, entry in summary.items():
        for system in systems:
            figures = entry[system]
            outcomes = ""
            if system in runs:
                outcomes = (f"{figures['ok']} ok, {figures['looped']} looped, "
                            f"{figures['truncated']} truncated, {figures['invalid']} invalid")
            out.append(
                f"<tr><td>{html.escape(scope)}</td><td>{html.escape(system)}</td>"
                f"<td class='num'>{figures['scored']} of {entry['images']}</td>"
                + "".join(f"<td class='num'>{show(figures.get(key))}</td>" for key in (
                    "ssim", "path_nodes", "elements", "texts", "text_recall",
                    "seconds", "tokens", "tokens_per_second", "peak_gpu_mb"))
                + f"<td>{outcomes}</td></tr>")
    out.append("</table>")

    category = None
    for row in rows:
        if row["category"] != category:
            category = row["category"]
            out.append(f"<h2>{html.escape(category.capitalize())}</h2>")
        image = html.escape(row["image"])
        out.append(f'<div class="card"><b>{image}</b><div class="cells">'
                   f'<div class="cell"><b>Input</b><br><img src="{html.escape(row["input"])}" alt="input">'
                   f'<div class="rate"><label>Rating <select data-image="{image}"><option value="">not rated</option>'
                   '<option value="3">3: usable as is</option><option value="2">2: light cleanup</option>'
                   '<option value="1">1: not usable</option></select></label></div></div>')
        for system in systems:
            out.append(cell_html(system, row["systems"].get(system)))
        out.append("</div></div>")
    out.append(f"<script>{SCRIPT}</script>")
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", nargs="*", default=[], metavar="NAME=DIR",
                        help="model runs to include, for example hf=bench/out/hf")
    parser.add_argument("--images", default=ROOT / "bench/images")
    parser.add_argument("--truth", default=ROOT / "bench/truth")
    parser.add_argument("--out", default=ROOT / "bench/out")
    parser.add_argument("--ratings", help="ratings.json exported from the report")
    args = parser.parse_args()

    out_dir = Path(args.out)
    renders = out_dir / "report_files"
    renders.mkdir(parents=True, exist_ok=True)
    run_dirs = dict(item.split("=", 1) for item in args.runs)
    runs = {name: load_run(path) for name, path in run_dirs.items()}
    systems = list(runs) + ["vtracer"]
    ratings = json.loads(Path(args.ratings).read_text()) if args.ratings else {}

    rows = []
    for category, path in list_images(args.images):
        key = f"{category}/{path.name}"
        slug = f"{category}_{path.stem}"
        padded = prepare(path)
        reference = padded.resize((COMPARE, COMPARE), Image.Resampling.BICUBIC)
        reference.save(renders / f"{slug}_input.png")
        truth_path = Path(args.truth) / category / f"{path.stem}.svg"
        truth_text = truth_path.read_text(encoding="utf-8") if truth_path.exists() else None
        row = {"image": key, "category": category, "input": f"report_files/{slug}_input.png", "systems": {}}

        for name, run in runs.items():
            record = run["images"].get(key)
            if record is None:
                continue
            raw = (Path(run_dirs[name]) / category / f"{path.stem}.txt").read_text(encoding="utf-8")
            svg_text = extract_svg(raw)
            cell = {"run": record}
            if svg_text is None:
                svg_text = repair_svg(raw)
                cell["repaired"] = svg_text is not None
            if svg_text is None:
                cell["error"] = "no SVG could be recovered from the output"
            else:
                cell.update(score_one(svg_text, reference, truth_text, renders / f"{slug}_{name}.png"))
                if "ssim" in cell:
                    cell["render"] = f"report_files/{slug}_{name}.png"
            row["systems"][name] = cell

        traced = trace(padded, out_dir / "vtracer" / category / f"{path.stem}.svg")
        cell = score_one(traced, reference, truth_text, renders / f"{slug}_vtracer.png")
        if "ssim" in cell:
            cell["render"] = f"report_files/{slug}_vtracer.png"
        row["systems"]["vtracer"] = cell
        rows.append(row)

    summary, verdict = summarise(rows, systems, runs, ratings)
    (out_dir / "scores.json").write_text(json.dumps({"summary": summary, "verdict": verdict, "rows": rows}, indent=1))
    (out_dir / "report.html").write_text(report(rows, systems, runs, summary, verdict), encoding="utf-8")
    print(f"scored {len(rows)} images; report at {out_dir / 'report.html'}")
    if verdict:
        print(json.dumps(verdict, indent=1))


if __name__ == "__main__":
    main()
