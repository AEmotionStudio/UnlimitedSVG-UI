// The pen: draws a new path on the canvas, a point at a time. Click for a corner, drag for a smooth
// point. Nothing reaches the document until the line is finished; then it is added as one operation.

import { $ } from "./util.js";
import { state, on, canEdit } from "./state.js";
import { edit, notice, selectElement } from "./main.js";
import { placeBoxes, keepView, setPicking } from "./canvas.js";
import { stopPoints } from "./points.js";
import { shape, pathData, toStage, apply, pointer, steady, marks } from "./overlay.js";

const NEAR = 8;              // pixels from a point that count as clicking on it
let pen = null;              // { job, points, hover, press } while the pen is out
let finishedAt = 0;

const sheet = () => toStage(document.querySelector("#holder svg"));

export function startPen() {
  if (!canEdit() || pen) return;
  setPicking(false);
  stopPoints();
  selectElement(null);
  keepView();
  pen = { job: state.selected, points: [], hover: null, press: null };
  render();
  if (document.activeElement) document.activeElement.blur();      // so that Enter reaches the pen, not the button
  notice("Click to place corners, drag for curves. Click the first point to close, Enter to finish, Esc to stop.");
}

export function stopPen() {
  if (!pen) return;
  pen = null;
  render();
}

function render() {
  $("pen").disabled = !canEdit();
  $("pen").setAttribute("aria-pressed", String(!!pen));
  $("stage").classList.toggle("penning", !!pen);
  placeBoxes();
}

async function finish(closed) {
  const points = pen.points.map(point => ({ ...point }));
  if (points.length < 2) { stopPen(); return; }
  if (!closed) points[0].in = points[points.length - 1].out = null;
  const width = document.querySelector("#holder svg").viewBox.baseVal.width || 1000;
  const paint = closed ? { fill: "#8a94a6" } : { fill: "none", stroke: "#1b2a4a", stroke_width: Math.max(1, Math.round(width / 250)) };
  finishedAt = performance.now();
  stopPen();
  await edit([{ op: "add", shape: "path", d: pathData([{ closed, points }]), ...paint }], closed ? "Draw shape" : "Draw line");
}

// ---- showing -----------------------------------------------------------------------

const canClose = () => pen.points.length > 2 || (pen.points.length === 2 && pen.points.some(point => point.out));
const near = (matrix, point, [x, y]) => { const [px, py] = apply(matrix, point.x, point.y); return Math.hypot(px - x, py - y) <= NEAR; };

export function drawPen() {
  if (!pen) return;
  const matrix = sheet();
  if (!matrix || !pen.points.length) return;
  const nodes = [], onScreen = (x, y) => apply(matrix, x, y), last = pen.points.length - 1;
  nodes.push(shape("path", { class: "outline", d: pathData([{ closed: !!(pen.press && pen.press.closing), points: pen.points }], onScreen) }));
  const closing = pen.hover && canClose() && near(matrix, pen.points[0], pen.hover);
  if (pen.hover && !pen.press) {                         // where the next piece would go
    const [x, y] = closing ? [pen.points[0].x, pen.points[0].y] : apply(matrix.inverse(), ...pen.hover);
    const next = { x, y, in: closing ? pen.points[0].in : null, out: null };
    nodes.push(shape("path", { class: "outline next", d: pathData([{ closed: false, points: [pen.points[last], next] }], onScreen) }));
  }
  pen.points.forEach((point, index) => nodes.push(...marks(point, matrix, {
    selected: index === last || (index === 0 && closing), handles: index === last, smooth: !!point.out })));
  $("overlay").append(...nodes);
}

// ---- pointer and keys -----------------------------------------------------------------

function press(event) {
  if (!pen || event.button !== 0 || $("stage").classList.contains("panning")) return;
  event.stopImmediatePropagation();
  event.preventDefault();
  const matrix = sheet();
  if (!matrix) return;
  let place = pointer(event);
  const { points } = pen, last = points[points.length - 1];
  $("stage").setPointerCapture(event.pointerId);
  if (points.length && canClose() && near(matrix, points[0], place)) {
    pen.press = { closing: true, point: points[0], from: place };
  } else if (last && near(matrix, last, place)) {        // a double-click ends the line where it is
    if (points.length > 1) finish(false);
    return;
  } else {
    if (last && event.shiftKey) place = steady(apply(matrix, last.x, last.y), place);
    const [x, y] = apply(matrix.inverse(), ...place);
    const point = { x, y, in: null, out: null };
    points.push(point);
    pen.press = { closing: false, point, from: place };
  }
  pen.hover = place;
  placeBoxes();
}

function move(event) {
  if (!pen || $("stage").classList.contains("panning")) return;
  event.stopImmediatePropagation();
  const matrix = sheet();
  if (!matrix) return;
  let place = pointer(event);
  const { points, press } = pen, last = points[points.length - 1];
  if (press) {
    const { point, from, closing } = press, centre = apply(matrix, point.x, point.y);
    if (press.pulled || Math.hypot(place[0] - from[0], place[1] - from[1]) > 3) {
      press.pulled = true;
      if (event.shiftKey) place = steady(centre, place);
      const [x, y] = apply(matrix.inverse(), ...place);
      point.in = [2 * point.x - x, 2 * point.y - y];
      if (!closing) point.out = [x, y];                  // when closing, the way the line set off is kept
    }
  } else if (last && event.shiftKey) place = steady(apply(matrix, last.x, last.y), place);
  pen.hover = place;
  placeBoxes();
}

function release(event) {
  if (!pen || !pen.press) return;
  event.stopImmediatePropagation();
  const { closing } = pen.press;
  pen.press = null;
  if (closing && event.type === "pointerup") finish(true);
  else placeBoxes();
}

function onKey(event) {
  if (event.target.matches("input, textarea, select, [contenteditable]")) return;
  const command = event.ctrlKey || event.metaKey, key = event.key.toLowerCase();
  const take = () => { event.preventDefault(); event.stopImmediatePropagation(); };
  if (!pen) {
    if (key === "p" && !command && !event.altKey && canEdit()) { take(); startPen(); }
    return;
  }
  const drawing = pen.points.length > 0;
  if (key === "escape" || (key === "p" && !command && !drawing)) { take(); stopPen(); }
  else if (key === "enter" && drawing) { take(); finish(false); }
  else if (key === "backspace" || key === "delete" || (command && key === "z" && drawing)) {
    take();
    pen.press = null;
    pen.points.pop();
    placeBoxes();
  }
}

export function initPen() {
  const stage = $("stage");
  $("pen").onclick = () => (pen ? stopPen() : startPen());
  stage.addEventListener("pointerdown", press, true);
  stage.addEventListener("pointermove", move, true);
  stage.addEventListener("pointerup", release, true);
  stage.addEventListener("pointercancel", release, true);
  stage.addEventListener("dblclick", event => {          // not a double-click on whatever lies beneath
    if (pen || performance.now() - finishedAt < 600) event.stopImmediatePropagation();
  }, true);
  window.addEventListener("keydown", onKey, true);
  for (const name of ["select", "doc", "job", "assistant"]) {
    on(name, () => { if (pen && (pen.job !== state.selected || !canEdit())) stopPen(); else render(); });
  }
}
