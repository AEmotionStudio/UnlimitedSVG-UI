// The inspector: the document's layers, colours, text and source, each a way to change it.
// Every change is sent to the server as an operation (see ops.py); nothing is edited only in the page.

import { api } from "./api.js";
import { $, el, plural, toHex } from "./util.js";
import { state, on, selectedMeta, isBusy, findNode, nodeLabel } from "./state.js";
import { edit, selectElement, hoverElement, removeSelected, attempt, notice } from "./main.js";

const HIGHLIGHT_LIMIT = 400000;     // characters; beyond this the source is shown without colouring
const expanded = new Set();         // uids of layers opened in the tree
let tab = "layers";

function setTab(name) {
  tab = name;
  try { localStorage.setItem("usvg-tab", name); } catch {}
  for (const button of document.querySelectorAll(".tabs [role=tab]")) {
    const current = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(current));
    button.tabIndex = current ? 0 : -1;
  }
  renderVisibility();
  if (name === "code") revealInCode();
}

function renderVisibility() {
  const hasDoc = !!state.doc, meta = selectedMeta();
  const writing = !hasDoc && !!meta && isBusy(meta);
  for (const name of ["layers", "colours", "text", "code", "assistant"])
    $(`panel-${name}`).hidden = name !== tab || !(hasDoc || (name === "code" && writing));
  const hint = $("inspector-empty");
  hint.hidden = hasDoc || (tab === "code" && writing);
  hint.textContent = writing ? "Layers, colours and text appear when the conversion finishes. The Code tab shows the source being written."
    : "The layers, colours and text of the SVG appear here once an image is converted.";
}

// ---- layers ---------------------------------------------------------------

function countDrawn(node) {
  return (node.children || []).reduce((sum, child) => sum + (child.children ? countDrawn(child) : 1), 0);
}

function layerRow(node) {
  const children = node.children || [];
  const open = expanded.has(node.uid);
  const paint = [node.fill, node.stroke].find(value => value && value !== "none" && !value.startsWith("url("));
  const row = el("div", { class: "row" + (state.uids.includes(node.uid) ? " selected" : "") + (node.hidden ? " is-hidden" : ""),
                          onpointerenter: () => hoverElement(node.uid), onpointerleave: () => hoverElement(null) },
    children.length
      ? el("button", { type: "button", class: "twist", "aria-expanded": String(open), "aria-label": open ? "Close this layer" : "Open this layer",
                       onclick: () => { open ? expanded.delete(node.uid) : expanded.add(node.uid); renderTree(); } }, open ? "▾" : "▸")
      : el("span", { class: "twist" }),
    el("button", { type: "button", class: "name" + (node.id ? "" : " unnamed"), title: "Click to select. Shift+click to select several.",
                   onclick: event => selectElement(node.uid, { add: event.shiftKey || event.ctrlKey || event.metaKey }) }, nodeLabel(node)),
    children.length ? el("span", { class: "count" }, String(countDrawn(node))) : null,
    paint ? el("span", { class: "dot", style: `background:${paint}`, title: paint }) : null,
    el("button", { type: "button", class: "eye", "aria-pressed": String(!!node.hidden),
                   onclick: () => edit([{ op: "set_visible", uid: node.uid, visible: !!node.hidden }], `${node.hidden ? "Show" : "Hide"} ${nodeLabel(node)}`) },
       node.hidden ? "Show" : "Hide"));
  return el("li", { dataset: { uid: node.uid } }, row, open ? el("ul", {}, ...children.map(layerRow)) : null);
}

function renderTree() {
  $("tree").replaceChildren(...(state.doc ? (state.doc.outline.children || []).map(layerRow) : []));
}

function colourField(label, value, apply) {
  const usable = value && value !== "none" && !value.startsWith("url(");
  const hex = usable ? toHex(value) : null;
  return el("label", { class: "field" }, label,
    el("input", { type: "color", value: hex || "#000000", "aria-label": `${label} colour`, onchange: event => apply(event.target.value) }),
    el("span", { class: "soft" }, value || "not set"),
    usable ? el("button", { type: "button", onclick: () => apply("none") }, "None") : null);
}

function renderSelection() {
  const box = $("selection");
  const found = state.uid && findNode(state.uid);
  box.hidden = !found;
  if (!found) { box.replaceChildren(); return; }
  if (state.uids.length > 1) {
    box.replaceChildren(
      el("p", {}, `${state.uids.length} elements selected. Drag them on the canvas, or use the bar above it to arrange them.`),
      el("div", { class: "buttons" }, el("button", { type: "button", onclick: () => selectElement(null) }, "Deselect")));
    return;
  }
  const { node } = found, label = nodeLabel(node);
  const number = (text, value, attributes, apply) => {
    const input = el("input", { type: "number", value, "aria-label": text, ...attributes });
    input.onchange = () => { if (input.value !== "" && Number.isFinite(Number(input.value))) apply(Number(input.value)); };
    return el("label", { class: "field" }, text, input);
  };
  const name = el("input", { type: "text", value: node.id || "", placeholder: "Not named", "aria-label": "Layer name", spellcheck: false });
  name.onchange = async () => {
    const wanted = name.value.trim().replace(/\s+/g, "-");
    if (wanted === (node.id || "")) return;
    if (!await edit([{ op: "rename", uid: node.uid, name: wanted || null }], `Rename ${label}`)) name.value = node.id || "";
  };
  name.onkeydown = event => { if (event.key === "Enter") name.blur(); };
  box.replaceChildren(
    el("label", { class: "field" }, "Name", name),
    colourField("Fill", node.fill, value => edit([{ op: "set_fill", uid: node.uid, value }], `Fill of ${label}`)),
    colourField("Stroke", node.stroke, value => edit([{ op: "set_stroke", uid: node.uid, value }], `Stroke of ${label}`)),
    number("Stroke width", node.stroke_width ?? "", { min: 0, step: 0.5, placeholder: "inherited" },
           value => edit([{ op: "set_stroke_width", uid: node.uid, value }], `Stroke width of ${label}`)),
    number("Opacity %", Math.round((node.opacity === null ? 1 : Number(node.opacity)) * 100), { min: 0, max: 100, step: 5 },
           value => edit([{ op: "set_opacity", uid: node.uid, value: Math.min(100, Math.max(0, value)) / 100 }], `Opacity of ${label}`)),
    el("div", { class: "buttons" },
      el("button", { type: "button", onclick: () => edit([{ op: "set_visible", uid: node.uid, visible: !!node.hidden }], `${node.hidden ? "Show" : "Hide"} ${label}`) }, node.hidden ? "Show" : "Hide"),
      el("button", { type: "button", onclick: removeSelected }, "Delete"),
      el("button", { type: "button", onclick: () => selectElement(null) }, "Deselect")));
}

function revealInTree() {
  const found = state.uid && findNode(state.uid);
  if (found) {
    let changed = false;
    for (const ancestor of found.trail.slice(1)) if (!expanded.has(ancestor.uid)) { expanded.add(ancestor.uid); changed = true; }
    if (changed) { renderTree(); }
  }
  for (const row of $("tree").querySelectorAll(".row.selected")) row.classList.remove("selected");
  for (const uid of state.uids) {
    const item = $("tree").querySelector(`li[data-uid="${CSS.escape(uid)}"] > .row`);
    if (!item) continue;
    item.classList.add("selected");
    if (uid === state.uid && tab === "layers") item.scrollIntoView({ block: "nearest" });
  }
}

// ---- colours and text -------------------------------------------------------

function renderColours() {
  const colours = state.doc ? state.doc.colours : [];
  $("swatches").replaceChildren(...colours.map(entry => {
    const hex = toHex(entry.colour);
    const change = value => { if (value && value !== entry.colour) edit([{ op: "replace_colour", old: entry.colour, new: value }], `Change ${entry.colour} to ${value}`); };
    const control = hex
      ? el("input", { type: "color", value: hex, "aria-label": `Change ${entry.colour} everywhere`, onchange: event => change(event.target.value) })
      : el("span", { class: "dot big", style: `background:${entry.colour}` });
    const text = el("input", { type: "text", value: entry.colour, spellcheck: false, "aria-label": `Value of ${entry.colour}`, onchange: event => change(event.target.value.trim()) });
    return el("li", {}, control, text, el("span", { class: "soft" }, `used ${plural(entry.count, "time", "times")}`));
  }));
  if (!colours.length && state.doc) $("swatches").append(el("li", { class: "hint" }, "This SVG has no plain colours."));
  renderMerge();
}

// Colours that look the same, merged into the most used of each group (see palette.py).
function renderMerge() {
  const merges = state.doc && state.doc.merges;
  $("merge").hidden = !merges || !Object.values(merges).some(choice => choice.ops.length);
  if ($("merge").hidden) return;
  const choice = merges[$("merge-strength").value];
  const merging = choice.before - choice.after;
  $("merge-colours").disabled = !merging || isBusy(selectedMeta()) || state.assisting === state.selected;
  $("merge-note").textContent = merging
    ? `${plural(merging, "colour", "colours")} would join a similar one: ${choice.before} colours become ${choice.after}. Colours in gradients are left alone.`
    : "No colours are this alike.";
}

function mergeColours() {
  const strength = $("merge-strength").value, choice = state.doc && state.doc.merges[strength];
  if (!choice || !choice.ops.length) return;
  const merging = choice.before - choice.after;
  edit(choice.ops, "Merge similar colours").then(done => {
    if (done) notice(`Merged ${plural(merging, "colour", "colours")} into similar ones; ${choice.after} colours are left. Undo takes it back.`);
  });
}

function renderTexts() {
  const texts = state.doc ? state.doc.texts : [];
  $("texts").replaceChildren(...texts.map(entry => {
    const input = el("input", { type: "text", value: entry.text, "aria-label": `Wording of “${entry.text}”`,
                                onfocus: () => selectElement(entry.uid) });
    input.onchange = async () => {
      if (input.value === entry.text) return;
      if (!await edit([{ op: "set_text", uid: entry.uid, text: input.value }], `Reword “${entry.text}”`)) input.value = entry.text;
    };
    input.onkeydown = event => { if (event.key === "Enter") input.blur(); };
    return el("li", {}, input, entry.layer ? el("span", { class: "soft" }, entry.layer) : null);
  }));
  if (!texts.length && state.doc) $("texts").append(el("li", { class: "hint" }, "This SVG has no text. The model may have drawn the lettering as shapes."));
}

// ---- code -------------------------------------------------------------------

// Build the coloured source from text nodes and spans only; the SVG text is never parsed as markup here.
function highlight(svg) {
  const out = document.createDocumentFragment();
  const span = (kind, text) => el("span", { class: kind }, text);
  for (const chunk of svg.match(/<[^>]*>|[^<]+/g) || []) {
    const opening = /^<([A-Za-z][\w:.-]*)/.exec(chunk);
    if (!opening) { out.append(chunk.startsWith("<") ? span("tag", chunk) : chunk); continue; }
    const element = el("span", { class: "element" }, span("tag", `<${opening[1]}`));
    const attribute = /\s+([\w:.-]+)\s*=\s*("[^"]*"|'[^']*')/g;
    let match;
    while ((match = attribute.exec(chunk))) {
      if (match[1] === "data-uid") { element.dataset.uid = match[2].slice(1, -1); continue; }
      element.append(" ", span("attr", match[1]), "=", span("value", match[2]));
    }
    element.append(span("tag", chunk.trimEnd().endsWith("/>") ? " />" : ">"));
    out.append(element);
  }
  return out;
}

function renderCode() {
  const pre = $("code");
  $("copy").hidden = !state.doc;
  if (!state.doc) { if (!isBusy(selectedMeta() || {})) pre.replaceChildren(); return; }
  const svg = state.doc.svg;
  if (svg.length > HIGHLIGHT_LIMIT) pre.textContent = svg.replace(/ data-uid="e\d+"/g, "");
  else pre.replaceChildren(highlight(svg));
  pre.scrollTop = 0;
  revealInCode();
}

function renderLiveCode() {
  const meta = selectedMeta();
  if (state.doc || !meta || !isBusy(meta)) return;
  const live = state.live.get(meta.id), pre = $("code");
  pre.textContent = live ? (live.code_cut ? "…\n" : "") + live.code : "";
  pre.scrollTop = pre.scrollHeight;
  renderVisibility();
}

function revealInCode() {
  const pre = $("code");
  for (const element of pre.querySelectorAll(".element.selected")) element.classList.remove("selected");
  const element = state.uid && pre.querySelector(`.element[data-uid="${CSS.escape(state.uid)}"]`);
  if (!element) return;
  element.classList.add("selected");
  if (tab === "code") element.scrollIntoView({ block: "center" });
}

export function initInspector() {
  for (const button of document.querySelectorAll(".tabs [role=tab]")) button.onclick = () => setTab(button.dataset.tab);
  $("merge-strength").onchange = renderMerge;
  $("merge-colours").onclick = mergeColours;
  $("code").addEventListener("click", event => {
    const element = event.target.closest(".element[data-uid]");
    if (element && !getSelection().toString()) selectElement(element.dataset.uid);
  });
  $("copy").onclick = async () => {
    const id = state.selected;
    const text = await attempt(() => api.resultText(id));
    if (text === undefined) return;
    try { await navigator.clipboard.writeText(text); notice("SVG copied"); }
    catch { notice("Copying is blocked in this browser. Use Download SVG instead.", true); }
  };
  on("doc", () => { expandedPrune(); renderVisibility(); renderTree(); renderSelection(); renderColours(); renderTexts(); renderCode(); });
  on("job", () => { renderVisibility(); renderLiveCode(); });
  on("live", renderLiveCode);
  on("select", () => { renderSelection(); revealInTree(); revealInCode(); });
  let saved = null;
  try { saved = localStorage.getItem("usvg-tab"); } catch {}
  setTab(["layers", "colours", "text", "code", "assistant"].includes(saved) ? saved : "layers");
}

// Forget opened layers that no longer exist, so the set does not grow for ever.
function expandedPrune() {
  for (const uid of [...expanded]) if (!findNode(uid)) expanded.delete(uid);
}
