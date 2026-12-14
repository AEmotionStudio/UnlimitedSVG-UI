# Changelog

What changed in usvg, newest first. The version is still 0.1.0; nothing has
been released, so entries are grouped by the day the work was pushed.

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
