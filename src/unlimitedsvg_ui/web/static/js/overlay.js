// The drawing layer over the canvas that holds points, handles and the pen's line, and the small
// amount of curve arithmetic they share. It is drawn in screen pixels, so a point keeps its size at
// any zoom. Points come from the server in a shape's own coordinates:
//   [{ closed, points: [{ x, y, in: [x, y] | null, out: [x, y] | null }] }]

import { $ } from "./util.js";

const NS = "http://www.w3.org/2000/svg";

export function shape(tag, attributes) {
  const node = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

const number = value => String(Number(value.toFixed(4)));

// Subpaths as path data. `place` can move each position first, for example onto the screen.
export function pathData(subpaths, place = (x, y) => [x, y]) {
  const pair = (x, y) => place(x, y).map(number).join(" ");
  const parts = [];
  const segment = (a, b, closing) => {
    if (!a.out && !b.in) { if (!closing) parts.push(`L${pair(b.x, b.y)}`); return; }
    parts.push(`C${pair(...(a.out || [a.x, a.y]))} ${pair(...(b.in || [b.x, b.y]))} ${pair(b.x, b.y)}`);
  };
  for (const { closed, points } of subpaths) {
    parts.push(`M${pair(points[0].x, points[0].y)}`);
    for (let index = 1; index < points.length; index += 1) segment(points[index - 1], points[index]);
    if (closed) { segment(points[points.length - 1], points[0], true); parts.push("Z"); }
  }
  return parts.join("");
}

// From an element's own coordinates to pixels inside the stage, as a matrix; null if it is not drawn.
export function toStage(element) {
  const ctm = element && element.getScreenCTM && element.getScreenCTM();
  if (!ctm || Math.abs(ctm.a * ctm.d - ctm.b * ctm.c) < 1e-12) return null;
  const origin = $("stage").getBoundingClientRect();
  return new DOMMatrix().translate(-origin.left, -origin.top).multiply(DOMMatrix.fromMatrix(ctm));
}

export const apply = (matrix, x, y) => [matrix.a * x + matrix.c * y + matrix.e, matrix.b * x + matrix.d * y + matrix.f];

export function pointer(event) {
  const origin = $("stage").getBoundingClientRect();
  return [event.clientX - origin.left, event.clientY - origin.top];
}

// Keep a step from `from` to `to` level, upright or at 45 degrees.
export function steady(from, to) {
  const dx = to[0] - from[0], dy = to[1] - from[1];
  const angle = Math.round(Math.atan2(dy, dx) / (Math.PI / 4)) * (Math.PI / 4);
  const length = dx * Math.cos(angle) + dy * Math.sin(angle);
  return [from[0] + length * Math.cos(angle), from[1] + length * Math.sin(angle)];
}

// A point's marks: its handles with their stems if asked for, then the point itself.
export function marks(point, matrix, { selected = false, handles = false, smooth = false, key = "" } = {}) {
  const [x, y] = apply(matrix, point.x, point.y), nodes = [];
  if (handles) {
    for (const side of ["in", "out"]) {
      if (!point[side]) continue;
      const [hx, hy] = apply(matrix, ...point[side]);
      nodes.push(shape("line", { class: "stem", x1: x, y1: y, x2: hx, y2: hy }));
      nodes.push(shape("circle", { class: "knob", cx: hx, cy: hy, r: 4, "data-side": side, "data-key": key }));
    }
  }
  const square = { x: x - 4, y: y - 4, width: 8, height: 8, rx: smooth ? 4 : 0 };
  nodes.push(shape("rect", { class: selected ? "point selected" : "point", "data-key": key, ...square }));
  return nodes;
}
