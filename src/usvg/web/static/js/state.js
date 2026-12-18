// What the page knows, and a way for modules to hear about changes.
//
// Events: "jobs" (the list changed), "job" (the selected conversion or its details changed),
// "live" (a new preview for the selected conversion), "doc" (its document loaded, changed or went away),
// "select" and "hover" (an element was picked or pointed at), "points" (point editing started, changed or ended), "assistant" (the assistant reported something),
// "card" (who has the graphics card changed).

export const state = {
  jobs: new Map(),      // id -> meta, as the server describes each conversion
  selected: null,       // id of the conversion on the canvas
  live: new Map(),      // id -> latest preview while that conversion is generating
  doc: null,            // the selected conversion's document: svg, outline, colours, texts, undo, redo
  docVersion: 0,        // goes up whenever doc changes; used to refresh pictures made from it
  uid: null,            // the selected element; with several selected, the one picked last
  uids: [],             // every selected element
  mode: "slider",       // how the canvas compares image and SVG
  showCells: true,      // whether the canvas outlines the areas that differ from the image
  hoverUid: null,
  points: null,         // uid of the shape whose points are being edited, if any
  assisting: null,      // id of the conversion the assistant is working on, if any
  grid: 8,
};

const listeners = new Map();
export function on(name, run) { listeners.set(name, [...(listeners.get(name) || []), run]); }
export function emit(name) { for (const run of listeners.get(name) || []) run(); }

export const selectedMeta = () => state.jobs.get(state.selected) || null;
// "finishing" means generation is over and the result is being scored.
export const isBusy = meta => !!meta && ["queued", "running", "finishing"].includes(meta.state);
// Whether the document can be changed right now: it exists, nothing is running, and it is on show.
export const canEdit = () => !!state.doc && !isBusy(selectedMeta()) && state.mode !== "diff" && state.assisting !== state.selected;
export const sortedJobs = () => [...state.jobs.values()].sort((a, b) => b.created - a.created);

// Find a node of the document outline by uid, with the chain of its ancestors.
export function findNode(uid, node = state.doc && state.doc.outline, trail = []) {
  if (!node) return null;
  if (node.uid === uid) return { node, trail };
  for (const child of node.children || []) {
    const found = findNode(uid, child, [...trail, node]);
    if (found) return found;
  }
  return null;
}

// What to call an element in lists and messages.
export function nodeLabel(node) {
  if (node.id) return node.id;
  if (node.text) return `“${node.text.length > 28 ? node.text.slice(0, 27) + "…" : node.text}”`;
  return { g: "group", rect: "rectangle", path: "path", circle: "circle", ellipse: "ellipse", line: "line",
           polyline: "line", polygon: "polygon", text: "text", tspan: "text", defs: "definitions",
           linearGradient: "gradient", radialGradient: "gradient", stop: "gradient stop", clipPath: "clip",
           filter: "filter", svg: "document" }[node.tag] || node.tag;
}
