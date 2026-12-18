// Editing on the canvas: move, resize and rotate by dragging, and the edit bar's commands
// (order, group, duplicate, align). Nothing is changed only in the page: a drag shows a preview,
// and on release the change is sent to the server as operations, which is also what makes it undoable.

import { $ } from "./util.js";
import { state, on, canEdit, findNode } from "./state.js";
import { edit, selectionRoots, selectMany, removeSelected } from "./main.js";
import { findElement, unionRect, placeBoxes } from "./canvas.js";

let active = null;     // the drag in progress: { kind, handle, start, rect, items }

// A change given in viewport coordinates, as the matrix to apply in the element's parent's coordinates.
function inParentSpace(screen, parentToScreen) {
  return parentToScreen.inverse().multiply(screen).multiply(parentToScreen);
}

const asList = matrix => [matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f];
const isIdentity = matrix => asList(matrix).every((value, index) => Math.abs(value - [1, 0, 0, 1, 0, 0][index]) < 1e-6);

function gather() {
  return selectionRoots().map(uid => {
    const element = findElement(uid);
    if (!element || !element.parentNode.getScreenCTM) return null;
    const ctm = element.parentNode.getScreenCTM();
    return ctm ? { uid, element, original: element.getAttribute("transform"), toScreen: DOMMatrix.fromMatrix(ctm), matrix: null } : null;
  }).filter(Boolean);
}

export function beginMove(x, y) {
  active = { kind: "move", start: { x, y }, items: gather() };
}

export function beginHandle(handle, event) {
  const items = gather();
  active = { kind: handle === "rotate" ? "rotate" : "resize", handle, start: { x: event.clientX, y: event.clientY },
             rect: unionRect(items.map(item => item.uid)), items };
}

function screenChange(event) {
  const { kind, start, rect, handle } = active;
  if (kind === "move") {
    let dx = event.clientX - start.x, dy = event.clientY - start.y;
    if (event.shiftKey) { if (Math.abs(dx) > Math.abs(dy)) dy = 0; else dx = 0; }      // keep to one axis
    return new DOMMatrix().translate(dx, dy);
  }
  if (!rect) return new DOMMatrix();
  const cx = (rect.left + rect.right) / 2, cy = (rect.top + rect.bottom) / 2;
  if (kind === "rotate") {
    let degrees = (Math.atan2(event.clientY - cy, event.clientX - cx) - Math.atan2(start.y - cy, start.x - cx)) * 180 / Math.PI;
    if (event.shiftKey) degrees = Math.round(degrees / 15) * 15;
    return new DOMMatrix().translate(cx, cy).rotate(degrees).translate(-cx, -cy);
  }
  // Resize: the side or corner opposite the handle stays where it is.
  const west = handle.includes("w"), east = handle.includes("e"), north = handle.includes("n"), south = handle.includes("s");
  const ax = west ? rect.right : rect.left, ay = north ? rect.bottom : rect.top;
  const grabbedX = west ? rect.left : rect.right, grabbedY = north ? rect.top : rect.bottom;
  const limit = value => (Math.abs(value) < 0.02 ? (value < 0 ? -0.02 : 0.02) : value);
  let sx = west || east ? limit((event.clientX - ax) / (grabbedX - ax || 1)) : 1;
  let sy = north || south ? limit((event.clientY - ay) / (grabbedY - ay || 1)) : 1;
  if (event.shiftKey && (west || east) && (north || south)) {            // corners keep their proportions with Shift
    const larger = Math.abs(sx) > Math.abs(sy) ? Math.abs(sx) : Math.abs(sy);
    sx = Math.sign(sx) * larger; sy = Math.sign(sy) * larger;
  }
  return new DOMMatrix().translate(ax, ay).scale(sx, sy).translate(-ax, -ay);
}

export function dragTransform(event) {
  if (!active) return;
  const screen = screenChange(event);
  for (const item of active.items) {
    item.matrix = inParentSpace(screen, item.toScreen);
    item.element.setAttribute("transform", `matrix(${asList(item.matrix).join(" ")}) ${item.original || ""}`.trim());
  }
}

export async function endTransform(cancelled = false) {
  if (!active) return;
  const finished = active;
  active = null;
  const restore = () => {
    for (const item of finished.items) {
      if (item.original === null) item.element.removeAttribute("transform");
      else item.element.setAttribute("transform", item.original);
    }
    placeBoxes();
  };
  const changed = finished.items.filter(item => item.matrix && !isIdentity(item.matrix));
  if (cancelled || !changed.length) { restore(); return; }
  const label = { move: "Move", resize: "Resize", rotate: "Rotate" }[finished.kind];
  const ok = await edit(changed.map(item => ({ op: "transform", uid: item.uid, matrix: asList(item.matrix) })), label);
  if (!ok) restore();
}

// ---- commands ---------------------------------------------------------------

const roots = () => (canEdit() ? selectionRoots() : []);

function reorder(to) {
  const uids = roots();
  if (!uids.length) return;
  // Moving several forward one step works from the top down, so they do not swap with each other.
  const ordered = to === "forward" || to === "back" ? [...uids].reverse() : uids;
  edit(ordered.map(uid => ({ op: "reorder", uid, to })), { front: "Bring to front", forward: "Bring forward", backward: "Send backward", back: "Send to back" }[to]);
}

function group() {
  const uids = roots();
  if (uids.length) edit([{ op: "group", uids }], "Group");
}

async function ungroup() {
  const all = roots(), groups = all.filter(uid => findNode(uid).node.tag === "g");
  if (!groups.length) return;
  // Afterwards, what was inside the groups is selected.
  const freed = all.flatMap(uid => (groups.includes(uid) ? (findNode(uid).node.children || []).map(child => child.uid) : [uid]));
  if (await edit(groups.map(uid => ({ op: "ungroup", uid })), "Ungroup")) selectMany(freed);
}

function duplicate() {
  const uids = roots();
  if (uids.length) edit(uids.map(uid => ({ op: "duplicate", uid, dx: 16, dy: 16 })), "Duplicate");
}

// Line the selected elements up with each other, measured as they appear on the canvas.
function align(how) {
  const items = gather();
  const whole = unionRect(items.map(item => item.uid));
  if (items.length < 2 || !whole) return;
  const operations = [];
  for (const item of items) {
    const rect = item.element.getBoundingClientRect();
    const dx = { left: whole.left - rect.left, right: whole.right - rect.right,
                 centre: (whole.left + whole.right - rect.left - rect.right) / 2 }[how] || 0;
    const dy = { top: whole.top - rect.top, bottom: whole.bottom - rect.bottom,
                 middle: (whole.top + whole.bottom - rect.top - rect.bottom) / 2 }[how] || 0;
    if (Math.abs(dx) < 0.01 && Math.abs(dy) < 0.01) continue;
    operations.push({ op: "transform", uid: item.uid, matrix: asList(inParentSpace(new DOMMatrix().translate(dx, dy), item.toScreen)) });
  }
  if (operations.length) edit(operations, `Align ${how}`);
}

// Make one shape of the selected ones, or cut the upper ones out of the lowest.
function combine(how) {
  const order = [];
  const walk = node => { order.push(node.uid); (node.children || []).forEach(walk); };
  const uids = roots();
  if (uids.length < 2) return;
  walk(state.doc.outline);
  uids.sort((a, b) => order.indexOf(a) - order.indexOf(b));
  const [uid, ...cutters] = uids;
  edit([how === "subtract" ? { op: "subtract", uid, cutters } : { op: "combine", uids, how }], how[0].toUpperCase() + how.slice(1));
}

// Move by whole document units with the arrow keys.
function nudge(dx, dy) {
  const uids = roots();
  if (uids.length) edit(uids.map(uid => ({ op: "move", uid, dx, dy })), "Move");
}

function selectAll() {
  if (!state.doc) return;
  selectMany((state.doc.outline.children || [])
    .filter(node => node.tag !== "defs" && (node.id || "").toLowerCase() !== "background").map(node => node.uid));
}

// Add a shape in the middle of the sheet, a fifth of its width across. It can then be dragged into place.
function addShape(shape) {
  const svg = document.querySelector("#holder svg");
  if (!shape || !svg || !canEdit()) return;
  const view = svg.viewBox.baseVal, size = Math.round(view.width / 5);
  const x = Math.round(view.x + (view.width - size) / 2), y = Math.round(view.y + (view.height - size) / 2);
  const made = {
    rectangle: { x, y, width: size, height: size, fill: "#8a94a6" },
    ellipse: { x, y, width: size, height: size, fill: "#8a94a6" },
    line: { x, y: y + size / 2, x2: x + size, y2: y + size / 2, stroke: "#1b2a4a", stroke_width: Math.max(1, Math.round(view.width / 250)) },
    text: { x, y: y + size / 2, text: "Text", size: Math.round(view.width / 16), fill: "#1b2a4a" },
  }[shape];
  edit([{ op: "add", shape, ...made }], `Add ${shape}`);
}

function renderBar() {
  // The bar stays in place with its buttons switched off, so the canvas does not jump on every click.
  const uids = roots();
  $("editbar").hidden = !canEdit();
  $("add-shape").disabled = !canEdit();
  $("editbar").title = uids.length ? "" : "Click a shape on the canvas to select it";
  for (const button of $("editbar").querySelectorAll("button")) button.disabled = !uids.length;
  if (!uids.some(uid => findNode(uid).node.tag === "g")) $("ungroup").disabled = true;
  if (uids.length < 2) for (const button of $("editbar").querySelectorAll("#align button, #combine button")) button.disabled = true;
  $("combine").title = uids.length < 2 ? "Select two or more shapes to combine them (Shift+click adds to the selection)" : "";
  $("align").title = uids.length < 2 ? "Select two or more elements to align them (Shift+click adds to the selection)" : "";
}

export function initEditor() {
  for (const button of $("editbar").querySelectorAll("[data-order]")) button.onclick = () => reorder(button.dataset.order);
  for (const button of $("editbar").querySelectorAll("[data-align]")) button.onclick = () => align(button.dataset.align);
  for (const button of $("editbar").querySelectorAll("[data-combine]")) button.onclick = () => combine(button.dataset.combine);
  $("group").onclick = group;
  $("ungroup").onclick = ungroup;
  $("duplicate").onclick = duplicate;
  $("delete").onclick = removeSelected;
  $("add-shape").onchange = event => { addShape(event.target.value); event.target.value = ""; };
  on("select", renderBar);
  on("doc", renderBar);
  on("job", renderBar);
  on("assistant", renderBar);

  window.addEventListener("keydown", event => {
    if (event.target.matches("input, textarea, select, [contenteditable]") || !canEdit()) return;
    const command = event.ctrlKey || event.metaKey, key = event.key.toLowerCase();
    const arrow = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (arrow && state.uids.length && !command) { event.preventDefault(); nudge(arrow[0] * (event.shiftKey ? 10 : 1), arrow[1] * (event.shiftKey ? 10 : 1)); }
    else if (command && key === "d" && state.uids.length) { event.preventDefault(); duplicate(); }
    else if (command && key === "g") { event.preventDefault(); event.shiftKey ? ungroup() : group(); }
    else if (command && key === "a") { event.preventDefault(); selectAll(); }
    else if (key === "]" && state.uids.length) { event.preventDefault(); reorder(event.shiftKey ? "front" : "forward"); }
    else if (key === "[" && state.uids.length) { event.preventDefault(); reorder(event.shiftKey ? "back" : "backward"); }
  });
}
