// The compare canvas: the image and the SVG in one zoomable space, and the place where elements are
// selected and dragged.
//
// Modes: slider (a divider between image and SVG), side (two sheets), overlay (SVG over the image
// at a chosen opacity), diff (differences tinted red) and svg (the SVG alone). The finished SVG is
// placed in the page as real elements, so they can be pointed at and selected; the server has
// already made it safe. While the model is still writing, the preview is shown through <img>,
// which cannot run anything.

import { api } from "./api.js";
import { $, el } from "./util.js";
import { state, on, emit, selectedMeta, isBusy, canEdit } from "./state.js";
import { selectElement, hoverElement, attempt, notice } from "./main.js";
import { drawPoints } from "./points.js";
import { drawPen, stopPen } from "./pen.js";
import { beginMove, beginHandle, dragTransform, endTransform } from "./editor.js";

const SHEET = 800;         // width of a sheet in world units
const GAP = 40;            // space between the two sheets in side mode
const MODES = ["slider", "side", "overlay", "diff", "svg"];
const view = { x: 0, y: 0, k: 1, split: 0.5, fitted: true };
let stage, world, holder, liveImage = null, liveUrl = null, shownJob = null, spaceDown = false;
let picking = false;       // choosing an area to redraw

const sheetHeight = () => { const meta = selectedMeta(); return meta ? SHEET * meta.height / meta.width : SHEET; };
const worldWidth = () => (state.mode === "side" ? SHEET * 2 + GAP : SHEET);

// The live element for a uid, or null.
export const findElement = uid => (uid ? holder.querySelector(`[data-uid="${CSS.escape(uid)}"]`) : null);

// The box around several elements, in viewport coordinates, or null if none of them is drawn.
export function unionRect(uids) {
  const rects = uids.map(findElement).filter(Boolean).map(element => element.getBoundingClientRect())
                    .filter(rect => rect.width || rect.height);
  if (!rects.length) return null;
  const left = Math.min(...rects.map(rect => rect.left)), top = Math.min(...rects.map(rect => rect.top));
  const right = Math.max(...rects.map(rect => rect.right)), bottom = Math.max(...rects.map(rect => rect.bottom));
  return { left, top, right, bottom, width: right - left, height: bottom - top };
}

// Keep the sheet still while editing, even if the panels around it change size.
export const keepView = () => { view.fitted = false; };

function applyView() {
  world.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
  world.style.setProperty("--inv", String(1 / view.k));
  $("zoom-level").textContent = `${Math.round(view.k * 100)}%`;
  placeBoxes();
}

function fit() {
  const pad = 34;
  const width = stage.clientWidth - pad * 2, height = stage.clientHeight - pad * 2;
  if (width <= 0 || height <= 0) return;
  view.k = Math.min(width / worldWidth(), height / sheetHeight(), 4);
  view.x = (stage.clientWidth - worldWidth() * view.k) / 2;
  view.y = (stage.clientHeight - sheetHeight() * view.k) / 2;
  view.fitted = true;
  applyView();
}

function zoomAt(factor, clientX, clientY) {
  const rect = stage.getBoundingClientRect();
  const px = clientX - rect.left, py = clientY - rect.top;
  const k = Math.min(40, Math.max(0.05, view.k * factor));
  view.x = px - (px - view.x) * (k / view.k);
  view.y = py - (py - view.y) * (k / view.k);
  view.k = k;
  view.fitted = false;
  applyView();
}

// Zoom so an area (shares of the sheet) fills about a third of the view.
export function zoomToArea([x, y, width, height]) {
  const across = Math.max(width * SHEET, 40), down = Math.max(height * sheetHeight(), 40);
  const left = (state.mode === "side" ? SHEET + GAP : 0) + x * SHEET;
  view.k = Math.min(40, stage.clientWidth / (across * 3), stage.clientHeight / (down * 3));
  view.x = stage.clientWidth / 2 - (left + width * SHEET / 2) * view.k;
  view.y = stage.clientHeight / 2 - (y + height / 2) * sheetHeight() * view.k;
  view.fitted = false;
  applyView();
}

// A text's box is tight and often thin: give the model some room around it.
export function paddedArea([x, y, width, height]) {
  const across = Math.max(width * 1.5, 0.08), down = Math.max(height * 2, 0.04);
  const left = Math.min(Math.max(0, x + width / 2 - across / 2), 1 - across);
  const top = Math.min(Math.max(0, y + height / 2 - down / 2), 1 - down);
  return { x: Math.max(0, left), y: Math.max(0, top), width: Math.min(1, across), height: Math.min(1, down) };
}

function zoomToCell(column, row) {
  const cell = SHEET / state.grid, cellHeight = sheetHeight() / state.grid;
  const left = (state.mode === "side" ? SHEET + GAP : 0) + column * cell;
  view.k = Math.min(stage.clientWidth / (cell * 3), stage.clientHeight / (cellHeight * 3));
  view.x = stage.clientWidth / 2 - (left + cell / 2) * view.k;
  view.y = stage.clientHeight / 2 - (row * cellHeight + cellHeight / 2) * view.k;
  view.fitted = false;
  applyView();
}

// ---- what is on the sheets ------------------------------------------------

function setMode(mode) {
  state.mode = mode;
  try { localStorage.setItem("usvg-mode", mode); } catch {}
  for (const button of $("modes").children) button.setAttribute("aria-checked", String(button.dataset.mode === mode));
  stage.dataset.mode = mode;
  $("opacity-box").hidden = mode !== "overlay";
  renderLayers();
  fit();
  emit("select");          // what can be edited depends on the mode
}

function renderLayers() {
  const meta = selectedMeta();
  const hasResult = !!meta && meta.chosen !== null && !!state.doc;
  const mode = state.mode === "diff" && !hasResult ? "slider" : state.mode;
  $("sheet-image").hidden = mode !== "side";
  $("image-b").hidden = mode === "side" || mode === "diff" || mode === "svg";
  $("divider").hidden = mode !== "slider";
  $("chip-image").hidden = mode !== "slider";
  $("chip-svg").textContent = mode === "diff" ? "Differences" : "SVG";
  holder.hidden = mode === "diff";
  holder.style.clipPath = mode === "slider" ? `inset(0 0 0 ${view.split * 100}%)` : "";
  holder.style.opacity = mode === "overlay" ? String($("opacity").value / 100) : "";
  $("divider").style.left = `${view.split * 100}%`;
  $("divider").setAttribute("aria-valuenow", String(Math.round(view.split * 100)));
  const diff = $("diff");
  diff.hidden = mode !== "diff";
  if (mode === "diff") {
    const url = api.url.diff(meta.id, state.docVersion);
    if (diff.getAttribute("src") !== url) diff.src = url;
  }
  renderCells();
  renderRedrawing();
  placeBoxes();
}

// ---- redrawing an area --------------------------------------------------------

const place = (box, area) => Object.assign(box.style, {
  left: `${area.x * 100}%`, top: `${area.y * 100}%`, width: `${area.width * 100}%`, height: `${area.height * 100}%` });

// The outline of the area the model is redrawing, while it works.
function renderRedrawing() {
  const meta = selectedMeta(), box = $("redrawing");
  const area = meta && isBusy(meta) && meta.redrawing;
  box.hidden = !area;
  if (area) place(box, { x: area[0], y: area[1], width: area[2], height: area[3] });
}

function renderRedrawButton() {
  $("redraw").disabled = !canEdit();
  if (picking && !canEdit()) setPicking(false);
}

export function setPicking(on) {
  picking = on && canEdit();
  stage.classList.toggle("picking", picking);
  $("redraw").setAttribute("aria-pressed", String(picking));
  $("pick").hidden = true;
  if (picking) { stopPen(); selectElement(null); notice("Drag over the area to redraw, or click a red outline. Esc stops."); }
}

async function redrawArea(area) {
  const meta = selectedMeta();
  setPicking(false);
  if (!meta) return;
  if (area.width < 0.02 || area.height < 0.02) { notice("That area is too small to redraw. Drag over a larger one.", true); return; }
  if (await attempt(() => api.redraw(meta.id, area))) notice("Redrawing the area. This takes as long as a short conversion.");
}

// Where a pointer is on the SVG sheet, as shares of it, kept inside it.
function onSheet(event) {
  const rect = $("sheet-svg").getBoundingClientRect();
  const clamp = value => Math.min(1, Math.max(0, value));
  return { x: clamp((event.clientX - rect.left) / rect.width), y: clamp((event.clientY - rect.top) / rect.height) };
}

function renderJob() {
  const meta = selectedMeta();
  $("empty").hidden = !!meta;
  world.hidden = !meta;
  if (!meta) { shownJob = null; holder.replaceChildren(); placeBoxes(); return; }
  for (const sheet of [$("sheet-image"), $("sheet-svg")]) sheet.style.height = `${sheetHeight()}px`;
  if (shownJob !== meta.id) {
    shownJob = meta.id;
    holder.replaceChildren();
    liveImage = null;
    view.fitted = true;
  }
  const source = api.url.input(meta);
  if (!$("image-a").src.endsWith(source)) $("image-a").src = $("image-b").src = source;
  stage.classList.toggle("drawing", isBusy(meta));
  renderRedrawButton();
  renderLayers();
  if (view.fitted) fit();
}

// The finished document, as live elements.
function renderDocument() {
  const meta = selectedMeta();
  if (!meta) return;
  if (!state.doc) { if (!isBusy(meta) && !liveImage) holder.replaceChildren(); renderLayers(); return; }
  const parsed = new DOMParser().parseFromString(state.doc.svg, "image/svg+xml");
  const root = parsed.documentElement;
  if (root.nodeName !== "svg" || parsed.querySelector("parsererror")) { holder.replaceChildren(); return; }
  const svg = document.importNode(root, true);
  svg.removeAttribute("width");
  svg.removeAttribute("height");
  holder.replaceChildren(svg);
  liveImage = null;
  renderLayers();
}

// A preview while the model writes.
function renderLive() {
  const meta = selectedMeta();
  const live = meta && state.live.get(meta.id);
  if (!meta || !isBusy(meta)) return;
  if (!live || !live.svg) {
    if (meta.state === "running" && liveImage) { holder.replaceChildren(); liveImage = null; }
    return;
  }
  if (!liveImage) {
    liveImage = el("img", { alt: "The SVG so far", draggable: false });
    holder.replaceChildren(liveImage);
  }
  const url = URL.createObjectURL(new Blob([live.svg], { type: "image/svg+xml" }));
  const image = liveImage;
  image.onload = () => { if (liveUrl && liveUrl !== url) URL.revokeObjectURL(liveUrl); liveUrl = url; };
  image.src = url;
}

// Outlines over the areas the check found different from the image.
function renderCells() {
  const meta = selectedMeta(), cells = $("cells");
  const show = state.showCells && !!meta && !isBusy(meta) && meta.chosen !== null && state.mode !== "svg";
  cells.replaceChildren();
  if (!show) return;
  for (const issue of meta.text_issues || []) {
    const box = el("button", {
      type: "button", class: "cell text", title: `${issue.sentence} Click to zoom in.`, "aria-label": issue.sentence,
      onclick: event => {
        event.stopPropagation();
        if (picking) redrawArea(paddedArea(issue.area));
        else zoomToArea(issue.area);
      },
    });
    place(box, { x: issue.area[0], y: issue.area[1], width: issue.area[2], height: issue.area[3] });
    cells.append(box);
  }
  for (const [column, row] of meta.flagged_cells) {
    cells.append(el("button", {
      type: "button", class: "cell", title: "This area differs from the image. Click to zoom in.",
      "aria-label": `Differing area, column ${column + 1}, row ${row + 1}`,
      style: `left:${column / state.grid * 100}%;top:${row / state.grid * 100}%;width:${100 / state.grid}%;height:${100 / state.grid}%`,
      onclick: event => {
        event.stopPropagation();
        if (picking) redrawArea({ x: column / state.grid, y: row / state.grid, width: 1 / state.grid, height: 1 / state.grid });
        else zoomToCell(column, row);
      },
    }));
  }
}

// ---- selection outlines -----------------------------------------------------

function placeBox(box, uids) {
  const rect = !holder.hidden && uids.length ? unionRect(uids) : null;
  if (!rect) { box.hidden = true; return; }
  const origin = stage.getBoundingClientRect();
  box.hidden = false;
  box.style.left = `${rect.left - origin.left}px`;
  box.style.top = `${rect.top - origin.top}px`;
  box.style.width = `${rect.width}px`;
  box.style.height = `${rect.height}px`;
  box.classList.toggle("small", rect.width < 36 || rect.height < 36);
}

export function placeBoxes() {
  if (!stage) return;
  const rootUid = state.doc && state.doc.outline.uid;
  const chosen = state.uids.filter(uid => uid !== rootUid);
  $("select-box").classList.toggle("editable", canEdit());
  $("overlay").replaceChildren();
  if (!holder.hidden) { drawPoints(); drawPen(); }
  placeBox($("select-box"), state.points ? [] : chosen);       // points take the place of the box
  placeBox($("hover-box"), state.hoverUid && state.hoverUid !== rootUid && !chosen.includes(state.hoverUid) ? [state.hoverUid] : []);
}

// ---- pointer ----------------------------------------------------------------

// A layer that covers nearly the whole sheet is a backdrop: dragging on it pans instead of moving it.
function isBackdrop(node) {
  const rect = node.getBoundingClientRect(), sheet = $("sheet-svg").getBoundingClientRect();
  return rect.width * rect.height >= 0.9 * sheet.width * sheet.height;
}

// Which element a click on `target` means. A plain click picks the whole layer (or the selected
// element it lands in); `deep` picks the exact shape under the pointer.
function resolveHit(target, deep) {
  const leaf = target.closest ? target.closest("#holder svg [data-uid]") : null;
  const svg = holder.querySelector("svg");
  if (!leaf || !svg || !state.doc || leaf === svg) return null;
  if (deep) return leaf.dataset.uid;
  let layer = leaf;
  for (let node = leaf; node !== svg; node = node.parentNode) {
    if (state.uids.includes(node.dataset.uid)) return node.dataset.uid;
    layer = node;
  }
  return isBackdrop(layer) ? null : layer.dataset.uid;
}

function initPointer() {
  let drag = null;
  stage.addEventListener("pointerdown", event => {
    if (event.button !== 0 && event.button !== 1) return;
    if (event.target.closest(".cell, .empty")) return;
    if (picking && event.button === 0 && !spaceDown) {
      drag = { kind: "pick", from: onSheet(event), moved: false, x: event.clientX, y: event.clientY };
      stage.setPointerCapture(event.pointerId);
      event.preventDefault();
      return;
    }
    const handle = event.target.closest("[data-handle]");
    const start = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y, moved: false };
    if (handle && canEdit() && event.button === 0) {
      drag = { ...start, kind: "handle" };
      beginHandle(handle.dataset.handle, event);
      event.preventDefault();
    } else if (event.target.closest("#divider")) {
      drag = { ...start, kind: "divider" };
      event.preventDefault();
    } else {
      const deep = event.ctrlKey || event.metaKey;
      const hit = event.button === 0 && !spaceDown && canEdit() ? resolveHit(event.target, deep) : null;
      drag = { ...start, kind: hit ? "element" : "pan", hit, shift: event.shiftKey, wasSelected: !!hit && state.uids.includes(hit) };
      if (hit) view.fitted = false;          // keep the sheet still while editing, even if the panels around it change size
      if (hit && !drag.wasSelected) selectElement(hit, { add: event.shiftKey });
    }
    stage.setPointerCapture(event.pointerId);
  });

  stage.addEventListener("pointermove", event => {
    if (!drag) {
      hoverElement(canEdit() && !picking ? resolveHit(event.target, event.ctrlKey || event.metaKey) : null);
      return;
    }
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    if (drag.kind === "pick") {
      drag.moved = true;
      const to = onSheet(event);
      drag.area = { x: Math.min(drag.from.x, to.x), y: Math.min(drag.from.y, to.y),
                    width: Math.abs(to.x - drag.from.x), height: Math.abs(to.y - drag.from.y) };
      $("pick").hidden = false;
      place($("pick"), drag.area);
      return;
    }
    if (!drag.moved && drag.kind === "element") { beginMove(drag.x, drag.y); stage.classList.add("moving"); }
    drag.moved = true;
    if (drag.kind === "divider") {
      const rect = $("sheet-svg").getBoundingClientRect();
      view.split = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
      renderLayers();
    } else if (drag.kind === "pan") {
      view.x = drag.vx + dx; view.y = drag.vy + dy; view.fitted = false;
      stage.classList.add("panning");
      applyView();
    } else {
      dragTransform(event);
      placeBoxes();
    }
  });

  const end = event => {
    if (!drag) return;
    const finished = drag;
    drag = null;
    stage.classList.remove("panning", "moving");
    const cancelled = event.type === "pointercancel";
    if (finished.kind === "pick") {
      $("pick").hidden = true;
      if (cancelled) return;
      if (finished.moved) redrawArea(finished.area);
      else notice("Drag over the area to redraw, or click a red outline.");
      return;
    }
    if (finished.kind === "handle" || (finished.kind === "element" && finished.moved)) { endTransform(cancelled); return; }
    if (finished.moved || finished.kind === "divider" || cancelled) return;
    if (finished.kind === "pan") selectElement(null);
    else if (finished.shift && finished.wasSelected) selectElement(finished.hit, { add: true });     // take it out
    else if (!finished.shift) selectElement(finished.hit);                                           // just this one
  };
  stage.addEventListener("pointerup", end);
  stage.addEventListener("pointercancel", end);
  stage.addEventListener("pointerleave", () => { if (!drag) hoverElement(null); });
  stage.addEventListener("dblclick", event => {
    // The pointer is captured by the stage, so the event's own target is not the shape.
    const under = document.elementFromPoint(event.clientX, event.clientY);
    const leaf = canEdit() && under ? resolveHit(under, true) : null;
    if (leaf) selectElement(leaf);
  });
  stage.addEventListener("wheel", event => {
    if (!selectedMeta()) return;
    event.preventDefault();
    zoomAt(Math.exp(-event.deltaY * 0.0015), event.clientX, event.clientY);
  }, { passive: false });

  // Hold Space to pan even when the pointer is over an element.
  window.addEventListener("keydown", event => {
    if (event.key !== " " || event.target.matches("input, textarea, select, button, [contenteditable]")) return;
    spaceDown = true; stage.classList.add("panning"); event.preventDefault();
  });
  window.addEventListener("keyup", event => { if (event.key === " ") { spaceDown = false; if (!drag) stage.classList.remove("panning"); } });

  $("divider").addEventListener("keydown", event => {
    const step = { ArrowLeft: -0.02, ArrowRight: 0.02, Home: -1, End: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    view.split = Math.min(1, Math.max(0, view.split + step));
    renderLayers();
  });
}

export function initCanvas() {
  stage = $("stage"); world = $("world"); holder = $("holder");
  let saved = null;
  try { saved = localStorage.getItem("usvg-mode"); } catch {}
  state.mode = MODES.includes(saved) ? saved : "slider";
  for (const button of $("modes").children) button.onclick = () => setMode(button.dataset.mode);
  $("opacity").oninput = renderLayers;
  try { state.showCells = localStorage.getItem("usvg-cells") !== "hide"; } catch { state.showCells = true; }
  $("show-cells").checked = state.showCells;
  $("show-cells").onchange = event => {
    state.showCells = event.target.checked;
    try { localStorage.setItem("usvg-cells", state.showCells ? "show" : "hide"); } catch {}
    renderCells();
  };
  $("fit").onclick = fit;
  $("redraw").onclick = () => setPicking(!picking);
  window.addEventListener("keydown", event => { if (event.key === "Escape" && picking) setPicking(false); });
  const centre = () => { const rect = stage.getBoundingClientRect(); return [rect.left + rect.width / 2, rect.top + rect.height / 2]; };
  $("zoom-in").onclick = () => zoomAt(1.25, ...centre());
  $("zoom-out").onclick = () => zoomAt(0.8, ...centre());
  initPointer();
  new ResizeObserver(() => { if (view.fitted) fit(); else placeBoxes(); }).observe(stage);

  on("job", renderJob);
  on("doc", renderDocument);
  on("live", renderLive);
  on("select", () => { placeBoxes(); renderRedrawButton(); });
  on("hover", placeBoxes);
  setMode(state.mode);
  renderJob();
}
