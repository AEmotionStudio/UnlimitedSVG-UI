// Editing a shape's points on the canvas. The points are fetched from the server, moved here as a
// preview, and sent back as one set_path operation when a drag or command ends.

import { api } from "./api.js";
import { $ } from "./util.js";
import { state, on, emit, canEdit, findNode } from "./state.js";
import { edit, attempt, notice, selectMany } from "./main.js";
import { findElement, placeBoxes, keepView, setPicking } from "./canvas.js";
import { shape, pathData, toStage, apply, pointer, steady, marks } from "./overlay.js";

const DRAWN = ["path", "rect", "circle", "ellipse", "line", "polyline", "polygon"];
const GEOMETRY = ["d", "x", "y", "width", "height", "rx", "ry", "cx", "cy", "r", "x1", "y1", "x2", "y2", "points"];

let active = null;       // { uid, job, subpaths, selected: Set of "subpath:point" }
let drag = null;
let asked = 0;           // which fetch of points is the latest
let sending = false, waiting = null;

const clone = subpaths => structuredClone(subpaths);
const keyOf = (s, p) => `${s}:${p}`;
const at = key => { const [s, p] = key.split(":").map(Number); return active.subpaths[s].points[p]; };
const total = subpaths => subpaths.reduce((sum, { points }) => sum + points.length, 0);

// The shape whose points the selection means: itself, or the only shape inside a layer.
export function pointTarget() {
  if (!canEdit() || state.uids.length !== 1) return null;
  const found = findNode(state.uids[0]);
  if (!found) return null;
  const shapes = [];
  const walk = node => {
    if (DRAWN.includes(node.tag)) shapes.push(node.uid);
    else if (["g", "text"].includes(node.tag)) { if (node.tag === "text") shapes.push(null); (node.children || []).forEach(walk); }
  };
  walk(found.node);
  return shapes.length === 1 ? shapes[0] : null;
}

// ---- starting and stopping -----------------------------------------------------

async function load(uid) {
  const request = ++asked, job = state.selected;
  const found = await attempt(() => api.points(job, uid));
  return request === asked && job === state.selected && !drag && !sending ? found : null;
}

export async function startPoints(uid = pointTarget()) {
  if (!uid || !canEdit()) return;
  setPicking(false);
  keepView();
  const found = await load(uid);
  if (!found || !canEdit()) return;
  active = { uid, job: state.selected, subpaths: found.subpaths, selected: new Set() };
  state.points = uid;
  selectMany([uid]);
  changed();
}

export function stopPoints() {
  if (!active) return;
  active = drag = null;
  asked += 1;
  state.points = null;
  $("stage").classList.remove("moving");
  changed();
}

function changed() { emit("points"); placeBoxes(); }

// After any change to the document, by this module, undo or anyone else: fetch the points again.
async function refresh() {
  if (!active || drag || sending) return;
  const found = findNode(active.uid);
  if (active.job !== state.selected || !canEdit() || !found || !DRAWN.includes(found.node.tag)) { stopPoints(); return; }
  const fresh = await load(active.uid);
  if (!active) return;
  if (!fresh) return;
  const same = fresh.subpaths.length === active.subpaths.length
    && fresh.subpaths.every((subpath, index) => subpath.points.length === active.subpaths[index].points.length);
  active.subpaths = fresh.subpaths;
  if (!same) active.selected.clear();
  changed();
}

// ---- showing ---------------------------------------------------------------------

function smooth(point) {
  if (!point.in || !point.out) return false;
  const ax = point.in[0] - point.x, ay = point.in[1] - point.y, bx = point.out[0] - point.x, by = point.out[1] - point.y;
  const size = Math.hypot(ax, ay) * Math.hypot(bx, by);
  return size > 0 && ax * bx + ay * by < 0 && Math.abs(ax * by - ay * bx) / size < 0.05;
}

export function drawPoints() {
  if (!active) return;
  const overlay = $("overlay"), matrix = toStage(findElement(active.uid));
  if (!matrix) { overlay.replaceChildren(); return; }
  const d = pathData(active.subpaths, (x, y) => apply(matrix, x, y));
  const nodes = [shape("path", { class: "reach", d }), shape("path", { class: "outline", d })], chosen = [];
  active.subpaths.forEach(({ points }, s) => points.forEach((point, p) => {
    const key = keyOf(s, p), selected = active.selected.has(key);
    (selected ? chosen : nodes).push(...marks(point, matrix, { key, selected, handles: selected, smooth: smooth(point) }));
  }));
  overlay.replaceChildren(...nodes, ...chosen);          // selected points and handles go on top
}

// Show the points' form in the document itself, before the server has it.
function preview() {
  let element = findElement(active.uid);
  if (element && element.localName !== "path") {
    const path = shape("path", {});
    for (const { name, value } of element.attributes) if (!GEOMETRY.includes(name)) path.setAttribute(name, value);
    element.replaceWith(path);
    element = path;
  }
  if (element) element.setAttribute("d", pathData(active.subpaths));
  placeBoxes();
}

// Send the points as they are now. While one change is on its way the next waits, and only the
// latest is sent after it, so changes cannot arrive in the wrong order.
async function commit(label) {
  const change = { uid: active.uid, job: active.job, d: pathData(active.subpaths), label };
  preview();
  emit("points");
  if (sending) { waiting = change; return; }
  sending = true;
  let ok = true;
  for (let next = change; next && ok; ) {
    waiting = null;
    ok = next.job === state.selected && await edit([{ op: "set_path", uid: next.uid, d: next.d }], next.label);
    next = waiting;
  }
  sending = false;
  waiting = null;
  if (!ok) emit("doc");                                  // put back what the server has
  else if (active) refresh();
}

// ---- commands ----------------------------------------------------------------------

const chosenPoints = () => [...active.selected].map(at);
const needPoint = () => { if (active.selected.size) return false; notice("Click a point first."); return true; };

function shift(points, dx, dy) {
  for (const point of points) {
    point.x += dx; point.y += dy;
    for (const side of ["in", "out"]) if (point[side]) point[side] = [point[side][0] + dx, point[side][1] + dy];
  }
}

function removePoints() {
  if (needPoint()) return;
  const left = active.subpaths
    .map((subpath, s) => ({ ...subpath, points: subpath.points.filter((_, p) => !active.selected.has(keyOf(s, p))) }))
    .filter(subpath => subpath.points.length > 1);
  if (!left.length) { notice("A shape needs at least two points. To remove it, press Done, then Delete.", true); return; }
  const count = active.selected.size;
  active.subpaths = left;
  active.selected.clear();
  commit(count === 1 ? "Delete point" : `Delete ${count} points`);
}

function makeCorner() {
  if (needPoint()) return;
  for (const point of chosenPoints()) point.in = point.out = null;
  commit("Corner");
}

// A smooth point's handles lie along the line between its neighbours, each a third of the way to its side.
function makeSmooth() {
  if (needPoint()) return;
  let made = 0;
  for (const key of active.selected) {
    const [s, p] = key.split(":").map(Number), { closed, points } = active.subpaths[s], point = points[p];
    const before = points[p - 1] || (closed && points[points.length - 1]), after = points[p + 1] || (closed && points[0]);
    if (!before || !after || before === point) continue;       // the end of an open line has nothing to run between
    let dx = after.x - before.x, dy = after.y - before.y;
    if (Math.hypot(dx, dy) < 1e-6) { dx = point.y - before.y; dy = before.x - point.x; }
    const length = Math.hypot(dx, dy);
    if (length < 1e-6) continue;
    const back = Math.hypot(point.x - before.x, point.y - before.y) / 3, on = Math.hypot(after.x - point.x, after.y - point.y) / 3;
    point.in = [point.x - dx / length * back, point.y - dy / length * back];
    point.out = [point.x + dx / length * on, point.y + dy / length * on];
    made += 1;
  }
  if (made) commit("Smooth");
  else notice("The end of an open line cannot be smooth: it has a point on one side only.");
}

const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];

// Add a point where the outline passes closest to the pointer, without changing its form.
function addPoint(event) {
  const matrix = toStage(findElement(active.uid));
  if (!matrix) return;
  const [px, py] = pointer(event);
  let best = null;
  active.subpaths.forEach(({ closed, points }, s) => {
    for (let p = 0; p < points.length - (closed ? 0 : 1); p += 1) {
      const a = points[p], b = points[(p + 1) % points.length];
      const ends = [[a.x, a.y], a.out || [a.x, a.y], b.in || [b.x, b.y], [b.x, b.y]], straight = !a.out && !b.in;
      const place = t => {
        if (straight) return mix(ends[0], ends[3], t);
        const u = 1 - t, w = [u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t];
        return [0, 1].map(axis => ends.reduce((sum, end, index) => sum + end[axis] * w[index], 0));
      };
      const away = t => { const [x, y] = apply(matrix, ...place(t)); return Math.hypot(x - px, y - py); };
      let t = 0;
      for (let step = 1; step <= 32; step += 1) if (away(step / 32) < away(t)) t = step / 32;
      for (let width = 1 / 32; width > 1e-5; width /= 2) {
        for (const near of [t - width, t + width]) if (near >= 0 && near <= 1 && away(near) < away(t)) t = near;
      }
      if (!best || away(t) < best.distance) best = { s, p, t, ends, straight, distance: away(t) };
    }
  });
  if (!best || best.t < 0.001 || best.t > 0.999) return;
  const { s, p, t, ends, straight } = best, { points } = active.subpaths[s];
  const a = points[p], b = points[(p + 1) % points.length];
  let fresh;
  if (straight) {
    const [x, y] = mix(ends[0], ends[3], t);
    fresh = { x, y, in: null, out: null };
  } else {                                               // split the curve in two that trace the same line
    const [q0, q1, q2] = [0, 1, 2].map(index => mix(ends[index], ends[index + 1], t));
    const r0 = mix(q0, q1, t), r1 = mix(q1, q2, t), [x, y] = mix(r0, r1, t);
    a.out = q0; b.in = q2;
    fresh = { x, y, in: r0, out: r1 };
  }
  points.splice(p + 1, 0, fresh);
  active.selected = new Set([keyOf(s, p + 1)]);
  commit("Add point");
}

// Arrow keys move by document units, as they do for whole shapes.
function nudge(dx, dy) {
  const own = toStage(findElement(active.uid)), sheet = toStage(document.querySelector("#holder svg"));
  if (!own || !sheet) return;
  const matrix = own.inverse().multiply(sheet);
  shift(chosenPoints(), matrix.a * dx + matrix.c * dy, matrix.b * dx + matrix.d * dy);
  commit("Move point");
}

// ---- pointer and keys ----------------------------------------------------------------

function beginDrag(event) {
  const mark = event.target.closest && event.target.closest("#overlay [data-key]");
  // With Space held the stage is being panned, over a point or not.
  if (!active || event.button !== 0 || $("stage").classList.contains("panning")) return;
  if (!mark) {                                           // a click on the outline only counts when doubled
    if (event.target.closest && event.target.closest("#overlay")) event.stopImmediatePropagation();
    return;
  }
  event.stopImmediatePropagation();
  event.preventDefault();
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  const { key, side } = mark.dataset;
  const matrix = toStage(findElement(active.uid));
  if (!matrix) return;
  const wasSelected = active.selected.has(key);
  if (!side && !wasSelected) {
    if (!event.shiftKey) active.selected.clear();
    active.selected.add(key);
  }
  drag = { key, side, inverse: matrix.inverse(), matrix, from: pointer(event), before: clone(active.subpaths),
           linked: !!side && smooth(at(key)), toggle: event.shiftKey && wasSelected, moved: false };
  $("stage").setPointerCapture(event.pointerId);
  changed();
}

function moveDrag(event) {
  if (!drag) return;
  event.stopImmediatePropagation();
  let to = pointer(event);
  if (!drag.moved && Math.hypot(to[0] - drag.from[0], to[1] - drag.from[1]) < 3) return;
  drag.moved = true;
  $("stage").classList.add("moving");
  active.subpaths = clone(drag.before);
  const point = at(drag.key);
  if (!drag.side) {
    if (event.shiftKey) {                                // keep to one axis
      const dx = to[0] - drag.from[0], dy = to[1] - drag.from[1];
      to = Math.abs(dx) > Math.abs(dy) ? [to[0], drag.from[1]] : [drag.from[0], to[1]];
    }
    const a = apply(drag.inverse, ...drag.from), b = apply(drag.inverse, ...to);
    shift(chosenPoints(), b[0] - a[0], b[1] - a[1]);
  } else {
    if (event.shiftKey) to = steady(apply(drag.matrix, point.x, point.y), to);
    const place = apply(drag.inverse, ...to), other = drag.side === "in" ? "out" : "in";
    point[drag.side] = place;
    const dx = place[0] - point.x, dy = place[1] - point.y, length = Math.hypot(dx, dy);
    if (drag.linked && !event.altKey && length > 1e-6) {  // the opposite handle turns with it, keeping its length
      const reach = Math.hypot(point[other][0] - point.x, point[other][1] - point.y);
      point[other] = [point.x - dx / length * reach, point.y - dy / length * reach];
    }
  }
  preview();
}

function endDrag(event) {
  if (!drag) return;
  event.stopImmediatePropagation();
  const finished = drag;
  drag = null;
  $("stage").classList.remove("moving");
  if (!active) return;
  if (event.type === "pointercancel") { active.subpaths = finished.before; emit("doc"); return; }
  if (finished.moved) { commit(finished.side ? "Bend curve" : active.selected.size > 1 ? "Move points" : "Move point"); return; }
  if (!finished.side) {
    if (finished.toggle) active.selected.delete(finished.key);
    else if (!event.shiftKey) active.selected = new Set([finished.key]);
  }
  changed();
  if (findNode(active.uid)) refresh();                   // anything that arrived during the drag
}

function cancelDrag() {
  active.subpaths = drag.before;
  drag = null;
  $("stage").classList.remove("moving");
  emit("doc");
}

function onKey(event) {
  if (!active || event.target.matches("input, textarea, select, [contenteditable]")) return;
  const command = event.ctrlKey || event.metaKey, key = event.key;
  const arrow = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[key];
  const take = () => { event.preventDefault(); event.stopImmediatePropagation(); };
  if (drag) { take(); if (key === "Escape") cancelDrag(); return; }
  if (key === "Escape" || (key === "Enter" && !event.target.matches("button, a"))) { take(); stopPoints(); }
  else if (key === "Delete" || key === "Backspace") { take(); removePoints(); }
  else if (arrow && !command && active.selected.size && !event.target.matches("[role=slider]")) {
    take();
    nudge(arrow[0] * (event.shiftKey ? 10 : 1), arrow[1] * (event.shiftKey ? 10 : 1));
  } else if (command && key.toLowerCase() === "a") {
    take();
    active.subpaths.forEach(({ points }, s) => points.forEach((_, p) => active.selected.add(keyOf(s, p))));
    changed();
  }
}

function renderBar() {
  const bar = $("editbar"), target = pointTarget();
  bar.classList.toggle("on-points", !!active);
  $("edit-points").disabled = !target;
  $("edit-points").title = target ? "Move, add and remove the points of this shape (or double-click it)"
    : state.uids.length ? "Select a single shape to edit its points. Double-click a shape to pick it out of its layer" : "";
  if (!active) return;
  const count = total(active.subpaths), chosen = active.selected.size;
  $("point-count").textContent = chosen ? `${chosen} of ${count} points` : `${count} points`;
  for (const id of ["point-corner", "point-smooth", "point-delete"]) $(id).disabled = !chosen;
  $("point-done").disabled = false;
}

export function initPoints() {
  const stage = $("stage");
  $("edit-points").onclick = () => startPoints();
  $("point-corner").onclick = makeCorner;
  $("point-smooth").onclick = makeSmooth;
  $("point-delete").onclick = removePoints;
  $("point-done").onclick = stopPoints;
  stage.addEventListener("pointerdown", beginDrag, true);
  stage.addEventListener("pointermove", moveDrag, true);
  stage.addEventListener("pointerup", endDrag, true);
  stage.addEventListener("pointercancel", endDrag, true);
  stage.addEventListener("dblclick", event => {
    const under = document.elementFromPoint(event.clientX, event.clientY);
    if (active) {
      if (under && under.closest("#overlay")) {
        event.stopImmediatePropagation();
        if (!under.dataset.key) addPoint(event);
      }
    } else if (canEdit() && under && under.dataset && under.closest("#holder svg")
               && state.uids.length === 1 && under.dataset.uid === state.uids[0] && pointTarget() === state.uids[0]) {
      event.stopImmediatePropagation();                  // a second double-click on a shape opens its points
      startPoints();
    }
  }, true);
  window.addEventListener("keydown", onKey, true);
  on("doc", refresh);
  on("select", () => { if (active && !(state.uids.length === 1 && state.uids[0] === active.uid)) stopPoints(); });
  for (const name of ["select", "doc", "job", "assistant", "points"]) on(name, renderBar);
}
