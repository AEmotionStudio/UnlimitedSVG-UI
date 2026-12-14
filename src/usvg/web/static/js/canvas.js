// The compare canvas: the image and the SVG in one zoomable space.
//
// Modes: slider (a divider between image and SVG), side (two sheets), overlay (SVG over the image
// at a chosen opacity) and diff (differences tinted red). The finished SVG is placed in the page as
// real elements, so they can be pointed at and selected; the server has already made it safe. While
// the model is still writing, the preview is shown through <img>, which cannot run anything.

import { api } from "./api.js";
import { $, el } from "./util.js";
import { state, on, selectedMeta, isBusy } from "./state.js";
import { selectElement, hoverElement } from "./main.js";

const SHEET = 800;         // width of a sheet in world units
const GAP = 40;            // space between the two sheets in side mode
const view = { x: 0, y: 0, k: 1, mode: "slider", split: 0.5, fitted: true };
let stage, world, holder, liveImage = null, liveUrl = null, shownJob = null;

const sheetHeight = () => { const meta = selectedMeta(); return meta ? SHEET * meta.height / meta.width : SHEET; };
const worldWidth = () => (view.mode === "side" ? SHEET * 2 + GAP : SHEET);

function applyView() {
  world.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
  world.style.setProperty("--inv", String(1 / view.k));
  $("zoom-level").textContent = `${Math.round(view.k * 100)}%`;
  placeBoxes();
}

function fit() {
  const pad = 28;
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

function zoomToCell(column, row) {
  const cell = SHEET / state.grid, cellHeight = sheetHeight() / state.grid;
  const left = (view.mode === "side" ? SHEET + GAP : 0) + column * cell;
  view.k = Math.min(stage.clientWidth / (cell * 3), stage.clientHeight / (cellHeight * 3));
  view.x = stage.clientWidth / 2 - (left + cell / 2) * view.k;
  view.y = stage.clientHeight / 2 - (row * cellHeight + cellHeight / 2) * view.k;
  view.fitted = false;
  applyView();
}

// ---- what is on the sheets ------------------------------------------------

function setMode(mode) {
  view.mode = mode;
  try { localStorage.setItem("usvg-mode", mode); } catch {}
  for (const button of $("modes").children) button.setAttribute("aria-checked", String(button.dataset.mode === mode));
  stage.dataset.mode = mode;
  $("opacity-box").hidden = mode !== "overlay";
  renderLayers();
  fit();
}

function renderLayers() {
  const meta = selectedMeta();
  const hasResult = !!meta && meta.chosen !== null && !!state.doc;
  const mode = view.mode === "diff" && !hasResult ? "slider" : view.mode;
  $("sheet-image").hidden = mode !== "side";
  $("image-b").hidden = mode === "side" || mode === "diff";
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
  placeBoxes();
}

function renderJob() {
  const meta = selectedMeta();
  $("empty").hidden = !!meta;
  world.hidden = !meta;
  if (!meta) { shownJob = null; holder.replaceChildren(); return; }
  for (const sheet of [$("sheet-image"), $("sheet-svg")]) sheet.style.height = `${sheetHeight()}px`;
  if (shownJob !== meta.id) {
    shownJob = meta.id;
    $("image-a").src = $("image-b").src = api.url.input(meta.id);
    holder.replaceChildren();
    liveImage = null;
    view.fitted = true;
  }
  stage.classList.toggle("drawing", isBusy(meta));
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
  const show = !!meta && !isBusy(meta) && meta.chosen !== null && view.mode !== "side";
  cells.replaceChildren();
  if (!show) return;
  for (const [column, row] of meta.flagged_cells) {
    cells.append(el("button", {
      type: "button", class: "cell", title: "This area differs from the image. Click to zoom in.",
      "aria-label": `Differing area, column ${column + 1}, row ${row + 1}`,
      style: `left:${column / state.grid * 100}%;top:${row / state.grid * 100}%;width:${100 / state.grid}%;height:${100 / state.grid}%`,
      onclick: event => { event.stopPropagation(); zoomToCell(column, row); },
    }));
  }
}

// ---- selection outlines -----------------------------------------------------

function placeBox(box, uid) {
  const target = uid && !holder.hidden ? holder.querySelector(`[data-uid="${CSS.escape(uid)}"]`) : null;
  const rect = target && target.getBoundingClientRect();
  if (!rect || (!rect.width && !rect.height)) { box.hidden = true; return; }
  const origin = stage.getBoundingClientRect();
  box.hidden = false;
  box.style.left = `${rect.left - origin.left}px`;
  box.style.top = `${rect.top - origin.top}px`;
  box.style.width = `${rect.width}px`;
  box.style.height = `${rect.height}px`;
}

function placeBoxes() {
  if (!stage) return;
  const rootUid = state.doc && state.doc.outline.uid;
  placeBox($("select-box"), state.uid !== rootUid ? state.uid : null);
  placeBox($("hover-box"), state.hoverUid !== state.uid && state.hoverUid !== rootUid ? state.hoverUid : null);
}

// ---- pointer ----------------------------------------------------------------

function initPointer() {
  let drag = null;
  stage.addEventListener("pointerdown", event => {
    if (event.button !== 0 && event.button !== 1) return;
    if (event.target.closest(".cell, .empty")) return;
    const onDivider = !!event.target.closest("#divider");
    drag = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y, moved: false, onDivider, target: event.target };
    stage.setPointerCapture(event.pointerId);
    if (onDivider) event.preventDefault();
  });
  stage.addEventListener("pointermove", event => {
    if (!drag) {
      const hit = event.target.closest && event.target.closest("#holder [data-uid]");
      hoverElement(hit ? hit.dataset.uid : null);
      return;
    }
    const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    if (drag.onDivider) {
      const rect = $("sheet-svg").getBoundingClientRect();
      view.split = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
      renderLayers();
    } else {
      view.x = drag.vx + dx; view.y = drag.vy + dy; view.fitted = false;
      stage.classList.add("panning");
      applyView();
    }
  });
  const end = event => {
    if (!drag) return;
    const finished = drag;
    drag = null;
    stage.classList.remove("panning");
    if (finished.moved || finished.onDivider || event.type === "pointercancel") return;
    const hit = finished.target.closest && finished.target.closest("#holder [data-uid]");
    selectElement(hit && state.doc && hit.dataset.uid !== state.doc.outline.uid ? hit.dataset.uid : null);
  };
  stage.addEventListener("pointerup", end);
  stage.addEventListener("pointercancel", end);
  stage.addEventListener("pointerleave", () => { if (!drag) hoverElement(null); });
  stage.addEventListener("wheel", event => {
    if (!selectedMeta()) return;
    event.preventDefault();
    zoomAt(Math.exp(-event.deltaY * 0.0015), event.clientX, event.clientY);
  }, { passive: false });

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
  view.mode = ["slider", "side", "overlay", "diff"].includes(saved) ? saved : "slider";
  for (const button of $("modes").children) button.onclick = () => setMode(button.dataset.mode);
  $("opacity").oninput = renderLayers;
  $("fit").onclick = fit;
  const centre = () => { const rect = stage.getBoundingClientRect(); return [rect.left + rect.width / 2, rect.top + rect.height / 2]; };
  $("zoom-in").onclick = () => zoomAt(1.25, ...centre());
  $("zoom-out").onclick = () => zoomAt(0.8, ...centre());
  initPointer();
  new ResizeObserver(() => { if (view.fitted) fit(); else placeBoxes(); }).observe(stage);

  on("job", renderJob);
  on("doc", renderDocument);
  on("live", renderLive);
  on("select", placeBoxes);
  on("hover", placeBoxes);
  setMode(view.mode);
  renderJob();
}
