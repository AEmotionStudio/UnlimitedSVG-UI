// The list of conversions down the left side: what is waiting, running and finished.

import { api } from "./api.js";
import { $, el } from "./util.js";
import { state, on, isBusy, sortedJobs } from "./state.js";
import { selectJob, attempt, notice } from "./main.js";

function badge(meta) {
  if (meta.state === "queued") return ["waiting", "Waiting"];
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
        el("img", { src: api.url.thumb(meta.id), alt: "", loading: "lazy" }),
        el("span", { class: "name" }, meta.name),
        el("span", { class: `badge ${kind}` }, word)),
      !isBusy(meta) && el("button", {
        type: "button", class: "remove", "aria-label": `Remove ${meta.name} from history`, title: "Remove from history",
        onclick: async () => { if (await attempt(() => api.remove(meta.id))) notice(`Removed ${meta.name}`); },
      }, "×"));
  }));
}

export function initRail() {
  on("jobs", render);
  $("clear").onclick = async () => {
    const count = sortedJobs().filter(meta => !isBusy(meta)).length;
    if (!confirm(`Remove ${count === 1 ? "this conversion" : `all ${count} conversions`} from history? Their SVGs and edits are deleted.`)) return;
    const result = await attempt(() => api.clear());
    if (result) notice("History cleared");
  };
  render();
}
