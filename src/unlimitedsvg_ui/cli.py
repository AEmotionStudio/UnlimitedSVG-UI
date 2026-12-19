"""Command line for UnlimitedSVG-UI.

    unlimitedsvg-ui convert logo.png                 writes logo.svg next to the image
    unlimitedsvg-ui batch screenshots/ -o vectors/   converts a folder
    unlimitedsvg-ui check logo.png logo.svg          compares an SVG with its image, picture and text
    unlimitedsvg-ui export logo.svg --format pdf     writes logo.pdf; also EPS, themes, tokens, React, animation
    unlimitedsvg-ui icons pictures/ -o icons/        square 24-unit icons, optionally as React components
    unlimitedsvg-ui serve                            local web page with live preview
    unlimitedsvg-ui engine                           starts the model server
"""

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

from . import __version__
from .convert import TEMPERATURES, convert, warnings_for
from .engine import DEFAULT_URL, Engine, EngineError
from .gpu import NEEDED_MIB
from .paths import INSTALL, OTHER_PORT, ROOT, engine_log
from .runner import current as current_runner
from .score import render_png

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
NO_RUNNER = (f"The conversion model is not installed in {ROOT}. Run {INSTALL} there. "
             "It needs the whole UnlimitedSVG-UI folder, not only its Python package.")


def _engine(args):
    engine = Engine(args.engine_url)
    if not engine.healthy():
        sys.exit(f"The model server is not running at {args.engine_url}.\n"
                 "Start it in another terminal with: unlimitedsvg-ui engine   (ready after about two minutes)")
    return engine


def _temperatures(args):
    return TEMPERATURES[: args.retries + 1]


def _describe(result):
    """One line per attempt, then the outcome."""
    lines = []
    for number, attempt in enumerate(result.attempts, 1):
        detail = f"similarity {attempt.ssim:.2f}" if attempt.ssim is not None else "no usable SVG"
        repaired = ", repaired" if attempt.repaired else ""
        lines.append(f"  attempt {number} (temperature {attempt.temperature:g}): {attempt.status}{repaired}, "
                     f"{attempt.seconds:.1f} s, {detail}")
    lines += [f"  {note}" for note in result.notes]
    lines += [f"  WARNING: {warning}" for warning in result.warnings]
    return "\n".join(lines)


def _text_issues(svg_text, image):
    """Where the SVG's text disagrees with the image's, as sentences; None if the text could not be read."""
    try:
        from .ops import Document
        from .textcheck import check, read_image
        return [issue.sentence() for issue in check(Document(svg_text), read_image(image))]
    except Exception as error:          # no OCR, or it failed: the picture check still stands
        print(f"  (text check skipped: {error})", file=sys.stderr)
        return None


def _add_text_check(result, source, args):
    """Run the text check on a finished conversion and add what it finds to the result's warnings."""
    if args.no_text_check or not result.ok:
        return None
    from .prepare import load
    issues = _text_issues(result.svg, load(source))
    if issues:
        result.warnings.append(f"The text differs from the image in {len(issues)} "
                               f"{'place' if len(issues) == 1 else 'places'}; see TEXT.")
    return issues


def _write_outputs(result, svg_path, png_width=None, diff=False):
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(result.svg, encoding="utf-8")
    written = [svg_path]
    if png_width:
        # Never NAME.png: that is often the input image itself.
        png_path = svg_path.with_name(svg_path.stem + ".render.png")
        png_path.write_bytes(render_png(result.svg, png_width))
        written.append(png_path)
    if diff and result.score and result.score.difference:
        diff_path = svg_path.with_name(svg_path.stem + ".diff.png")
        result.score.difference.save(diff_path)
        written.append(diff_path)
    return written


def cmd_convert(args):
    engine = _engine(args)
    source = Path(args.image)
    if not source.is_file():
        sys.exit(f"No such image: {source}")
    target = Path(args.output) if args.output else source.with_suffix(".svg")
    if target.exists() and not args.force:
        sys.exit(f"{target} already exists. Use --force to replace it, or -o to write somewhere else.")
    try:
        result = convert(source, engine, temperatures=_temperatures(args), clean=not args.no_clean)
    except EngineError as error:
        sys.exit(str(error))
    issues = _add_text_check(result, source, args)
    if args.json:
        print(json.dumps({"image": str(source), "output": str(target) if result.ok else None, **result.summary(),
                          "text_issues": issues}))
    if not result.ok:
        if not args.json:
            print(f"{source}: failed\n{_describe(result)}", file=sys.stderr)
        return 1
    written = _write_outputs(result, target, args.png, args.diff)
    if not args.json:
        print(f"{source} -> {', '.join(str(path) for path in written)}\n{_describe(result)}")
        for issue in issues or []:
            print(f"  TEXT: {issue}")
    return 0


def cmd_batch(args):
    engine = _engine(args)
    source_dir, out_dir = Path(args.input), Path(args.output)
    if not source_dir.is_dir():
        sys.exit(f"No such folder: {source_dir}")
    pattern = "**/*" if args.recursive else "*"
    images = sorted(
        path
        for path in source_dir.glob(pattern)
        if path.suffix.lower() in IMAGE_EXTS
        # Skip the renders and difference maps this tool writes next to its SVGs.
        and not path.name.endswith((".render.png", ".diff.png"))
    )
    if not images:
        sys.exit(f"No images found in {source_dir}")

    rows, failed, flagged = [], 0, 0
    for index, source in enumerate(images, 1):
        target = (out_dir / source.relative_to(source_dir)).with_suffix(".svg")
        if target.exists() and not args.overwrite:
            print(f"[{index}/{len(images)}] {source.name}: skipped, output exists")
            continue
        try:
            result = convert(source, engine, temperatures=_temperatures(args), clean=not args.no_clean)
        except EngineError as error:
            sys.exit(str(error))
        issues = _add_text_check(result, source, args)
        row = {"image": str(source.relative_to(source_dir)), "output": None, **result.summary(), "text_issues": issues}
        if result.ok:
            _write_outputs(result, target, args.png, args.diff)
            row["output"] = str(target.relative_to(out_dir))
            state = f"similarity {result.ssim:.2f}" + (", CHECK" if result.warnings else "")
            flagged += bool(result.warnings)
        else:
            failed += 1
            state = "FAILED"
        rows.append(row)
        print(f"[{index}/{len(images)}] {source.name}: {state}, {len(result.attempts)} attempt(s)", flush=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "unlimitedsvg-ui-report.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\n{len(rows) - failed} converted, {flagged} to check, {failed} failed. "
          f"Details in {out_dir / 'unlimitedsvg-ui-report.json'}")
    return 1 if failed else 0


def cmd_check(args):
    from PIL import UnidentifiedImageError
    from .prepare import load
    from .score import compare
    image_path, svg_path = Path(args.image), Path(args.svg)
    for path in (image_path, svg_path):
        if not path.is_file():
            sys.exit(f"No such file: {path}")
    try:
        image = load(image_path)
    except (UnidentifiedImageError, OSError) as error:
        sys.exit(f"{image_path} is not an image UnlimitedSVG-UI can read: {error}")
    svg_text = svg_path.read_text(encoding="utf-8")
    try:
        score = compare(svg_text, image)
    except Exception as error:
        sys.exit(f"{svg_path} could not be drawn: {error}")
    warnings = warnings_for("ok", score.ssim, len(score.flagged))
    issues = None if args.no_text_check else _text_issues(svg_text, image)
    if args.json:
        print(json.dumps({"image": str(image_path), "svg": str(svg_path), "ssim": score.ssim,
                          "flagged_cells": score.flagged, "warnings": warnings, "text_issues": issues}))
    else:
        print(f"{svg_path} against {image_path}: similarity {score.ssim:.2f}")
        lines = [f"  WARNING: {warning}" for warning in warnings] + [f"  TEXT: {issue}" for issue in issues or []]
        if issues == [] and not warnings:
            lines.append("  The picture and the text match the image.")
        elif issues == []:
            lines.append("  The text matches the image.")
        print("\n".join(lines))
    if args.diff and score.difference:
        diff_path = svg_path.with_name(svg_path.stem + ".diff.png")
        score.difference.save(diff_path)
        if not args.json:
            print(f"  differences drawn in {diff_path}")
    return 1 if warnings or issues else 0


def _export_options(args):
    return {"transparent": args.transparent, "icon": args.icon, "single_colour": args.single_colour,
            "animation": args.animation}


def cmd_export(args):
    from .export import FORMATS, ExportError, component_name, export
    source = Path(args.svg)
    if not source.is_file():
        sys.exit(f"No such file: {source}")
    ending = FORMATS[args.format][1]
    stem = component_name(source.stem) if args.format.startswith("react") else source.stem
    target = Path(args.output) if args.output else source.with_name(stem + ending)
    if target.resolve() == source.resolve() or (target.exists() and not args.force):
        sys.exit(f"{target} already exists. Use --force to replace it, or -o to write somewhere else.")
    try:
        data = export(source.read_text(encoding="utf-8"), args.format, source.stem, width=args.width, **_export_options(args))
    except ExportError as error:
        sys.exit(str(error))
    target.write_bytes(data)
    print(f"{source} -> {target}")
    return 0


def cmd_icons(args):
    from .export import ExportError, component_name, export
    from .prepare import load
    source_dir, out_dir = Path(args.input), Path(args.output)
    if not source_dir.is_dir():
        sys.exit(f"No such folder: {source_dir}")
    pattern = "**/*" if args.recursive else "*"
    files = sorted(path for path in source_dir.glob(pattern)
                   if path.suffix.lower() in IMAGE_EXTS | {".svg"} and not path.name.endswith((".render.png", ".diff.png")))
    if not files:
        sys.exit(f"No images or SVG files in {source_dir}")
    engine = _engine(args) if any(path.suffix.lower() != ".svg" for path in files) else None
    out_dir.mkdir(parents=True, exist_ok=True)
    made, failed = 0, 0
    for index, path in enumerate(files, 1):
        stem = path.relative_to(source_dir).with_suffix("")
        target = out_dir / stem.with_suffix(".svg")
        if target.exists() and not args.overwrite:
            print(f"[{index}/{len(files)}] {path.name}: skipped, output exists")
            continue
        if path.suffix.lower() == ".svg":
            svg = path.read_text(encoding="utf-8")
        else:
            try:
                result = convert(load(path), engine, temperatures=_temperatures(args), clean=not args.no_clean)
            except EngineError as error:
                sys.exit(str(error))
            if not result.ok:
                failed += 1
                print(f"[{index}/{len(files)}] {path.name}: FAILED to convert")
                continue
            svg = result.svg
        try:
            icon = export(svg, "svg", stem.name, icon=args.size, single_colour=not args.keep_colours).decode()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(icon, encoding="utf-8")
            written = [target]
            if args.react:
                component = target.with_name(component_name(stem.name) + "." + args.react)
                component.write_bytes(export(icon, f"react-{args.react}", stem.name))
                written.append(component)
        except ExportError as error:
            failed += 1
            print(f"[{index}/{len(files)}] {path.name}: {error}")
            continue
        made += 1
        print(f"[{index}/{len(files)}] {path.name} -> {', '.join(str(item.relative_to(out_dir)) for item in written)}")
    print(f"\n{made} icons made, {failed} failed, in {out_dir}")
    return 1 if failed else 0


def _port_free(port):
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # For a minute after a server stops, the system keeps its closed connections. The server itself starts
        # regardless, so they must not count here either. Windows has no such wait, and there the option
        # would let this take a port that is in use.
        if os.name == "posix":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _run_server(app, port):
    """Run the web server until it is told to stop, without waiting on pages left open in a browser."""
    import uvicorn

    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None):
            app.state.workspace.hub.close()
            await super().shutdown(sockets)

    # The limit is for anything else still open, such as an MCP client's connection.
    server = Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None,
                                   timeout_graceful_shutdown=5))
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    return 0 if server.started else 1


def _open_browser(url):
    """Open the page as soon as the server, which is about to start, answers."""
    import threading
    import time
    import webbrowser

    import httpx

    def wait():
        for _ in range(60):
            with contextlib.suppress(httpx.HTTPError):
                httpx.get(url + "/api/health", timeout=1)
                webbrowser.open(url)
                return
            time.sleep(0.5)
    threading.Thread(target=wait, daemon=True, name="unlimitedsvg-ui-browser").start()


def cmd_serve(args):
    import logging
    import shutil
    import tempfile

    from rich.console import Console
    from rich.logging import RichHandler

    from .console import banner, sysinfo
    from .console.monitor import TerminalMonitor
    from .engine import Engine
    from .paths import temp_dir
    from .web.app import create_app

    console = Console(highlight=False, color_system=None if args.plain else "auto",
                      force_terminal=False if args.plain else None)
    if not console.is_terminal:
        console.soft_wrap = True     # a log file or a pipe: one event per line, however long

    def fail(message):
        console.print(f"[bold {banner.RED}]✖[/] {message}" if console.color_system else f"ERROR: {message}",
                      highlight=False)
        return 1

    # Check before anything starts: uvicorn only finds out after loading the model server.
    if not _port_free(args.port):
        return fail(f"Port {args.port} is already in use, perhaps by another UnlimitedSVG-UI. Try another: {OTHER_PORT}")

    # Uploads larger than a megabyte are spooled to a temporary file: keep those in this folder,
    # and clear what an earlier run left, as ComfyUI does with its temp folder.
    shutil.rmtree(temp_dir(), ignore_errors=True)
    temp_dir().mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(temp_dir())

    card, log, runner = None, None, None
    if args.manage_engine:
        import shlex

        from .gpu import Card, EngineProcess
        from .runner import Runner

        # For development: another command to run as the model server, and how much free GPU memory to insist on.
        if os.environ.get("UNLIMITEDSVG_ENGINE_COMMAND"):
            runner = Runner("custom", shlex.split(os.environ["UNLIMITEDSVG_ENGINE_COMMAND"]), needed=NEEDED_MIB)
        else:
            runner = current_runner()
        if runner is None:
            return fail(NO_RUNNER)
        log = engine_log()
        engine = Engine(args.engine_url)
        needed = int(os.environ.get("UNLIMITEDSVG_ENGINE_NEEDED_MIB", runner.needed))
        card = Card(engine.healthy, launch=lambda: EngineProcess(runner.command, log, runner.env), needed=needed,
                    wait="a few seconds" if runner.name == "llama.cpp" else "about a minute",
                    free=runner.free)
        # Closing the terminal window sends a hang-up, which would end this program at once and leave the model
        # server holding the GPU. Treat it as a request to stop, so the usual shutdown runs.
        import atexit
        import signal

        if hasattr(signal, "SIGHUP"):    # not on Windows
            signal.signal(signal.SIGHUP, lambda *_: signal.raise_signal(signal.SIGTERM))
        atexit.register(card.shutdown)

    with console.status("Looking at this computer…", spinner="dots") if console.is_terminal else contextlib.nullcontext():
        info = sysinfo.collect(runner=runner)
    url = f"http://127.0.0.1:{args.port}"
    settings = {"port": args.port, "engine_url": args.engine_url, "managed": args.manage_engine,
                "external": not args.manage_engine and Engine(args.engine_url).healthy(),
                "log": _short(log) if log else None}
    banner.print_banner(console, info, settings)

    # uvicorn's warnings and errors go to the same terminal, above the live panel.
    logging.basicConfig(level=logging.WARNING, format="%(message)s", force=True,
                        handlers=[RichHandler(console=console, show_path=False, markup=False, rich_tracebacks=True,
                                              log_time_format="%H:%M:%S")])
    app = create_app(args.engine_url, card=card)
    monitor = TerminalMonitor(app.state.workspace, console, url, log_path=log, live=not (args.quiet or args.plain),
                              runner=runner.name if runner else "vLLM")
    monitor.start()
    if args.open:
        _open_browser(url)
    try:
        return _run_server(app, args.port)
    finally:
        monitor.stop()


def _short(path):
    """A path relative to the checkout when it is inside it."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def cmd_engine(args):
    runner = current_runner()
    if runner is None:
        sys.exit(NO_RUNNER)
    if os.name == "posix":
        os.execvpe(runner.command[0], runner.command, runner.env or os.environ)
    import subprocess
    with contextlib.suppress(KeyboardInterrupt):      # Ctrl+C reaches the server too, which stops by itself
        return subprocess.run(runner.command, env=runner.env, check=False).returncode
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="unlimitedsvg-ui", description="Turn clean digital images into editable SVG.")
    parser.add_argument("--version", action="version", version=f"UnlimitedSVG-UI {__version__}")
    parser.add_argument("--engine-url", default=os.environ.get("UNLIMITEDSVG_ENGINE_URL", DEFAULT_URL),
                        help="model server address (default %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)

    def conversion_options(sub):
        sub.add_argument("--retries", type=int, default=len(TEMPERATURES) - 1, choices=range(len(TEMPERATURES)),
                         help="extra attempts at higher temperature when one fails (default %(default)s)")
        sub.add_argument("--no-clean", action="store_true", help="keep the model's SVG exactly as generated")
        sub.add_argument("--png", type=int, metavar="WIDTH", help="also write NAME.render.png at this width")
        sub.add_argument("--diff", action="store_true",
                         help="also write NAME.diff.png with differences from the input tinted red")
        sub.add_argument("--no-text-check", action="store_true",
                         help="skip reading the image's text and comparing it with the SVG's")

    one = commands.add_parser("convert", help="convert one image")
    one.add_argument("image")
    one.add_argument("-o", "--output", help="SVG path (default: next to the image)")
    one.add_argument("--json", action="store_true", help="print a machine-readable result")
    one.add_argument("--force", action="store_true", help="replace the output file if it exists")
    conversion_options(one)
    one.set_defaults(run=cmd_convert)

    many = commands.add_parser("batch", help="convert every image in a folder")
    many.add_argument("input")
    many.add_argument("-o", "--output", required=True, help="folder for the SVG files")
    many.add_argument("-r", "--recursive", action="store_true", help="include subfolders")
    many.add_argument("--overwrite", action="store_true", help="redo images whose SVG already exists")
    conversion_options(many)
    many.set_defaults(run=cmd_batch)

    check = commands.add_parser("check", help="compare an SVG with its image: picture and text")
    check.add_argument("image")
    check.add_argument("svg")
    check.add_argument("--json", action="store_true", help="print a machine-readable result")
    check.add_argument("--diff", action="store_true", help="also write NAME.diff.png next to the SVG")
    check.add_argument("--no-text-check", action="store_true", help="compare the picture only")
    check.set_defaults(run=cmd_check)

    from .export import ANIMATIONS, FORMATS
    out = commands.add_parser("export", help="write an SVG in another format: PDF, EPS, themes, tokens, React, animation")
    out.add_argument("svg")
    out.add_argument("--format", "-f", required=True, choices=list(FORMATS))
    out.add_argument("-o", "--output", help="file to write (default: next to the SVG)")
    out.add_argument("--force", action="store_true", help="replace the output file if it exists")
    out.add_argument("--transparent", action="store_true", help="leave out the shape that fills the sheet behind everything")
    out.add_argument("--icon", type=int, metavar="SIZE", help="frame it as a square icon on a SIZE-unit grid")
    out.add_argument("--single-colour", action="store_true", help="draw a one-colour drawing in currentColor")
    out.add_argument("--animation", choices=ANIMATIONS, default="fade", help="for animated-svg (default %(default)s)")
    out.add_argument("--width", type=int, default=2048, help="for png: pixels across (default %(default)s)")
    out.set_defaults(run=cmd_export)

    icons = commands.add_parser("icons", help="make square icons from a folder of images or SVG files")
    icons.add_argument("input")
    icons.add_argument("-o", "--output", required=True, help="folder for the icons")
    icons.add_argument("--size", type=int, default=24, help="the grid the icons are drawn on (default %(default)s)")
    icons.add_argument("--react", choices=("tsx", "jsx"), help="also write a React component for each")
    icons.add_argument("--keep-colours", action="store_true", help="keep a one-colour icon's colour instead of currentColor")
    icons.add_argument("-r", "--recursive", action="store_true", help="include subfolders")
    icons.add_argument("--overwrite", action="store_true", help="redo icons that already exist")
    icons.add_argument("--retries", type=int, default=len(TEMPERATURES) - 1, choices=range(len(TEMPERATURES)),
                       help="for images: extra attempts when one fails (default %(default)s)")
    icons.add_argument("--no-clean", action="store_true", help="for images: keep the model's SVG as generated")
    icons.set_defaults(run=cmd_icons)

    serve = commands.add_parser("serve", help="open the local web page with live preview")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--manage-engine", action="store_true",
                       help="start the model server, and unload and reload it to share the GPU with the assistant")
    serve.add_argument("--open", action="store_true", help="open the page in the browser once it answers")
    serve.add_argument("--quiet", action="store_true", help="show the banner and the log, without the live panel")
    serve.add_argument("--plain", action="store_true", help="no colour, art or live panel, for logs and pipes")
    serve.set_defaults(run=cmd_serve)

    engine = commands.add_parser("engine", help="start the model server (stays in the foreground)")
    engine.set_defaults(run=cmd_engine)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
