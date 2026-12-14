# usvg

Turns screenshots, slides, flat logos and icons into SVG you can edit, using
Baidu's [Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) model on
your own GPU. Nothing leaves the machine.

![The usvg workspace converting three images, with the image and the SVG side by side, then selecting a layer and changing a colour](docs/demo.gif)

Three real conversions on an RTX 4070, in real time, followed by a quick edit.

The output has named groups, real `<text>` elements and few path nodes, so it
opens cleanly in Inkscape or Figma. A tracer gives a closer picture but
thousands of nodes and no text.

## What it handles

| Input | Result |
| --- | --- |
| Clean digital images: screenshots, slides, flat logos, icons, simple charts and diagrams | Usually usable as it comes out |
| Dense diagrams, textured or badge-style logos | Often wrong; check carefully |
| Photos, photographed whiteboards, pencil sketches | Out of scope: slow and poor |

The background and the reasons are in
[the proposal](unlimited-svg-build-proposal.md).

## Set up

You need an NVIDIA GPU with 12 GB of memory and nothing else using most of it.

1. Install the tool: `uv sync`
2. Fetch the model code and weights:
   [third_party/README.md](third_party/README.md)
3. Build the model server's environment: the vLLM steps under "Environments"
   in [bench/README.md](bench/README.md), including the three-setting patch

## Use

The quick way is `./start.sh`: it starts the model server, waits until it is
ready, starts the web page and opens it in your browser. Ctrl+C stops all of
it.

To run the parts yourself, start the model server in one terminal. It is ready after about two minutes
and stays up until you stop it with Ctrl+C.

```sh
uv run usvg engine
```

Then convert from another terminal:

```sh
uv run usvg convert logo.png                    # writes logo.svg beside it
uv run usvg convert logo.png -o out.svg --png 2048 --diff
uv run usvg batch screenshots/ -o svg/ -r       # a folder; writes usvg-report.json
uv run usvg serve                               # web page at http://127.0.0.1:8765
```

### Workspace

`usvg serve` runs the workspace at http://127.0.0.1:8765; `./start.sh` also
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

Areas the check found different are outlined; click one to zoom to it.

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
| Move | Drag the selection (Shift keeps it to one axis), or use the arrow keys (Shift moves 10 units) |
| Resize | Drag a handle on the selection box; Shift on a corner keeps the proportions |
| Rotate | Drag the round handle above the box; Shift turns in 15° steps |
| Change the order | To front, Forward, Backward, To back, or `]` and `[` |
| Group, ungroup | Ctrl+G, Ctrl+Shift+G |
| Duplicate, delete | Ctrl+D, Delete |
| Align | Select two or more, then use the align buttons |
| Pan when shapes are in the way | Hold Space and drag, or drag with the middle button |

The inspector on the right works on the same document:

| Tab | What you can do |
| --- | --- |
| Layers | See the SVG's named groups; hide, rename or delete them; set the fill, stroke, stroke width and opacity of the selection |
| Colours | Change a colour everywhere it is used |
| Text | Reword any text |
| Code | Read the source; click a tag to select that element; copy the SVG |

Every edit can be undone (Ctrl+Z) and redone (Ctrl+Shift+Z), and edits are
saved as you go. After editing, "Check against the image" scores the result
again.

There is no pen tool, no editing of a path's points and no combining of
shapes.

**Export.** Download the SVG, a PNG at the width you choose, or every finished
conversion as a zip.

Conversions are stored in `~/.local/share/usvg/history` (set `USVG_HOME` to
move it), up to 100, oldest removed first. "Clear history" in the page deletes
them.

### Command options

| Option | Effect |
| --- | --- |
| `--png WIDTH` | Also write `NAME.render.png`, the SVG rendered at that width |
| `--diff` | Also write `NAME.diff.png`, marking where the SVG differs from the image |
| `--retries N` | Extra attempts after a bad first one (default 2) |
| `--no-clean` | Keep the model's output as written |
| `--json` | Print the result as JSON |
| `--force` | Replace an existing output file |

`convert` refuses to replace an existing file without `--force`. `batch` skips
images whose output exists unless you pass `--overwrite`.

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

## Check the result

The tool reports a similarity score and warns when areas differ from the
image. It does not catch everything:

- **Missing thin lines can go unflagged.** A dropped connector or hairline
  changes too few pixels to register.
- **A valid file can still be wrong.** In testing, a bar chart lost two bars
  and a donut chart gained a segment. Both are flagged, but only you can judge
  the fix.

Compare the SVG with the image before you rely on it. `--diff`, or the
Differences mode in the workspace, shows where to look.

## Safety notes

- Loading the model runs Python code shipped with it. That code was read at the
  pinned revision; read it again before changing the pin.
- The model server runs under a 12 GB memory cap, so a run that needs too much
  RAM stops by itself instead of taking the desktop session down.
- The server and the web page listen on this machine only.
- The workspace places the SVG in the page as live elements, so every SVG is
  first reduced to known drawing elements and attributes: scripts, event
  handlers and links to other sites are removed.

## Development

```sh
uv run pytest                        # unit tests, no GPU needed
python3 tests/mock_engine.py         # stand-in model server on port 10001
uv run usvg --engine-url http://127.0.0.1:10001/v1 convert image.png
```

To record the demo animation again, with the model server and `usvg serve`
running (needs Chromium):

```sh
USVG_HOME=$(mktemp -d) uv run usvg serve     # an empty history for the picture
uv run python scripts/record_demo.py IMAGE [IMAGE ...] --tour --out docs/demo.gif
```

The benchmark that decided the scope is in [bench/](bench/).
