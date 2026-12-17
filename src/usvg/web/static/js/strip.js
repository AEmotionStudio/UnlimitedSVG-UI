// The strip under the canvas: what state the conversion is in, its attempts, and what to do next.

import { api } from "./api.js";
import { $, el, plural } from "./util.js";
import { state, on, selectedMeta, isBusy } from "./state.js";
import { attempt, notice } from "./main.js";

const OUTCOME = { ok: "finished", looped: "got stuck in a loop", truncated: "ran out of room", invalid: "was not a valid SVG" };
let ticker = null;

function statusText(meta) {
  if (meta.state === "queued") return meta.redrawing ? "Waiting for its turn to redraw the area." : "Waiting for its turn.";
  if (meta.state === "running" && meta.redrawing) {
    const [number, count] = meta.redraw_step || [1, 1];
    return count > 1 ? `Redrawing area ${number} of ${count}, outlined on the canvas` : "Redrawing the area outlined on the canvas";
  }
  if (meta.state === "running") return meta.attempts.length ? "Trying again" : "Converting";
  if (meta.state === "finishing") return "Checking the result against the image";
  if (meta.chosen === null) return meta.message || "No SVG came out of this image.";
  const parts = [`Similarity to the image: ${meta.ssim.toFixed(2)}.`];
  if (meta.edited) parts.push("Edited.");
  if (meta.message) parts.push(meta.message);
  return parts.join(" ");
}

function attemptCard(meta, attempt_, index) {
  const usable = attempt_.ssim !== null;
  const chosen = meta.chosen === index;
  const lines = [
    el("strong", {}, `Attempt ${index + 1}`),
    el("span", { class: attempt_.status === "ok" ? "ok" : "bad" }, OUTCOME[attempt_.status] || attempt_.status),
    usable && el("span", {}, `similarity ${attempt_.ssim.toFixed(2)}`),
    usable && attempt_.flagged > 0 && el("span", {}, `${plural(attempt_.flagged, "area differs", "areas differ")}`),
    el("span", { class: "soft" }, `${attempt_.seconds.toFixed(1)} s at temperature ${attempt_.temperature}`),
  ];
  const picture = usable ? el("img", { src: api.url.attempt(meta.id, index), alt: "", loading: "lazy" }) : el("span", { class: "no-picture" }, "no SVG");
  if (!usable || isBusy(meta)) return el("li", { class: chosen ? "chosen" : "" }, el("div", { class: "card" }, picture, el("span", { class: "lines" }, ...lines)));
  return el("li", { class: chosen ? "chosen" : "" }, el("button", {
    type: "button", class: "card", "aria-pressed": String(chosen),
    title: chosen ? "This attempt is the result" : "Use this attempt as the result",
    onclick: async () => {
      if (chosen) return;
      if (meta.edited && !confirm("Use this attempt instead? Your edits to the current result will be lost.")) return;
      if (await attempt(() => api.choose(meta.id, index))) notice(`Using attempt ${index + 1}`);
    },
  }, picture, el("span", { class: "lines" }, ...lines), chosen && el("span", { class: "mark" }, "In use")));
}

function liveCard(meta) {
  const live = state.live.get(meta.id);
  const seconds = live ? Math.max(0, Date.now() / 1000 - live.started) : 0;
  return el("li", { class: "writing" }, el("div", { class: "card" },
    el("span", { class: "no-picture pulse" }, "writing"),
    el("span", { class: "lines" },
      el("strong", {}, `Attempt ${meta.attempts.length + 1}`),
      el("span", {}, live ? `about ${live.tokens.toLocaleString()} tokens` : "starting"),
      el("span", { class: "soft" }, `${seconds.toFixed(0)} s`))));
}

function render() {
  const meta = selectedMeta();
  clearInterval(ticker); ticker = null;
  $("actions").hidden = !meta;
  $("status").textContent = meta ? statusText(meta) : "";
  $("status").classList.toggle("error", !!meta && !isBusy(meta) && meta.chosen === null);
  if (!meta) { $("attempts").replaceChildren(); $("messages").replaceChildren(); return; }

  const busy = isBusy(meta), hasResult = meta.chosen !== null;
  $("attempts").replaceChildren(...meta.attempts.map((attempt_, index) => attemptCard(meta, attempt_, index)),
                                ...(meta.state === "running" && !meta.redrawing ? [liveCard(meta)] : []));
  if (meta.state === "running" && !meta.redrawing) ticker = setInterval(() => {
    const card = $("attempts").querySelector(".writing");
    if (card) card.replaceWith(liveCard(meta));
  }, 500);

  const messages = busy ? [] : [...(hasResult ? meta.warnings.map(text => [text, "warning"]) : []),
                                ...(hasResult ? meta.notes.map(text => [text, ""]) : [])];
  $("messages").replaceChildren(...messages.map(([text, kind]) => el("li", { class: kind }, text[0].toUpperCase() + text.slice(1))));

  $("cancel").hidden = !busy || meta.state === "finishing";
  $("retry-box").hidden = busy;
  $("check").hidden = busy || !hasResult || !meta.edited;
  $("redraw-flagged").hidden = busy || !hasResult || !meta.flagged_cells.length;
  $("export-box").hidden = busy || !hasResult;
  if (hasResult) {
    $("download-svg").href = api.url.svg(meta.id);
    $("download-png").href = api.url.png(meta.id, $("png-width").value);
  }
}

export function initStrip() {
  on("job", render);
  on("live", () => { const meta = selectedMeta(); if (meta && meta.state === "running" && !ticker) render(); });
  $("cancel").onclick = async () => { const meta = selectedMeta(); if (meta && await attempt(() => api.cancel(meta.id))) notice("Cancelling"); };
  $("redraw-flagged").onclick = async () => {
    const meta = selectedMeta();
    if (!meta) return;
    const result = await attempt(() => api.redrawFlagged(meta.id));
    if (result) notice(result.areas.length === 1 ? "Redrawing 1 area" : `Redrawing ${result.areas.length} areas, one after another`);
  };
  $("retry").onclick = async () => {
    const meta = selectedMeta();
    if (meta) await attempt(() => api.retry(meta.id, Number($("temperature").value)));
  };
  $("check").onclick = async () => {
    const meta = selectedMeta();
    const checked = meta && await attempt(() => api.check(meta.id));
    if (checked) notice(checked.flagged_cells.length
      ? `${plural(checked.flagged_cells.length, "area differs", "areas differ")} from the image`
      : `No differing areas. Similarity ${checked.ssim.toFixed(2)}`);
  };
  $("png-width").onchange = render;
  render();
}
