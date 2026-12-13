# usvg

Turns screenshots, slides, flat logos and icons into SVG you can edit, using
Baidu's [Unlimited-SVG](https://huggingface.co/baidu/Unlimited-SVG) model on
your own GPU. Nothing leaves the machine.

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

Start the model server in one terminal. It is ready after about two minutes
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

The web page takes an image by drop, file picker or paste, draws the SVG as the
model writes it, and offers the SVG and a PNG for download.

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

Compare the SVG with the image before you rely on it. `--diff`, or "Show
differences" on the web page, shows where to look.

## Safety notes

- Loading the model runs Python code shipped with it. That code was read at the
  pinned revision; read it again before changing the pin.
- The model server runs under a 12 GB memory cap, so a run that needs too much
  RAM stops by itself instead of taking the desktop session down.
- The server and the web page listen on this machine only.

## Development

```sh
uv run pytest                        # unit tests, no GPU needed
python3 tests/mock_engine.py         # stand-in model server on port 10001
uv run usvg --engine-url http://127.0.0.1:10001/v1 convert image.png
```

The benchmark that decided the scope is in [bench/](bench/).
