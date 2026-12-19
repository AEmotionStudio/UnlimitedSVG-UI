"""The start-up banner: the studio mark, the UnlimitedSVG-UI title, and what this computer has."""

from rich.console import Group
from rich.padding import Padding
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .. import __version__
from ..gpu import NEEDED_MIB
from ..paths import INSTALL
from .logo import MARK, MARK_SMALL, STUDIO, WORDMARK, colour_at, gradient

ACCENT = colour_at(1.0)        # cyan, for headings
GREEN, AMBER, RED, BLUE = "#4ade80", "#fbbf24", "#f87171", "#60a5fa"
WIDE = 100                     # columns needed for the mark beside the title


def gb(mib):
    return f"{mib / 1024:.1f} GB"


def human_bytes(count):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if count < 1024 or unit == "TB":
            return f"{count:.1f} {unit}" if unit not in ("B", "KB") else f"{count:.0f} {unit}"
        count /= 1024
    return f"{count:.1f} TB"


def bar(fraction, width=18):
    """A filled bar, green to amber to red as it fills."""
    fraction = min(max(fraction or 0.0, 0.0), 1.0)
    filled = round(fraction * width)
    colour = GREEN if fraction < 0.7 else AMBER if fraction < 0.9 else RED
    return Text.assemble(("█" * filled, colour), ("░" * (width - filled), "grey35"))


def studio_text():
    return gradient([STUDIO])


def title_block(settings):
    url = f"http://127.0.0.1:{settings['port']}"
    lines = [
        gradient(WORDMARK),
        Text(""),
        Text.assemble(("UnlimitedSVG-UI", "bold"), ("  v" + __version__, "grey62")),
        Text("Images to editable SVG, on your own GPU", style="italic grey62"),
        Text.assemble(("by ", "grey62"), studio_text()),
        Text(""),
        Text.assemble(("▸ ", ACCENT), ("Workspace  ", "grey62"), (url, f"bold underline {ACCENT}")),
        Text.assemble(("▸ ", ACCENT), ("MCP        ", "grey62"), (url + "/mcp", "underline grey74")),
        Text.assemble(("▸ ", ACCENT), ("Stop       ", "grey62"), ("Ctrl+C", "bold")),
    ]
    return Group(*lines)


def _section(table, title):
    table.add_row(Text(""), Text(""))
    table.add_row(Text(title.upper(), style=f"bold {ACCENT}"), Text(""))


def _row(table, label, value):
    table.add_row(Text(label, style="grey62"), value if isinstance(value, Text) else Text(str(value)))


def details(info, settings):
    table = Table.grid(padding=(0, 2))
    table.add_column(width=12, no_wrap=True)
    table.add_column(overflow="fold")

    _section(table, "System")
    _row(table, "OS", info.get("os") or "unknown")
    cpu = info.get("cpu") or {}
    if cpu.get("name"):
        _row(table, "CPU", f"{cpu['name']} · {cpu.get('threads') or '?'} threads")
    memory = info.get("memory")
    if memory:
        used = memory["total"] - memory["available"]
        _row(table, "Memory", Text.assemble(bar(used / memory["total"]), "  ",
                                            (f"{gb(used)} used of {gb(memory['total'])}", ""),
                                            (f" · {gb(memory['available'])} free", "grey62")))
    space = info.get("disk")
    if space:
        _row(table, "Disk", Text.assemble(bar(1 - space["free"] / space["total"]), "  ",
                                          f"{human_bytes(space['free'])} free", (" where UnlimitedSVG-UI keeps its data", "grey62")))
    gpu = info.get("gpu")
    if gpu:
        _row(table, "GPU", Text.assemble((gpu["name"], "bold"), (f" · driver {gpu['driver']}", "grey62"),
                                         (f" · CUDA {gpu['cuda']}" if gpu.get("cuda") else "", "grey62")))
        if gpu.get("total"):
            free = gpu["total"] - (gpu["used"] or 0)
            enough = free >= info.get("needed_mib", NEEDED_MIB)
            _row(table, "GPU memory", Text.assemble(
                bar((gpu["used"] or 0) / gpu["total"]), "  ", f"{gb(gpu['used'] or 0)} used of {gb(gpu['total'])}",
                (f" · {gb(free)} free", "grey62"),
                ("  ✔ room for the model" if enough else "  ⚠ not enough free for the model", GREEN if enough else AMBER)))
        if gpu.get("users"):
            _row(table, "Using it", Text(", ".join(gpu["users"][:4]), style="grey62"))
    else:
        device = info.get("device")
        if device:
            _row(table, "GPU", Text.assemble((device["name"], "bold"), f" · {gb(device['total'])}"))
        elif not info.get("on_cpu"):
            _row(table, "GPU", Text("no NVIDIA GPU found (nvidia-smi did not answer)", style="grey62"))
    if info.get("on_cpu"):
        _row(table, "Runs on", Text("⚠ the processor, which is slow: no graphics card with 8 GB was found", style=AMBER))

    _section(table, "Models")
    model = info.get("model") or {}
    if model.get("present"):
        _row(table, "Conversion", Text.assemble(
            ("✔ ", GREEN), ("Unlimited-SVG", "bold"), f"  {human_bytes(model['size'])}",
            (f" · revision {model['revision'][:7]}" if model.get("revision") else "", "grey62"),
            (f" · vLLM {model['vllm']}" if model.get("vllm") else " · llama.cpp" if model.get("llama") else "", "grey62")))
    else:
        _row(table, "Conversion", Text(f"✖ Unlimited-SVG is not downloaded. Run {INSTALL}", style=RED))
    assistant = info.get("assistant") or {}
    if assistant.get("problem"):
        _row(table, "Assistant", Text("⚠ Ollama is not running, so the Assistant tab is off. Start it with: ollama serve",
                                      style=AMBER))
    elif not assistant.get("models"):
        _row(table, "Assistant", Text("⚠ Ollama has no models. Pull one that can call tools.", style=AMBER))
    else:
        models = assistant["models"]
        default = assistant.get("default")
        fitting = [m for m in models if m["fits"]] or models
        shown = sorted(fitting, key=lambda m: (m["name"] != default, m["size"]))[:5]
        for index, item in enumerate(shown):
            mark = ("★ ", ACCENT) if item["name"] == default else ("• ", "grey50")
            line = Text.assemble(mark, (item["name"], "bold" if item["name"] == default else ""),
                                 (f"  {human_bytes(item['size'])}", "grey62"),
                                 ("  default" if item["name"] == default else "", ACCENT),
                                 ("  in memory" if item.get("loaded") else "", BLUE))
            _row(table, "Assistant" if index == 0 else "", line)
        more = len(fitting) - len(shown)
        too_big = len(models) - len(fitting)
        if more or too_big:
            said = [f"{more} more that fit"] if more else []
            said += [f"{too_big} too big for this card"] if too_big else []
            _row(table, "", Text("+ " + ", ".join(said), style="grey50"))

    _section(table, "Settings")
    if settings.get("managed"):
        engine = Text.assemble(("UnlimitedSVG-UI starts and stops it", ""), (f"  {settings['engine_url']}", "grey62"))
    elif settings.get("external"):
        engine = Text.assemble(("⚠ started outside UnlimitedSVG-UI; left running at exit, and the assistant cannot use the GPU",
                                AMBER), (f"  {settings['engine_url']}", "grey62"))
    else:
        engine = Text.assemble(("not running; start it with: unlimitedsvg-ui engine", AMBER), (f"  {settings['engine_url']}", "grey62"))
    _row(table, "Model server", engine)
    _row(table, "Port", str(settings["port"]))
    if settings.get("managed") and info.get("ram_cap") is not None:
        _row(table, "RAM cap", Text("12 GB for the model server", style="") if info.get("ram_cap")
             else Text("none: no user systemd here, so the model server runs uncapped", style=AMBER))
    for name, value in (info.get("env") or {}).items():
        _row(table, "", Text.assemble((name, BLUE), ("=", "grey50"), value))

    _section(table, "Files")
    _row(table, "Data", info.get("data") or "")
    _row(table, "Model log", settings.get("log") or "")
    return table


def problems(info, settings):
    """Things that will stop a conversion, worst first: [(colour, text)]."""
    found = []
    model = info.get("model") or {}
    if not model.get("present") or not model.get("server"):
        found.append((RED, f"The model or its server is not installed, so nothing can be converted. Run {INSTALL}"))
    gpu = info.get("gpu")
    if gpu and gpu.get("total") and settings.get("managed") and not info.get("on_cpu"):
        free = gpu["total"] - (gpu["used"] or 0)
        if free < info.get("needed_mib", NEEDED_MIB):
            using = ", ".join(gpu.get("users") or [])
            found.append((AMBER, f"Only {gb(free)} of GPU memory is free and the model needs about "
                                 f"{gb(info.get('needed_mib', NEEDED_MIB))}." + (f" In use by: {using}." if using else "")))
    return found


def render(info, settings, width):
    """The whole banner, as one renderable."""
    parts = []
    if width >= WIDE:
        header = Table.grid(padding=(0, 4))
        header.add_column(no_wrap=True)
        header.add_column(vertical="middle")
        header.add_row(gradient(MARK), title_block(settings))
        parts.append(Padding(header, (1, 0, 0, 2)))
    else:
        parts.append(Padding(gradient(MARK_SMALL), (1, 0, 0, 2)))
        parts.append(Padding(title_block(settings), (1, 0, 0, 2)))
    parts.append(Padding(details(info, settings), (0, 0, 0, 2)))
    for colour, text in problems(info, settings):
        parts.append(Padding(Text.assemble(("⚠ " if colour == AMBER else "✖ ", f"bold {colour}"), (text, colour)), (1, 0, 0, 2)))
    parts.append(Text(""))
    parts.append(Rule(Text(" activity ", style="grey62"), style="grey35"))
    return Group(*parts)


def plain(info, settings):
    """A few lines for a log file or a pipe, without the art."""
    gpu = info.get("gpu")
    model = info.get("model") or {}
    lines = [f"UnlimitedSVG-UI {__version__} by {STUDIO} - workspace at http://127.0.0.1:{settings['port']}",
             f"GPU: {gpu['name']}, {gb(gpu['used'] or 0)} of {gb(gpu['total'] or 0)} used" if gpu else "GPU: none found",
             (f"Conversion model: {'installed' if model.get('present') else 'missing, run ' + INSTALL}"
              f"; model server: {'managed by UnlimitedSVG-UI' if settings.get('managed') else settings['engine_url']}")]
    lines += [("ERROR: " if colour == RED else "WARNING: ") + text for colour, text in problems(info, settings)]
    return "\n".join(lines)


def print_banner(console, info, settings):
    if console.is_terminal and console.color_system:
        console.print(render(info, settings, console.width))
    else:
        console.print(plain(info, settings), highlight=False, markup=False)
