# Changelog

What changed in UnlimitedSVG-UI, newest first. The version is still 0.1.0; nothing has
been released, so entries are grouped by the day the work was pushed.

## 2026-12-18

### Added

- **Windows and Mac, experimental.** `start.bat` and `install.bat` do on
  Windows what `start.sh` and `install.sh` do on Linux and Macs with Apple
  Silicon. Nobody has used the app on a real Windows computer or Mac yet.
- **A second way to run the model.** llama.cpp runs it on graphics cards of
  8 GB or more, not only NVIDIA's, with a 4 GB download instead of 15, and
  slowly without a card. The installer uses it where vLLM cannot run;
  `./install.sh --llama` chooses it anyway. Linux with a 12 GB NVIDIA card
  still uses vLLM.
- **Any computer can edit.** The installer no longer stops on one that cannot
  run the model.

### Changed

- **usvg is now UnlimitedSVG-UI.** The old name belongs to a well-known SVG
  tool. The command is `unlimitedsvg-ui`, the Python package
  `unlimitedsvg_ui`, and settings start with `UNLIMITEDSVG_` instead of
  `USVG_`; the old names no longer work. Batch reports are now
  `unlimitedsvg-ui-report.json`. After updating, run `./install.sh` once: it
  does not download the model or its server again, and history in `data/` is
  kept. Entries below use the old name.
- **`./start.sh` installs what is missing.** It checks each time, lists what
  it would download and asks: first the app, then the model and its server.
  Without those the workspace still opens for editing. `./install.sh` is still
  there to install without starting.
- **Models live in `models/`.** The conversion model moved from
  `third_party/unlimited-svg/model` to `models/unlimited-svg`.
- **The model comes from our mirror.** `install.sh` downloads it from
  `AEmotionStudio/Unlimited-SVG` on Hugging Face, an unmodified copy of Baidu's
  at the revision used so far. An existing install downloads it once more
  (6.3 GB) the next time `install.sh` runs.
- **New demo.** The README's animation shows the new name, the pen, combining
  shapes, moving points, writing lettering as text and the dark theme.
  `scripts/record_demo.py` films it with real mouse and keyboard events.

### Fixed

- **Nothing is reported to Microsoft.** ONNX Runtime, which the text check
  uses, sends usage reports by default. That is now turned off.
- **Nothing is left in the home folder.** The model server's `~/.humming` and
  ONNX Runtime's device id in `~/.cache` are no longer made.
- **"Write as text" clears misshapen letters.** Letters the model drew too
  large or too low reached out of the line and were left lying behind the
  new text. They now go with the rest of their group.
- **Stopping works with the page open.** Ctrl+C waited for every open page to
  disconnect, so with a browser tab open the app could hang and keep the
  graphics card. It now ends those connections itself, and gives anything
  else still open five seconds.
- **Restarting right after stopping works.** For about a minute after usvg
  stopped, starting it again said port 8765 was already in use.
- **Switching between attempts is quick.** Choosing an attempt cleaned it,
  compared it with the image and measured nearly every shape again on each
  click, 11 to 15 seconds on a busy drawing. The outcome is now kept with the
  attempt (`attempt-N.json`) and worked out in the background as soon as the
  conversion is done or opened. Looking for shapes that may be letters also
  no longer renders shapes that plainly lie elsewhere, which makes finishing
  a conversion and writing text faster too.

## 2026-12-17

### Added

- **Combine shapes.** Unite, subtract, intersect or exclude two or more
  selected shapes or layers. Subtracting from a layer keeps each shape's
  colour. The assistant and MCP clients get `combine` and `cut_out`. Uses
  `skia-pathops`, now a dependency, which keeps curves as curves; each result
  is checked against a render, because on tangled curves it can be wrong
  without saying so.
- **A pen.** Draw closed shapes and open lines on the canvas: click for
  corners, drag for curves. The result is an ordinary path whose points can
  be edited. MCP clients get `draw_path`, and `add` takes `shape: "path"`
  with path data in `d`.
- **Edit points.** Select a shape and press Edit points, or double-click it,
  to move, add and remove its points and bend its curves on the canvas.
  Corner and Smooth change how the line passes a point. Rectangles, circles
  and the other basic shapes become paths when first changed. Every change is
  one undo step. MCP clients get `get_path` and `set_path`.
  `src/usvg/pathdata.py` reads every path command, arcs included.

- **Export to other formats.** A second row of export controls, the new
  `usvg export` command and the MCP tool `save_as` write PDF and EPS, an SVG
  whose colours follow the viewer's light or dark setting, colour tokens as
  CSS or JSON, a React component (TSX or JSX), and an animated SVG where
  layers fade in or lines draw on. "No background" leaves out the shape
  behind everything; "As an icon" frames the drawing in a 24-unit square in
  `currentColor`. `usvg icons` does that for a whole folder of images or
  SVGs, with React components if asked. PDF and EPS need CairoSVG, now a
  dependency.

- **Draw from a description (text-to-SVG).** With ComfyUI running, a box at
  the top of the list draws a picture from a description with your own
  text-to-image workflow and converts it. Export the workflow with
  `{{prompt}}` in its prompt text (and optionally `{{seed}}`, `{{width}}`,
  `{{height}}`) as `data/comfyui/text-to-image.json`; until then the box is
  hidden. "Flat style" asks for a flat illustration that converts to clean
  shapes. ComfyUI gets the graphics card while it draws and is asked to free
  it afterwards. `USVG_COMFYUI_URL` and `USVG_COMFYUI_WORKFLOW` change where
  usvg looks; MCP clients get `draw_image`. `tests/mock_comfyui.py` stands in
  for ComfyUI.

- **Write as text.** Text the model drew as shapes, such as a large number,
  can be written as real text with the image's words: in the ink's colour,
  bold when the ink is, measured and fitted to the letters' box, in place of
  the shapes of that colour inside it. In the text list, and as
  `write_as_text` for the assistant and MCP clients. Adding text takes a
  `length` and a `weight` too.
- **Use the image's wording everywhere.** With two or more texts that can be
  reworded in one step, one button rewords them all, as one undo step. It
  never deletes text.
- **The text check on the command line.** `convert` and `batch` read the
  image's text and print each difference as a TEXT line, with a warning and
  `text_issues` in JSON and in `usvg-report.json`; `--no-text-check` skips
  it. `usvg check IMAGE SVG` compares any SVG with its image, picture and
  text, without the model, and exits with 1 when something differs.

- **Merge similar colours.** The Colours tab can merge colours that look the
  same, the model's five versions of one yellow for instance, into the most
  used of each group, in one undo step. Three strengths, measured in OKLab;
  colours used in gradients are left alone. On a busy card, 75 colours became
  47 with the similarity to the image unchanged to within 0.001. The
  assistant and MCP clients get `merge_similar_colours`.

- **A text check.** The workspace reads the image's text with RapidOCR and
  compares it with the SVG's text, by position. Text that says something
  else, text that is missing (or drawn as shapes) and text the image does not
  have are listed under the canvas and outlined in amber, with one-click fixes:
  use the image's wording, delete invented text, redraw the area, or show it.
  It runs when a result is chosen and on every check; the image is read once
  and kept with the conversion. `check_against_image` reports it to MCP
  clients. Adds `rapidocr_onnxruntime` (about 175 MB with ONNX Runtime and
  OpenCV); the environment is now about 0.8 GB.

- **Redraw flagged areas**, under the canvas, redraws every area outlined in
  red, one after another, each as its own undo step. MCP clients get
  `redraw_area`, for an area in sheet units or every flagged one.
- **Redraw an area.** Redraw area, above the canvas, lets you drag over a part
  of the result, or click a red outline, and have the model draw that part
  again from a crop of the image, where it sees it much larger. The new
  drawing replaces the area as a group of its own, clipped to it, and the old
  shapes lying entirely inside it are removed. The area is first widened to
  take in shapes it cuts through, and what the model drew outside the area is
  dropped, not hidden. It is kept only if the area then matches the image
  better. One undo step; can be cancelled. The workspace has a matching
  `POST /api/jobs/{id}/redraw`.
- **The red outlines can be hidden.** A "Show differing areas" box in the
  canvas toolbar turns off the outlines the check draws over areas that
  differ from the image, in every view. The choice is kept between visits.

### Fixed

- **The model server no longer runs out of graphics memory** when a browser
  or a video player holds some of the card. It took a fixed 80% of the card,
  which left nothing to spare once about 2 GB was in use elsewhere, and it
  stopped partway through a conversion. It now takes what is free when it
  starts, less 600 MB, up to 80%. `USVG_GPU_SHARE` still fixes the share.
  With less than about 9.3 GB free, `usvg engine` says so plainly instead of
  vLLM's message about its token cache, and the workspace asks for that much,
  not 9 GB, which was too little for a full answer. With 2 GB in use
  elsewhere it took 76% of the card and ran an attempt that looped to the
  full answer length without running out.

### Changed

- **A redraw is judged by its text first.** A redraw that makes the area's
  text disagree with the image in more places is never kept, however much
  closer its pixels are. One that fixes text is kept even if its pixels are
  up to 2 points less alike. The message after a redraw says how many text
  problems the area had before and after.
- **A redraw can keep only its text.** Each redraw is also tried as its text
  alone, put in place of the old text over the old shapes, for when the model
  reads the crop's words right but draws its pictures worse. Whichever of the
  two matches the image better is kept, and the message says which.

## 2026-12-15

If you set usvg up before this, run `./install.sh` to build the new
environment in the folder. Your history is not moved for you: move
`~/.local/share/usvg/history` to `data/history`. Then delete
`~/.local/share/usvg/venv-svg-vllm`, the `.venv-svg-vllm` link to it and
`~/.local/state/usvg`, which are no longer used.

### Added

- **A launch terminal that says what is happening.** `./start.sh` opens with
  the Æmotion Studio mark and the usvg title, then the system, GPU memory, the
  installed models, the settings and any problem that will stop a conversion.
  After that it keeps a coloured, timestamped log of the model server loading
  (step by step), each conversion and attempt, and the assistant's requests and
  tool calls, with a live panel at the bottom for the GPU and the work running
  now. If the model server stops while starting, the lines of its log that say
  why are shown. `--quiet` drops the panel and `--plain` drops colour and art.
  A port that is already taken is reported before the model server is loaded.
  This adds one dependency, `rich`.
- **`install.sh`** sets everything up in one step: it checks the computer
  (Linux, NVIDIA GPU with 12 GB, a driver that supports CUDA 13, free disk),
  says what it will download, asks, then installs uv if needed, usvg, the
  model server and the model's weights. It can be run again safely; finished
  steps are skipped and downloads resume.
- **MIT licence**, with credits for Baidu's model and the bench photos.
- **`scripts/patch_vllm.py`** applies the vLLM image-processor setting from
  Baidu's README, which before had to be copied from there by hand.

### Changed

- **Everything stays in the project folder**, like ComfyUI. The model server's
  environment moved from `~/.local/share/usvg/venv-svg-vllm` to `.venv-vllm`,
  conversion history from `~/.local/share/usvg/history` to `data/history`, the
  log from `~/.local/state/usvg` to `data/logs`, and the model server's caches
  from `~/.cache`, `~/.triton` and `~/.nv` to `data/cache`. uv's Python and
  download cache go in `.uv/`. `USVG_HOME` still moves `data/` elsewhere.
- **Temporary files go in `data/tmp`**, not `/tmp`: the model server's in
  `data/tmp/vllm` and its sockets in `data/tmp`, the workspace's uploads in
  `data/tmp/usvg`. Each is cleared when its program starts, as ComfyUI does.
- The model server turns off vLLM's FlashInfer sampler, whose first-start
  kernel build failed on paths with a space. That was the reason the
  environment had to live outside the project.
- Only the model's weights are downloaded. Baidu's code repository is no longer
  needed to run usvg; `third_party/README.md` says how to fetch it for reading.
- The README's set-up section is `./install.sh`, then `./start.sh`, with what
  each requirement is for, which folders usvg uses, how to update, and how to
  use the model server from another computer through an SSH tunnel.

### Fixed

- The model server starts without systemd. It used to fail outright; now it
  runs without the 12 GB RAM cap and says so.
- The model server uses the GPU named in `CUDA_VISIBLE_DEVICES` instead of
  always GPU 0.
- `usvg serve --manage-engine` no longer fails on Windows for lack of
  `SIGHUP`, and a missing `serve_vllm.sh` is explained.
- The README's example of the GPU hand-over with stand-in models gave the
  engine address without `/v1`, which only worked because the stand-in accepts
  any address.

## 2026-12-14

### Added

- **Assistant.** An Assistant tab in the workspace. Describe a change in plain
  words and a local Ollama model makes it with the editor's own tools. Each
  step shows as it happens, a request can be stopped, and one request is one
  undo step. The conversation is kept with the document.
- **MCP server.** The same 30 tools are served at
  `http://127.0.0.1:8765/mcp` for any MCP client, plus tools to list
  documents, convert an image, render and export. Local only: requests with a
  foreign `Host` or `Origin` are refused.
- **GPU sharing.** `usvg serve --manage-engine` (used by `start.sh`) lets the
  workspace start and stop the conversion model, so it and the assistant's
  model take turns on one card. The top bar shows which is loaded.
- **Adding shapes.** An Add menu for rectangles, ellipses, lines and text.
- **Assistant probe.** `bench/agent_probe.py` runs 18 coded requests against
  each Ollama model. Results, with thinking on and off, are in
  `bench/README.md`.
- `scripts/record_demo.py` can send assistant requests (`--ask`) and shorten
  pauses where nothing moves (`--max-pause`).

### Changed

- The four order buttons in the edit bar are icons, so the bar fits on one row.
- The demo recording now includes the assistant.

### Fixed

- Stopping the workspace left the assistant's model loaded in Ollama for ten
  minutes, so a restarted workspace could not load the conversion model and
  every conversion failed. Stopping now unloads it.
- When the conversion model cannot load because the card is full, the message
  names any model Ollama has loaded and the command that frees it.
- The demo recorder turned small recoloured areas grey. Flat colours now keep
  their own palette entries.

### Checked after the push

- The MCP server with Claude Code: it listed the documents and made two edits
  through the tools.
- A document whose text tries to steer the assistant, in the browser: the
  request was carried out and the text was ignored.
- Space-drag and middle-button panning.
- A picture of the document for the models that can see: measured with
  `bench/agent_probe.py --picture both`. No benefit (qwen 17 of 18 with it,
  18 without; gemma 16 and 18), so the assistant still works from the outline.

### Fixed after the push

- Closing the terminal window ended the workspace without its shutdown and
  left the conversion model holding the GPU. The workspace and `start.sh` now
  treat a closed window as a request to stop.

## 2026-12-13

### Added

- **Editor.** Move, resize and rotate on the canvas; order, group, ungroup,
  duplicate, align, nudge and delete; multiple selection; stroke width and
  opacity. Every edit is an operation on the server with undo and redo.
- **Workspace.** `usvg serve`: a queue, a compare canvas (slider, side by
  side, overlay, differences, SVG only), several attempts per image, editing
  of layers, colours and text, and a history kept on disk.
- **First version.** A command-line tool around Baidu's Unlimited-SVG:
  convert an image, clean the output, and score it against the image.
  `start.sh` starts everything.

### Fixed

- Two status bugs found when running against the real model.
