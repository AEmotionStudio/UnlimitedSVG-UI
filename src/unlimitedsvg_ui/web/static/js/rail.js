// The list of conversions down the left side: what is waiting, running and finished.

import { api } from "./api.js";
import { $, el } from "./util.js";
import { state, on, isBusy, sortedJobs } from "./state.js";
import { selectJob, attempt, notice } from "./main.js";

function badge(meta) {
  if (meta.state === "queued") return ["waiting", "Waiting"];
  if (meta.state === "running" && meta.drawing) return ["running", "Drawing"];
  if (meta.state === "running" && meta.redrawing) return ["running", "Redrawing an area"];
  if (meta.state === "running" || meta.state === "finishing") return ["running", "Converting"];
  if (meta.state === "failed") return ["bad", "Failed"];
  if (meta.state === "cancelled") return ["bad", "Cancelled"];
  if (meta.warnings.length) return ["check", "Check"];
  return ["good", "Done"];
}

function render() {
  const jobs = sortedJobs();
  $("rail-empty").hidden = jobs.length > 0;
  $("zip").hidden = !jobs.some(meta => meta.chosen !== null);
  $("clear").hidden = !jobs.some(meta => !isBusy(meta));
  $("jobs").replaceChildren(...jobs.map(meta => {
    const [kind, word] = badge(meta);
    return el("li", { class: meta.id === state.selected ? "current" : "" },
      el("button", { type: "button", class: "job", "aria-current": meta.id === state.selected ? "true" : null,
                     onclick: () => selectJob(meta.id) },
        el("img", { src: api.url.thumb(meta), alt: "", loading: "lazy" }),
        el("span", { class: "name" }, meta.name),
        el("span", { class: `badge ${kind}` }, word)),
      !isBusy(meta) && el("button", {
        type: "button", class: "remove", "aria-label": `Remove ${meta.name} from history`, title: "Remove from history",
        onclick: async () => { if (await attempt(() => api.remove(meta.id))) notice(`Removed ${meta.name}`); },
      }, "×"));
  }));
}

// Text-to-SVG: offered once a ComfyUI workflow is set up (see comfy.py).
async function refreshDraw() {
  let status;
  try { status = await api.drawState(); } catch { return; }
  $("draw").hidden = !status.configured;
  $("draw-go").disabled = !status.ready;
  $("draw-note").textContent = status.problem || "ComfyUI draws the picture, then it is converted like any image.";
}

async function draw() {
  const prompt = $("draw-prompt").value.trim();
  if (!prompt) { $("draw-prompt").focus(); return; }
  const meta = await attempt(() => api.draw(prompt, $("draw-flat").checked));
  if (meta) {
    $("draw-prompt").value = "";
    selectJob(meta.id);
    notice("ComfyUI is drawing the picture; it is converted when it is done.");
  }
}

export function initRail() {
  on("jobs", render);
  $("draw-go").onclick = draw;
  $("draw-prompt").addEventListener("keydown", event => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) draw(); });
  $("draw").addEventListener("toggle", refreshDraw);
  refreshDraw();
  setInterval(refreshDraw, 30000);
  $("clear").onclick = async () => {
    const count = sortedJobs().filter(meta => !isBusy(meta)).length;
    if (!confirm(`Remove ${count === 1 ? "this conversion" : `all ${count} conversions`} from history? Their SVGs and edits are deleted.`)) return;
    const result = await attempt(() => api.clear());
    if (result) notice("History cleared");
  };
  render();
}
