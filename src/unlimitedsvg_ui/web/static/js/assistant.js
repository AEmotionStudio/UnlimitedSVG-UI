// The Assistant tab: ask a local model to edit the open document, and watch what it does.
//
// The page only sends the request and shows what comes back. The model runs on the server, calls the same
// editing tools the page uses, and each change arrives here like any other change to the document.

import { api } from "./api.js";
import { $, el, debounce } from "./util.js";
import { state, on, emit, selectedMeta, isBusy, findNode } from "./state.js";
import { attempt, notice, undo, hoverElement } from "./main.js";

let turns = [];            // finished requests for the selected conversion
let running = null;        // { request, status, steps } while the assistant works on the selected conversion
let shownJob = null;
let models = null;         // what Ollama has, once asked

// "Moved title. Now: box x=…" -> "Moved title."
const short = text => text.split(/(?<=\.)\s/)[0].replace(/, uid e\d+.*$/, ".");
const LOOKING = ["get_outline", "find", "get_selection", "check_against_image"];

// The element a step was about, if it named one that still exists.
function elementOf(step) {
  const reference = step.arguments && typeof step.arguments.element === "string" ? step.arguments.element : null;
  if (!reference || !state.doc) return null;
  if (findNode(reference)) return reference;
  const search = node => (node.id === reference ? node.uid : (node.children || []).map(search).find(Boolean));
  return search(state.doc.outline) || null;
}

function stepLine(step) {
  const looked = LOOKING.includes(step.tool);
  const text = step.failed ? `Tried ${step.tool.replaceAll("_", " ")}: ${short(step.result.replace(/^Error: /, ""))}`
    : looked ? { get_outline: "Looked at the layers.", find: `Searched for "${step.arguments.query ?? ""}".`,
                 get_selection: "Checked what is selected.", check_against_image: short(step.result) }[step.tool]
    : short(step.result);
  const uid = elementOf(step);
  return el("li", { class: step.failed ? "failed" : looked ? "looked" : "", title: step.result,
                    onmouseenter: () => uid && hoverElement(uid), onmouseleave: () => hoverElement(null) }, text);
}

function turnItem(turn, last) {
  const canUndo = last && turn.changes > 0 && state.doc && (state.doc.undo || "").startsWith("Assistant:");
  return el("li", {},
    el("p", { class: "asked" }, turn.request),
    turn.steps.length ? el("ol", { class: "steps" }, ...turn.steps.map(stepLine)) : null,
    turn.answer ? el("p", { class: "answer" }, turn.answer) : null,
    turn.stopped ? el("p", { class: "problem" }, "Stopped.") : null,
    turn.error ? el("p", { class: "problem" }, turn.error) : null,
    el("p", { class: "foot" },
      `${turn.model.split("/").pop()}, ${turn.seconds} s` + (turn.changes ? "" : ", nothing changed"),
      canUndo ? el("button", { type: "button", onclick: undo }, "Undo this request") : null));
}

function render() {
  const talk = $("talk"), meta = selectedMeta();
  const busyHere = !!running, busyElsewhere = !!state.assisting && state.assisting !== state.selected;
  const items = turns.map((turn, index) => turnItem(turn, index === turns.length - 1 && !running));
  if (running) {
    items.push(el("li", {},
      el("p", { class: "asked" }, running.request),
      running.steps.length ? el("ol", { class: "steps" }, ...running.steps.map(stepLine)) : null,
      el("p", { class: "working" }, running.status || "Working.")));
  }
  if (!items.length) {
    items.push(el("li", { class: "empty-talk" },
      "Ask for a change in plain words. The assistant is a model running on this computer through Ollama. " +
      "It edits this document with the same tools as the editor, and each request can be undone in one step."));
  }
  talk.replaceChildren(...items);
  talk.scrollTop = talk.scrollHeight;

  $("stop").hidden = !busyHere;
  $("send").disabled = busyHere || busyElsewhere || !models || !models.models.length || !meta || isBusy(meta);
  $("request").disabled = busyHere;
  $("forget").hidden = !turns.length || busyHere;
  const card = state.card;
  $("ask-hint").textContent =
    models && models.problem ? models.problem
    : models && !models.models.length ? "Ollama has no models. Install one with: ollama pull <model>"
    : busyElsewhere ? "The assistant is working on another conversion."
    : meta && isBusy(meta) ? "The assistant can start when this conversion has finished."
    : card && card.holder === "conversion" && !card.managed ? "The conversion model has the graphics card and was started outside UnlimitedSVG-UI, so the assistant cannot load. Start UnlimitedSVG-UI with ./start.sh to let them take turns."
    : card && card.holder === "conversion" ? "The conversion model will be unloaded while the assistant works. Loading it again for the next conversion takes about a minute."
    : state.uids.length ? `"This" and "these" mean the ${state.uids.length === 1 ? "element" : `${state.uids.length} elements`} you have selected.`
    : "";
}

function renderModels() {
  const select = $("model");
  if (!models) return;
  let saved = null;
  try { saved = localStorage.getItem("usvg-model"); } catch {}
  const names = models.models.map(model => model.name);
  const chosen = names.includes(saved) ? saved : models.default;
  select.replaceChildren(...models.models.map(model => el("option", { value: model.name, selected: model.name === chosen },
    model.name.split("/").pop() + (model.fits ? "" : " (too big for the graphics card; slow)"))));
}

async function loadModels() {
  models = await attempt(() => api.assistant());
  if (!models) return;
  state.assisting = models.running;
  renderModels();
  render();
}

async function loadConversation() {
  const id = state.selected;
  shownJob = id;
  turns = []; running = null;
  if (id) {
    const found = await attempt(() => api.conversation(id));
    if (id !== state.selected) return;
    if (found) {
      turns = found.turns;
      if (found.running) running = { request: found.running, status: "Working.", steps: [] };
    }
  }
  render();
}

function onEvent() {
  const { job, event } = state.lastAssistant;
  if (event.kind === "start") state.assisting = job;
  if (event.kind === "done") state.assisting = null;
  if (job === state.selected) {
    if (event.kind === "start") running = { request: event.request, status: "Starting.", steps: [] };
    else if (event.kind === "status" && running) running.status = event.text;
    else if (event.kind === "step" && running) { running.steps.push(event); running.status = "Working."; }
    else if (event.kind === "done") { running = null; turns = [...turns, event.turn]; }
  }
  if (event.kind === "start" || event.kind === "done") emit("select");   // editing is locked while it works; redraw the handles
  render();
}

async function send() {
  const id = state.selected, request = $("request").value.trim(), model = $("model").value;
  if (!id || !request || !model || running) return;
  try { localStorage.setItem("usvg-model", model); } catch {}
  running = { request, status: "Starting.", steps: [] };
  render();
  const started = await attempt(() => api.ask(id, { request, model, selection: state.uids }));
  if (!started) { running = null; render(); return; }
  $("request").value = "";
}

export function initAssistant() {
  $("ask").addEventListener("submit", event => { event.preventDefault(); send(); });
  $("request").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
  });
  $("stop").onclick = () => attempt(() => api.stopAssistant());
  $("forget").onclick = async () => {
    const id = state.selected;
    if (await attempt(() => api.forget(id))) { if (id === state.selected) turns = []; render(); notice("Conversation cleared"); }
  };
  $("model").onchange = () => { try { localStorage.setItem("usvg-model", $("model").value); } catch {} };
  on("assistant", onEvent);
  on("job", () => { if (state.selected !== shownJob) loadConversation(); else render(); });
  on("doc", render);
  on("card", render);
  // Tell the server what is selected, so a tool that asks (from another program, through MCP) gets an answer.
  const share = debounce(() => { if (state.selected && state.doc) api.select(state.selected, state.uids).catch(() => {}); }, 400);
  on("select", () => { render(); share(); });
  loadModels();
  loadConversation();
}
