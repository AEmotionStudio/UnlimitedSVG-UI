// Starts the page: loads the conversions, listens for server events, and owns the actions
// every other module calls (select, add, edit, undo).

import { api } from "./api.js";
import { $ } from "./util.js";
import { state, on, emit, selectedMeta, isBusy, sortedJobs, findNode } from "./state.js";
import { initCanvas } from "./canvas.js";
import { initInspector } from "./inspector.js";
import { initRail } from "./rail.js";
import { initStrip } from "./strip.js";
import { initEditor } from "./editor.js";
import { initPen } from "./pen.js";
import { initPoints } from "./points.js";
import { initAssistant } from "./assistant.js";

let noticeTimer;
export function notice(text, isError = false) {
  const box = $("notice");
  box.textContent = text;
  box.classList.toggle("error", isError);
  clearTimeout(noticeTimer);
  if (text) noticeTimer = setTimeout(() => { box.textContent = ""; }, isError ? 9000 : 4000);
}

// Run a server call; show its failure instead of throwing.
export async function attempt(run) {
  try { return await run(); }
  catch (error) { notice(error.message, true); return undefined; }
}

async function loadDocument() {
  const id = state.selected;
  const meta = selectedMeta();
  if (!meta || meta.chosen === null) { setDocument(null); return; }
  const doc = await attempt(() => api.document(id));
  if (doc && id === state.selected) setDocument(doc);
}

function setDocument(doc) {
  state.doc = doc;
  state.docVersion += 1;
  // Elements an edit has just made (a copy, a new group) become the selection.
  const wanted = doc && doc.created && doc.created.length ? doc.created : state.uids;
  state.uids = doc ? wanted.filter(uid => findNode(uid)) : [];
  state.uid = state.uids[state.uids.length - 1] || null;
  state.hoverUid = null;
  emit("doc");
  emit("select");
}

export async function selectJob(id) {
  if (state.selected === id) return;
  state.selected = id;
  state.uid = null;
  state.uids = [];
  state.doc = null;
  state.docVersion += 1;
  emit("jobs"); emit("job"); emit("doc"); emit("select");
  if (!id) return;
  const detail = await attempt(() => api.job(id));
  if (!detail || id !== state.selected) return;
  state.jobs.set(id, detail.meta);
  if (detail.live && detail.live.svg) state.live.set(id, detail.live);
  emit("jobs"); emit("job"); emit("live");
  await loadDocument();
}

// Select one element, or with `add` put it in or take it out of the current selection.
export function selectElement(uid, { add = false } = {}) {
  let uids;
  if (!uid) uids = [];
  else if (add) uids = state.uids.includes(uid) ? state.uids.filter(other => other !== uid) : [...state.uids, uid];
  else uids = [uid];
  selectMany(uids);
}

export function selectMany(uids) {
  if (uids.length === state.uids.length && uids.every((uid, index) => uid === state.uids[index])) return;
  state.uids = uids;
  state.uid = uids[uids.length - 1] || null;
  emit("select");
}

// The selection without elements that sit inside another selected element, and without the document itself.
export function selectionRoots() {
  const chosen = new Set(state.uids);
  return state.uids.filter(uid => {
    const found = findNode(uid);
    return found && found.trail.length && !found.trail.some(ancestor => chosen.has(ancestor.uid));
  });
}

export function hoverElement(uid) {
  if (state.hoverUid === uid) return;
  state.hoverUid = uid;
  emit("hover");
}

export async function addFiles(files) {
  const images = [...files].filter(file => file.type.startsWith("image/"));
  if (!images.length) { notice("Those are not images. Use PNG, JPEG or WebP.", true); return; }
  notice(images.length === 1 ? "Adding 1 image" : `Adding ${images.length} images`);
  const result = await attempt(() => api.add(images));
  if (!result) { checkEngine(); return; }
  // A server event about one of these may already have arrived, and is newer than this reply.
  for (const meta of result.added) if (!state.jobs.has(meta.id)) state.jobs.set(meta.id, meta);
  notice(result.refused.length ? `Could not read: ${result.refused.join(", ")}` : "", result.refused.length > 0);
  emit("jobs");
  await selectJob(result.added[0].id);
}

// Apply editing operations to the selected document as one undo step.
export async function edit(ops, label) {
  const id = state.selected;
  const doc = await attempt(() => api.ops(id, ops, label));
  if (doc && id === state.selected) setDocument(doc);
  return !!doc;
}

export async function undo() {
  if (!state.doc || !state.doc.undo) return;
  const id = state.selected, label = state.doc.undo;
  const doc = await attempt(() => api.undo(id));
  if (doc && id === state.selected) { setDocument(doc); notice(`Undid: ${label}`); }
}

export async function redo() {
  if (!state.doc || !state.doc.redo) return;
  const id = state.selected, label = state.doc.redo;
  const doc = await attempt(() => api.redo(id));
  if (doc && id === state.selected) { setDocument(doc); notice(`Redid: ${label}`); }
}

export async function removeSelected() {
  const uids = selectionRoots();
  if (!uids.length) return;
  await edit(uids.map(uid => ({ op: "remove", uid })), uids.length === 1 ? "Delete" : `Delete ${uids.length} elements`);
}

// ---- server events ------------------------------------------------------

function onServerEvent(event) {
  if (event.type === "assistant") { state.lastAssistant = event; emit("assistant"); return; }
  if (event.type === "card") { renderCard(event.card); return; }
  if (event.type === "preview") {
    state.live.set(event.job, event);
    if (event.job === state.selected) emit("live");
    return;
  }
  if (event.type === "deleted") {
    state.jobs.delete(event.job);
    state.live.delete(event.job);
    emit("jobs");
    if (event.job === state.selected) selectJob((sortedJobs()[0] || {}).id || null);
    return;
  }
  const before = state.jobs.get(event.job);
  state.jobs.set(event.job, event.meta);
  if (!isBusy(event.meta)) state.live.delete(event.job);
  else if (event.type === "attempt") state.live.delete(event.job);   // the next attempt starts from nothing
  emit("jobs");
  if (event.job !== state.selected) {
    if (!state.selected) selectJob(event.job);
    return;
  }
  emit("job"); emit("live");
  const resultChanged = !before || before.chosen !== event.meta.chosen || (isBusy(before) && !isBusy(event.meta));
  if (event.type === "document" || (resultChanged && !isBusy(event.meta))) loadDocument();
}

function listen() {
  const source = new EventSource("/api/events");
  source.onmessage = message => onServerEvent(JSON.parse(message.data));
  // The browser reconnects by itself. After a gap, catch up on what was missed.
  let wasDown = false;
  source.onerror = () => { wasDown = true; };
  source.onopen = () => { if (wasDown) { wasDown = false; refresh(); } };
}

async function refresh() {
  const jobs = await attempt(() => api.jobs());
  if (!jobs) return;
  state.jobs = new Map(jobs.map(meta => [meta.id, meta]));
  emit("jobs");
  if (state.selected && !state.jobs.has(state.selected)) state.selected = null;
  if (state.selected) { emit("job"); loadDocument(); }
  else if (jobs.length) selectJob(jobs[0].id);
  else { emit("job"); emit("doc"); }
}

// Who has the graphics card: the conversion model, the assistant's model, or neither.
function renderCard(card) {
  const box = $("engine"), text = box.lastElementChild;
  state.card = card;
  box.title = card.note || "";
  if (card.busy) { box.className = "engine busy"; text.textContent = card.busy; }
  else if (card.holder === "conversion") { box.className = "engine up"; text.textContent = "Conversion model loaded"; }
  else if (card.holder === "assistant") { box.className = "engine up"; text.textContent = `Assistant loaded (${card.model.split("/").pop()})`; }
  else if (card.managed) {
    box.className = "engine " + (card.note ? "down" : "idle");
    text.textContent = card.note || "No model loaded. The conversion model loads when you add an image.";
  } else {
    box.className = "engine down";
    text.replaceChildren("Model server not running. Start it with ");
    const code = document.createElement("code"); code.textContent = "unlimitedsvg-ui engine"; text.append(code);
  }
  emit("card");
}

async function checkEngine() {
  const box = $("engine"), text = box.lastElementChild;
  try {
    const health = await api.health();
    state.grid = health.grid;
    renderCard(health.card);
  } catch {
    box.className = "engine down";
    text.textContent = "This page lost its connection to UnlimitedSVG-UI.";
  }
}

// ---- theme, files, keys --------------------------------------------------

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("theme").textContent = theme === "dark" ? "Light" : "Dark";
  $("theme").setAttribute("aria-label", theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme");
}
function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem("usvg-theme"); } catch {}
  applyTheme(saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  $("theme").onclick = () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem("usvg-theme", next); } catch {}
  };
}

function initFiles() {
  const picker = $("file");
  for (const id of ["add", "choose"]) $(id).onclick = () => picker.click();
  picker.onchange = () => { if (picker.files.length) addFiles(picker.files); picker.value = ""; };
  const stage = $("stage");
  let depth = 0;
  window.addEventListener("dragenter", event => { if ([...event.dataTransfer.types].includes("Files")) { depth += 1; stage.classList.add("dragover"); } });
  window.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) stage.classList.remove("dragover"); });
  window.addEventListener("dragover", event => event.preventDefault());
  window.addEventListener("drop", event => {
    event.preventDefault(); depth = 0; stage.classList.remove("dragover");
    if (event.dataTransfer.files.length) addFiles(event.dataTransfer.files);
  });
  window.addEventListener("paste", event => {
    const files = [...event.clipboardData.files].filter(file => file.type.startsWith("image/"));
    if (files.length) addFiles(files);
  });
}

function initKeys() {
  window.addEventListener("keydown", event => {
    const typing = event.target.matches("input, textarea, select, [contenteditable]");
    const command = event.ctrlKey || event.metaKey;
    if (command && event.key.toLowerCase() === "z" && !typing) { event.preventDefault(); event.shiftKey ? redo() : undo(); }
    else if (command && event.key.toLowerCase() === "y" && !typing) { event.preventDefault(); redo(); }
    else if ((event.key === "Delete" || event.key === "Backspace") && !typing && state.uids.length) { event.preventDefault(); removeSelected(); }
    else if (event.key === "Escape" && !typing) selectElement(null);
  });
}

initTheme();
initFiles();
initKeys();
initCanvas();
initInspector();
initRail();
initStrip();
initEditor();
initPen();              // before the points, so the pen gets the pointer first
initPoints();
initAssistant();
on("doc", () => {
  $("undo").disabled = !(state.doc && state.doc.undo);
  $("redo").disabled = !(state.doc && state.doc.redo);
  $("undo").title = state.doc && state.doc.undo ? `Undo: ${state.doc.undo}` : "";
  $("redo").title = state.doc && state.doc.redo ? `Redo: ${state.doc.redo}` : "";
});
$("undo").onclick = undo;
$("redo").onclick = redo;
checkEngine();
setInterval(checkEngine, 10000);
listen();
refresh();
