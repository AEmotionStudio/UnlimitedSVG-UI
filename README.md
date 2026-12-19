<div align="center">

# UnlimitedSVG-UI

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge)](LICENSE)
[![Platform: Linux](https://img.shields.io/badge/Platform-Linux-blue?style=for-the-badge&logo=linux&logoColor=white)](#what-you-need)
[![Windows and Mac: experimental](https://img.shields.io/badge/Windows_%26_Mac-experimental-lightgrey?style=for-the-badge)](#what-you-need)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](pyproject.toml)
[![Graphics card: 8 GB or more](https://img.shields.io/badge/GPU-8_GB%2B-purple?style=for-the-badge)](#what-you-need)
[![Model: Unlimited-SVG](https://img.shields.io/badge/Model-Unlimited--SVG-orange?style=for-the-badge)](https://huggingface.co/baidu/Unlimited-SVG)
[![llama.cpp builds](https://img.shields.io/github/actions/workflow/status/AEmotionStudio/llama.cpp-unlimited-svg/build.yml?branch=main&style=for-the-badge&label=llama.cpp%20builds)](https://github.com/AEmotionStudio/llama.cpp-unlimited-svg/actions/workflows/build.yml)

</div>

Turns screenshots, slides, flat logos and icons into SVG you can edit, using
Baidu's [Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) model on
your own GPU. Nothing leaves the machine.

![The UnlimitedSVG-UI workspace converting a slide beside its image, then a logo. The logo's lettering is rewritten as text, a peak is drawn with the pen and joined to the top bar, its point is pulled up and it is recoloured. The assistant then makes a bar blue and the name bigger, and the page switches to its dark theme](https://github.com/AEmotionStudio/UnlimitedSVG-UI/releases/download/assets-v1/demo.gif)

Two real conversions on an RTX 4070, then the logo reworked: lettering the model drew badly is written as text, a shape is drawn and combined with another, and the assistant (a local Ollama model) makes the last changes. Nothing is sped up; pauses where the screen does not change are cut to 1.5 seconds, which is mostly the wait while the card is handed from the conversion model to the assistant.

The output has named groups, real `<text>` elements and few path nodes, so it
opens cleanly in Inkscape or Figma. A tracer gives a closer picture but
thousands of nodes and no text.

## What it handles

| Input | Result |
| --- | --- |
| Clean digital images: screenshots, slides, flat logos, icons, simple charts and diagrams | Usually usable as it comes out |
| Dense diagrams, textured or badge-style logos | Often wrong; check carefully |
| Photos, photographed whiteboards, pencil sketches | Out of scope: slow and poor |

The benchmark behind this is in [bench/](bench/).

## Set up

On Linux, or a Mac with Apple Silicon:

```sh
git clone https://github.com/AEmotionStudio/UnlimitedSVG-UI
cd UnlimitedSVG-UI
./start.sh
```

On Windows, download the folder (Code → Download ZIP on GitHub, then Extract
All) or clone it, and double-click `start.bat`.

> **Windows and Mac are experimental.** The model's program was built and
> tested on both, but the app itself has only been used on Linux so far. Reports are welcome.

The first time, the start script checks the computer, lists what is missing
and asks before downloading: first the app (0.8 GB), then the model and the
program that runs it (4 or 15 GB, see below). Say no to the second and the
workspace opens for editing and exporting only; it asks again next time. An
interrupted download resumes.

`./install.sh` (`install.bat` on Windows) does the installing without starting,
and `./install.sh --yes` (`install.bat -Yes`) does it without asking. To
update, run `git pull`, then start it again. To remove UnlimitedSVG-UI, delete
the folder.

### What you need

Editing and exporting work on any of these systems. Converting images needs
one of the following; the installer picks it for you.

| Computer | Runs the model with | Download |
| --- | --- | --- |
| Linux or WSL2 with an NVIDIA card of 12 GB and a driver that supports CUDA 13 | vLLM | about 15 GB |
| Windows or Linux with another graphics card of 8 GB or more | llama.cpp | about 4 GB |
| Mac with Apple Silicon and 16 GB of memory or more | llama.cpp | about 4 GB |
| No such card, but 12 GB of memory or more | llama.cpp on the processor: more than a minute for a small icon, much longer for a busy image | about 4 GB |

Only x86-64 processors are supported on Windows and Linux. llama.cpp needs
about 6.6 GB of the card's memory free, vLLM about 9.3 GB. Keep 5 GB of disk
free for llama.cpp, or 18 GB for vLLM. [Ollama](https://ollama.com) is
optional, for the Assistant tab only.

On Linux, `./install.sh --llama` chooses llama.cpp even where vLLM would work.
On 43 test images with an RTX 4070 the two did equally well: 34 complete SVGs
with vLLM and 38 with llama.cpp from one attempt each, with a median
similarity of 0.97 for both. llama.cpp wrote faster (338 tokens per second
against 273) but took about a second longer to begin each image, and its very
first image takes up to a minute longer while the graphics driver prepares.
It has been tested with that one card; AMD, Intel and Apple graphics should
work, but have not been tried with the app. Cards with 6 GB are too small.

vLLM takes what graphics memory is free when it starts, less 600 MB for itself
and the rest of the desktop, up to 80% of the card. A browser or video player
holding a gigabyte or two is fine; with too little free, `unlimitedsvg-ui
engine` says what to close. These settings change the choices:

| Variable | Effect |
| --- | --- |
| `UNLIMITEDSVG_RUNNER` | `vllm` or `llama.cpp`, when both are installed |
| `UNLIMITEDSVG_DEVICE` | The graphics card llama.cpp uses, such as `Vulkan1`, or `none` for the processor |
| `UNLIMITEDSVG_GPU_SHARE` | The share of the card vLLM takes, such as `0.75` |

You do not need to install Python or uv. The installer downloads uv if you do
not have it, and always uses its own Python 3.12, whatever Python the system
has.

### Everything stays in this folder

Like ComfyUI, UnlimitedSVG-UI keeps all its files in the folder you cloned. Delete the
folder and it is gone.

| Folder | Holds |
| --- | --- |
| `.uv/` | uv, if it was not already installed; its Python 3.12 and download cache |
| `.venv/` | UnlimitedSVG-UI |
| `.venv-vllm/` | With vLLM: the model server, PyTorch and CUDA libraries |
| `runner/` | With llama.cpp: the model server |
| `models/` | The conversion model, in `models/unlimited-svg/` (vLLM) or `models/unlimited-svg-gguf/` (llama.cpp) |
| `data/` | Conversion history, the model server's log and its compiled kernels |
| `data/tmp/` | Temporary files, cleared each time UnlimitedSVG-UI or the model server starts |

Nothing goes to the system's `/tmp`. The one exception is a folder path so
long that the model server's sockets would not fit in `data/tmp` (over about 70
characters): then only the sockets, which hold no data, go to a private folder
in `$XDG_RUNTIME_DIR` (or `/tmp` if that is not set), and the log says so. Ollama, if you use it, keeps its
models in its own place.

vLLM runs under a 12 GB RAM cap where a user systemd is available,
so a run that needs too much stops by itself instead of taking the desktop
down. Without one (most containers, and WSL2 unless systemd is turned on) it
runs without the cap and says so.

### Use another computer's model

A computer that cannot run the model can use the model server of one that can.
Install only the app there (say no to the model).

The model server only accepts connections from its own machine, so reach it
through an SSH tunnel:

```sh
ssh -N -L 10000:127.0.0.1:10000 you@gpu-machine     # leave this running
.venv/bin/unlimitedsvg-ui convert logo.png          # uses http://127.0.0.1:10000/v1
```

The workspace uses it too: with the tunnel open, start it as usual.

## Use

The quick way is `./start.sh`: it starts the workspace, which loads the model
server in the background, and opens it in your browser. The model server is
ready in about a minute with vLLM and a few seconds with llama.cpp; the first
start after installing takes longer. Ctrl+C stops all of it. On Windows, use
`start.bat`; closing its window also stops everything.

The terminal opens with a banner: this computer (system, CPU, memory, disk,
GPU and how much of its memory is free), the conversion model and the
assistant models Ollama has, the settings in effect, and anything that will
stop a conversion. Below it is a log of what happens, one line per event: the
model server loading, step by step, then each conversion and attempt with its
similarity, and each assistant request and tool call. If the model server stops
while starting, the lines of its log that say why are shown. At the bottom, a
panel shows the GPU, who holds it, and the conversions and assistant request
running now, with tokens per second.

| Option | Effect |
| --- | --- |
| `./start.sh --no-browser` | Do not open the browser |
| `./start.sh --quiet` | Banner and log, without the live panel |
| `./start.sh --plain` | No colour, art or live panel; one line per event, for a log file |
| `PORT=9000 ./start.sh` | Use another port for the web page |

On Windows these are `start.bat -NoBrowser`, `-Quiet`, `-Plain` and `-Port 9000`,
and the commands below are in `.venv\Scripts\` instead of `.venv/bin/`.

Output sent to a file or a pipe is plain on its own, and so is any terminal
with `NO_COLOR` set.

To run the parts yourself, start the model server in one terminal. It is ready
after about a minute and stays up until you stop it with Ctrl+C.

```sh
.venv/bin/unlimitedsvg-ui engine
```

Then convert from another terminal:

```sh
.venv/bin/unlimitedsvg-ui convert logo.png                    # writes logo.svg beside it
.venv/bin/unlimitedsvg-ui convert logo.png -o out.svg --png 2048 --diff
.venv/bin/unlimitedsvg-ui batch screenshots/ -o svg/ -r       # a folder; writes unlimitedsvg-ui-report.json
.venv/bin/unlimitedsvg-ui check logo.png logo.svg             # compare any SVG with its image; no model needed
.venv/bin/unlimitedsvg-ui export logo.svg -f pdf              # also eps, png, themed-svg, tokens-css, tokens-json,
                                                   # react-tsx, react-jsx, animated-svg
.venv/bin/unlimitedsvg-ui icons icons/ -o out/ --react tsx    # square 24-unit icons in currentColor, from images or SVGs
.venv/bin/unlimitedsvg-ui serve                               # web page at http://127.0.0.1:8765
```

### Workspace

`unlimitedsvg-ui serve` runs the workspace at http://127.0.0.1:8765; `./start.sh` also
opens it in your browser.

**Convert.** Drop, choose or paste one or more images. They convert in turn;
the list on the left shows what is waiting, running and done, and keeps earlier
conversions between sessions.

**Compare.** The canvas shows the image and the SVG together. Scroll to zoom,
drag to pan.

| Mode | Shows |
| --- | --- |
| Slider | Image on one side of a divider, SVG on the other; drag the divider |
| Side by side | Image and SVG next to each other |
| Overlay | SVG over the image at an opacity you set |
| Differences | The SVG with its differences from the image tinted red |
| SVG only | The SVG alone, the clearest view for editing |

Areas the check found different are outlined in red; click one to zoom to it.
"Show differing areas" above the canvas hides the outlines.

**Redraw an area.** The model sees the whole image squeezed into one
2048-pixel square, so small text and fine detail in a busy image can come out
wrong. Press Redraw area, then drag over the part that is wrong, or click one
of the red outlines. The model draws a crop around that area on its own, so it
sees it much larger, and the result replaces the area: shapes of the old
result that lie entirely inside it are removed, and the new drawing is placed
on top, clipped to the area. It is kept only if the area then matches the
image better; otherwise nothing changes.

A redraw is judged by its text first, then by its pixels. One that makes the
area's text disagree with the image in more places is never kept, however
much closer it looks; one that fixes text is kept even if it looks up to 2
points less alike. Each try is also judged as its text alone, put in place of
the old text over the old shapes, for when the model reads the words right
but draws the pictures worse; whichever matches the image better is kept,
and the message says which.

The area is widened first to take in shapes it cuts through (a title, an
emblem) when a good part of them is inside it, so half of an old shape is not
left beside the new one; large shapes such as a background do not widen it.
The model draws the whole crop, so whatever its drawing has outside the area
is dropped rather than kept out of sight. It takes about as long as a short
conversion, is one undo step, and can be cancelled.

**Redraw flagged areas**, under the canvas, does this for every area outlined
in red, one after another: neighbouring outlines are joined and large clusters
split into pieces of at most three by three, so each crop stays small. Each
area that improves is its own undo step, and the strip shows which one is
being drawn.

The redrawn area is its own group (`redrawn-1`, `redrawn-2` and so on), drawn
on top of everything else. Shapes that only touch its edge stay and are covered
where they pass under it, and a line or edge can show a small step at the
boundary.

In testing on a busy social-media card, redrawing the header, a stats panel
and an activity grid raised the card's similarity from 0.69 to 0.73. The grid
and header came out clearly better; a large stylised number was still not
right. Judging by text turned down a legend redraw that looked closer but lost
two percentages, and took the next try, which had them all. On that card the
whole redraw beat its text alone every time. The score can rate an area
better when it looks worse (a fixed title can come with a plainer emblem), so
look at the result, and undo it if it is not.

**Draw from a description.** With [ComfyUI](https://www.comfy.org) running on
this computer, the box at the top of the list on the left draws a picture
from a description and converts it, so an SVG can start from words. UnlimitedSVG-UI does
not ship an image model; it uses the text-to-image workflow you set up in
ComfyUI, with whatever model that uses:

1. In ComfyUI, open a text-to-image workflow that ends in a Save Image node.
2. Put `{{prompt}}` where the description goes, in the positive prompt text.
   Optionally put `{{seed}}`, `{{width}}` and `{{height}}` (each on its own,
   as a value) where those go; the picture is then 1024 pixels square.
3. Export it with Workflow → Export (API), as
   `data/comfyui/text-to-image.json` in this folder.

Until that file exists the box is not shown; while ComfyUI is not running it
says so. "Flat style" asks for a flat illustration with few colours on a plain
background, which converts to clean shapes; turn it off to send your words as
they are. ComfyUI takes the graphics card while it draws: UnlimitedSVG-UI unloads the
conversion model and the assistant's model first, and afterwards asks
ComfyUI to free its memory so the conversion model can load again. Set
`UNLIMITEDSVG_COMFYUI_URL` if ComfyUI is not at http://127.0.0.1:8188, and
`UNLIMITEDSVG_COMFYUI_WORKFLOW` to use a workflow file kept elsewhere. MCP clients
get `draw_image`.

**Choose an attempt.** When the first attempt is poor the tool tries again at a
higher temperature. Every attempt is kept and shown under the canvas with its
score. Click one to use it, or press Try again for another. You can cancel a
conversion while it runs.

**Edit.** The SVG on the canvas is live: click a shape to select its layer,
then work on it directly. Editing is available in every mode except
Differences.

| To | Do this |
| --- | --- |
| Select | Click a layer. Shift+click adds or removes one. Ctrl+A selects all |
| Select a shape inside a layer | Double-click it, or Ctrl+click |
| Add a rectangle, ellipse, line or text | The Add menu above the canvas; it appears in the middle of the sheet |
| Move | Drag the selection (Shift keeps it to one axis), or use the arrow keys (Shift moves 10 units) |
| Resize | Drag a handle on the selection box; Shift on a corner keeps the proportions |
| Rotate | Drag the round handle above the box; Shift turns in 15° steps |
| Change the order | The four Order icons (to front, forward, backward, to back), or `]` and `[` |
| Group, ungroup | Ctrl+G, Ctrl+Shift+G |
| Duplicate, delete | Ctrl+D, Delete |
| Align | Select two or more, then use the align buttons |
| Pan when shapes are in the way | Hold Space and drag, or drag with the middle button |

The inspector on the right works on the same document:

| Tab | What you can do |
| --- | --- |
| Layers | See the SVG's named groups; hide, rename or delete them; set the fill, stroke, stroke width and opacity of the selection |
| Colours | Change a colour everywhere it is used; merge colours that look the same |
| Text | Reword any text |
| Code | Read the source; click a tag to select that element; copy the SVG |

**Merge similar colours.** The model picks each shape's colour on its own, so
one yellow can come out five slightly different ways. At the top of the
Colours tab, choose how alike colours must be (nearly identical, very alike
or alike) and press Merge: each group becomes its most used colour, in one
undo step, and the palette is short enough to recolour a swatch at a time.
Colours used in gradients are left alone, since merging them can flatten a
soft gradient. On a busy social-media card, "very alike" took 75 colours to
47 and the similarity to the image stayed within 0.001.

Every edit can be undone (Ctrl+Z) and redone (Ctrl+Shift+Z), and edits are
saved as you go. After editing, "Check against the image" scores the result
again.

**Edit points.** To change a shape's form, select it and press Edit points, or
double-click it once it is selected. A layer that holds a single shape works
too.

| To | Do this |
| --- | --- |
| Move points | Drag, or use the arrow keys (Shift moves 10 units). Shift+click selects several, Ctrl+A all |
| Bend a curve | Select a point and drag its handles. The handles of a smooth point stay in line; hold Alt to move one alone |
| Add a point | Double-click the outline. The form does not change until you move the point |
| Remove points | Delete |
| Make a point sharp or smooth | Corner, Smooth |
| Finish | Esc, Enter, Done, or click something else |

A rectangle, circle or other basic shape becomes a path the first time you
move one of its points.

**Draw with the pen.** Press Pen (or P), then click on the sheet to place
corners, or press and drag to place a point the line curves through. Shift
keeps to level, upright and 45° steps, Backspace takes back the last point,
and holding Space pans. Click the first point to close the shape and fill it;
press Enter or double-click to end an open line instead. Esc stops without
drawing anything. The result is one undo step, and its points can be edited.

**Combine shapes.** Select two or more shapes or layers and use the Combine
buttons:

| Button | Result |
| --- | --- |
| Unite | One shape of everything they cover |
| Subtract | The lowest one, with the form of the others cut out of it |
| Intersect | Only the part where they all overlap |
| Exclude | Everything except the parts where they overlap |

The result takes the colour and place of the lowest shape, and the others are
removed. Subtracting from a layer cuts every shape in it and leaves each its
colour, so you can punch a hole through a whole drawing. Curves stay curves. A
line counts as the area its stroke covers. Text cannot be combined. Every
result is checked against a picture of what it should cover; on very tangled
curves that cannot be worked out exactly, nothing is changed and the page says
so.

**Ask the assistant.** The Assistant tab hands the editor to a language model
running on your computer through [Ollama](https://ollama.com). Type what you
want ("make the title bigger and move the logo to the top right") and it
makes the changes with the same tools you use, one at a time, while you watch
the canvas. Select something first and "this" means your selection. Each
request is one undo step, and Stop ends it at once. More under
[Assistant and MCP](#assistant-and-mcp).

**Export.** Download the SVG, a PNG at the width you choose, or every finished
conversion as a zip. The second row of export controls offers other formats:

| Format | What you get |
| --- | --- |
| PDF, EPS | The drawing as vectors, with its text as text, for print and other design programs |
| SVG with light and dark colours | One SVG whose colours follow the viewer's light or dark setting. The drawing's own colours stay as they are; the other scheme is worked out a colour at a time |
| Colour tokens, CSS or JSON | Every colour named by its hue (`--blue-1`, `--blue-2`, lightest first), with light and dark values |
| React component, TSX or JSX | A component that takes the usual SVG props, so `className` and `width` work |
| Animated SVG | Layers fade in one after another, or lines draw on. Plain CSS, and still for people who ask for less motion |

"No background" leaves out the shape that fills the sheet behind everything.
"As an icon" frames the drawing in a 24-unit square with even margins and,
when it has one colour, draws it in `currentColor` so it takes the colour of
the text around it. Both apply to the SVG and PNG downloads too.

Working out the dark colours one at a time cannot see context: on a busy
card, white text on a lime block stays white while the block gets lighter, so
check a themed SVG before you use it.

Conversions are stored in `data/history`, up to 100, oldest removed first.
"Clear history" in the page deletes them. Set `UNLIMITEDSVG_HOME` to keep `data/`
somewhere else.

### Assistant and MCP

Both are a thin layer over the editor's own operations, so a change made by a
model is saved, undoable and shown in the page like one made by hand.

**The assistant** needs Ollama running and a model that supports tool calls.
Pick the model in the Assistant tab; ones too big for the GPU are marked and
will be slow. On 18 fixed requests checked by code (recolour, reword, move to
a corner, resize, align, level a tilted shape, add, duplicate, a request it
should decline, a document that tries to give it orders), the three installed
models that fit a 12 GB card passed 17 or 18 (14 or 15 before the tools
were adjusted using those same requests). A request usually takes a few
seconds once the model is loaded. Details in [bench/README.md](bench/README.md).

It can also merge shapes and cut one out of another.

It does well with requests about named layers, colours, wording and position.
It is weaker at anything that needs judging the picture by eye, because it
works from the outline, not from the image. Sending the models that can see a
picture of the document was tried and did not help
([numbers](bench/README.md#assistant-probe)).

The assistant can only edit the open document. It has no access to files,
the network or a shell. Wording inside a converted image reaches the model and
could try to steer it; the most it can do is make edits you can undo.

**Sharing the GPU.** The conversion model uses about 10 GB of a 12 GB card with vLLM
(6.6 GB with llama.cpp), so it and the assistant's model take turns. When started with `./start.sh` (or
`unlimitedsvg-ui serve --manage-engine`), the workspace does this itself:

| You do | The workspace does |
| --- | --- |
| Ask the assistant something | Unloads the conversion model, then Ollama loads the assistant's model |
| Add an image afterwards | Unloads the assistant's model and loads the conversion model again (about a minute with vLLM, a few seconds with llama.cpp), then converts |
| Stop the workspace | Stops the conversion model and unloads the assistant's model, so the card is free for the next start |

The top bar shows which one is loaded. The workspace only stops a model server
it started. If you started one yourself with `unlimitedsvg-ui engine`, it leaves it alone
and the assistant tells you so. Other programs on the GPU are never touched.
If one of them leaves too little memory for the conversion model, the page
names what is using the card. For a model Ollama loaded for something else,
it also gives the `ollama stop` command that frees it.

**MCP server.** While the workspace runs, the same tools are available to any
MCP client at `http://127.0.0.1:8765/mcp`. For Claude Code:

```sh
claude mcp add --transport http unlimitedsvg-ui http://127.0.0.1:8765/mcp
```

A client can convert an image file, list documents, read a document's
outline (every layer with its name, colours, wording and position), make any
edit the editor can, render a PNG to look at, check the result against the
original image, and export the SVG. Edits appear in the page as they happen.
The server answers only requests from this computer.

| Tools | |
| --- | --- |
| Look | `list_documents`, `get_outline`, `find`, `get_selection`, `render`, `check_against_image` |
| Colour and text | `set_fill`, `set_stroke`, `set_stroke_width`, `set_opacity`, `replace_colour`, `merge_similar_colours`, `set_text`, `rename` |
| Arrange | `move`, `move_to`, `resize`, `rotate`, `align`, `reorder`, `group`, `ungroup`, `duplicate` |
| Add and remove | `add`, `delete`, `hide`, `show` |
| Form | `get_path`, `set_path`: a shape's form as path data; `draw_path`: a new shape from path data; `combine`, `cut_out`: one shape from several |
| History and files | `undo`, `redo`, `convert_image`, `draw_image`, `export_svg`, `save_as` |
| Redraw | `redraw_area`: an area given in sheet units, or every flagged area |

`get_path`, `set_path` and `draw_path` are for MCP clients only: small local models do not
write path data reliably.

`redraw_area` is for MCP clients only. The assistant holds the graphics card
while it works, so it could not hand it to the conversion model and wait.

### Command options

| Option | Effect |
| --- | --- |
| `--png WIDTH` | Also write `NAME.render.png`, the SVG rendered at that width |
| `--diff` | Also write `NAME.diff.png`, marking where the SVG differs from the image |
| `--retries N` | Extra attempts after a bad first one (default 2) |
| `--no-clean` | Keep the model's output as written |
| `--no-text-check` | Do not read the image's text and compare it with the SVG's |
| `--json` | Print the result as JSON |
| `--force` | Replace an existing output file |

`convert` refuses to replace an existing file without `--force`. `batch` skips
images whose output exists unless you pass `--overwrite`.

`export` takes `--transparent`, `--icon SIZE`, `--single-colour`,
`--animation fade|draw` and `--width` (for PNG), and writes next to the SVG
unless you give `-o`. `icons` converts each image with the model, then frames
each drawing on a `--size` grid (default 24); `--keep-colours` keeps a
one-colour icon's colour instead of `currentColor`.

## What happens to an image

1. The image is padded to a square and sent to the model.
2. The output is watched as it arrives. If the model starts repeating itself,
   the attempt is stopped early.
3. Broken output (cut off, looped, missing its opening tag) is repaired where
   possible.
4. The SVG is rendered and compared with the image. An attempt that is invalid
   or differs too much is retried at a higher temperature, and the best
   attempt is kept.
5. The SVG is cleaned: the padding is cropped away, model-only attributes are
   removed, and rectangles drawn as paths become `<rect>`. A cleanup step is
   kept only if the picture still renders the same.
6. In the workspace, any area can then be redrawn from a larger crop of the
   image and spliced back in (see [Workspace](#workspace)).

## Check the result

The tool reports a similarity score and warns when areas differ from the
image. It also reads the image's text with an OCR model (RapidOCR, on the
CPU, installed with UnlimitedSVG-UI) and compares it with the SVG's text. A number with the right shape but the wrong digits passes the picture
check, so this is what catches "2,447" written as "2-47". Each place where the
two disagree is listed under the canvas and outlined in amber, and printed as
a TEXT line by `convert`, `batch` and `check`:

| Problem | What you can do |
| --- | --- |
| The SVG's text says something else | Use the image's wording with one click (when the text is a single element), redraw the area, or show it. With two or more, "Use the image's wording in all N places" does them in one step |
| The image's text is not text in the SVG | Write it as text: the image's words go in its place, in the ink's colour and weight, fitted to the letters, and shapes in that colour inside the letters' box are removed. Or redraw the area. A logo drawn as shapes is reported too and is usually fine as it is |
| The SVG has text the image does not | Delete it, or redraw the area |

The image's text is read once per conversion, in a second or two, and kept
with it. "Check against the image" compares the text again after edits. MCP
clients get the same report from `check_against_image`, and fix it with
`set_text` and `write_as_text`.

Written text uses a plain sans-serif font, so a display face comes out
plainer than in the image; the words, size, weight and place match. "Use the
image's wording everywhere" never deletes text, since the OCR can miss small
text that is really there.

On the command line the text check adds a second or two per image; skip it
with `--no-text-check`. `unlimitedsvg-ui check IMAGE SVG` compares any SVG with its
image, picture and text, and exits with 1 when something differs, for use in
scripts.

It does not catch everything:

- **Missing thin lines can go unflagged.** A dropped connector or hairline
  changes too few pixels to register.
- **A valid file can still be wrong.** In testing, a bar chart lost two bars
  and a donut chart gained a segment. Both are flagged, but only you can judge
  the fix.
- **The OCR can misread too.** It reads plain and display text well, but very
  small, curved or decorated text may be misread or skipped, and its reading
  is what the SVG is compared with.

Compare the SVG with the image before you rely on it. `--diff`, or the
Differences mode in the workspace, shows where to look.

## Safety notes

- With vLLM, loading the model runs Python code shipped with it. That code was read at the
  pinned revision; read it again before changing the pin.
- Where a user systemd is available, vLLM runs under a 12 GB
  memory cap, so a run that needs too much RAM stops by itself instead of
  taking the desktop session down.
- The server and the web page listen on this machine only.
- The workspace places the SVG in the page as live elements, so every SVG is
  first reduced to known drawing elements and attributes: scripts, event
  handlers and links to other sites are removed.
- The assistant and MCP clients can only use the editing tools. Two of them
  touch files, and only for an MCP client: `convert_image` reads an image file
  you name, and `export_svg` writes a new `.svg` file and never replaces one.
- The MCP server refuses requests whose `Host` or `Origin` is not this
  computer, so a web page elsewhere cannot reach it through your browser.

## Development

What changed in each version is in [CHANGELOG.md](CHANGELOG.md).

If `install.sh` downloaded uv for you, it is `.uv/bin/uv`. When you run uv
yourself, set `UV_PYTHON_INSTALL_DIR=.uv/python` so any Python it downloads
stays in the folder too; its download cache already does (`pyproject.toml`).

```sh
uv run pytest                        # unit tests, no GPU needed
python3 tests/mock_engine.py         # stand-in model server on port 10001
uv run unlimitedsvg-ui --engine-url http://127.0.0.1:10001/v1 convert image.png
```

To try the assistant, text-to-SVG and the GPU hand-over without a GPU, use the
stand-ins for the models:

```sh
python3 tests/mock_ollama.py --script replies.json     # stand-in Ollama on port 11435
python3 tests/mock_comfyui.py --delay 1                # stand-in ComfyUI on port 8189; draws the flowchart
UNLIMITEDSVG_OLLAMA_URL=http://127.0.0.1:11435 UNLIMITEDSVG_ENGINE_NEEDED_MIB=0 \
UNLIMITEDSVG_COMFYUI_URL=http://127.0.0.1:8189 \
UNLIMITEDSVG_ENGINE_COMMAND="python3 tests/mock_engine.py" \
  uv run unlimitedsvg-ui --engine-url http://127.0.0.1:10001/v1 serve --manage-engine
```

The stand-in ComfyUI accepts any workflow, so for Draw from a description a
`data/comfyui/text-to-image.json` as small as
`{"6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}"}}}` does.

`bench/agent_probe.py` measures how well Ollama models drive the tools; see
[bench/README.md](bench/README.md).

To record the demo animation again (needs Chromium, Ollama, and a workspace
that manages the conversion model, so the two can take turns; `--ask ""`
leaves the assistant out):

```sh
UNLIMITEDSVG_HOME=$(mktemp -d) uv run unlimitedsvg-ui serve --manage-engine     # an empty history for the picture
uv run python scripts/record_demo.py --out data/demo.gif       # once the model is ready
```

The animation is not in the repository: it is attached to the `assets-v1` release. Replace it there with
`gh release upload assets-v1 data/demo.gif --clobber`.

The benchmark that decided the scope is in [bench/](bench/).

## Contributing

Issues and pull requests are welcome, and reports from Windows and Mac users
especially. Run `uv run pytest` before sending a change; it needs no graphics
card.

## Licence

UnlimitedSVG-UI is released under the [MIT licence](LICENSE).

It runs Baidu's [Unlimited-SVG](https://github.com/baidu/Unlimited-SVG) model,
which is also MIT licensed (Copyright (c) 2026 Baidu). It is downloaded from
[our mirror](https://huggingface.co/AEmotionStudio/Unlimited-SVG), an
unmodified copy, or [converted for llama.cpp](https://huggingface.co/AEmotionStudio/Unlimited-SVG-GGUF);
it is not included here. [llama.cpp](https://github.com/ggml-org/llama.cpp)
(MIT) comes from [our builds](https://github.com/AEmotionStudio/llama.cpp-unlimited-svg),
which add a proposed change that lets it run this model. `scripts/patch_vllm.py` is taken from its
README. The two photos among the benchmark's test images are scikit-image sample
images, released as CC0.

---

<div align="center">

**Developed by [Æmotion Studio](https://aemotionstudio.org/)**

[![YouTube](https://img.shields.io/badge/YouTube-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://www.youtube.com/@aemotionstudio/videos)
[![Discord](https://img.shields.io/badge/Discord-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/UzC9353mfp)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-F16061?style=for-the-badge&logo=ko-fi&logoColor=white)](https://ko-fi.com/aemotionstudio)

</div>
