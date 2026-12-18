// The strip under the canvas: what state the conversion is in, its attempts, and what to do next.

import { api } from "./api.js";
import { $, el, plural } from "./util.js";
import { state, on, selectedMeta, isBusy } from "./state.js";
import { attempt, notice, edit } from "./main.js";
import { zoomToArea, paddedArea } from "./canvas.js";

const OUTCOME = { ok: "finished", looped: "got stuck in a loop", truncated: "ran out of room", invalid: "was not a valid SVG" };
let ticker = null;

function statusText(meta) {
  if (meta.state === "queued") return meta.redrawing ? "Waiting for its turn to redraw the area."
    : meta.drawing ? `Waiting for its turn to be drawn: “${meta.drawing.prompt}”` : "Waiting for its turn.";
  if (meta.state === "running" && meta.drawing) return meta.message || "ComfyUI is drawing the picture.";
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
      notice(`Loading attempt ${index + 1}…`);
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

// One place where the SVG's text and the image's disagree, with what can be done about it.
function textIssue(meta, issue) {
  const actions = [];
  if (issue.fix) actions.push(el("button", {
    type: "button", title: "Give the SVG's text the wording the image has",
    onclick: async () => {
      if (await edit([{ op: "set_text", uid: issue.fix, text: issue.image }], "Fix text")) {
        notice(`Changed the text to “${issue.image}”`);
        attempt(() => api.check(meta.id));
      }
    },
  }, `Use “${issue.image}”`));
  if (issue.kind === "extra") actions.push(el("button", {
    type: "button", title: "Delete this text from the SVG",
    onclick: async () => {
      if (await edit(issue.uids.map(uid => ({ op: "remove", uid })), "Delete text")) {
        notice(`Deleted “${issue.svg}”`);
        attempt(() => api.check(meta.id));
      }
    },
  }, "Delete"));
  if (issue.write) actions.push(el("button", {
    type: "button", title: "Put text with the image's words in place of the shapes drawing them",
    onclick: async () => {
      const removed = issue.write.length - 1;
      if (await edit(issue.write, "Write text")) {
        notice(`Wrote “${issue.image}” as text` + (removed ? `, in place of ${plural(removed, "shape", "shapes")}` : ""));
        attempt(() => api.check(meta.id));
      }
    },
  }, "Write as text"));
  actions.push(el("button", {
    type: "button", title: "Have the model draw this part again from a larger crop of the image",
    onclick: async () => { if (await attempt(() => api.redraw(meta.id, paddedArea(issue.area)))) notice("Redrawing that text"); },
  }, "Redraw"));
  actions.push(el("button", { type: "button", onclick: () => zoomToArea(issue.area) }, "Show"));
  return el("li", {}, el("span", {}, issue.sentence), ...actions);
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
                                ...(meta.state === "running" && !meta.redrawing && !meta.drawing ? [liveCard(meta)] : []));
  if (meta.state === "running" && !meta.redrawing && !meta.drawing) ticker = setInterval(() => {
    const card = $("attempts").querySelector(".writing");
    if (card) card.replaceWith(liveCard(meta));
  }, 500);

  const messages = busy ? [] : [...(hasResult ? meta.warnings.map(text => [text, "warning"]) : []),
                                ...(hasResult ? meta.notes.map(text => [text, ""]) : [])];
  $("messages").replaceChildren(...messages.map(([text, kind]) => el("li", { class: kind }, text[0].toUpperCase() + text.slice(1))));
  $("text-issues").replaceChildren(...(busy || !hasResult ? [] : (meta.text_issues || []).map(issue => textIssue(meta, issue))));
  const rewordable = busy || !hasResult ? [] : (meta.text_issues || []).filter(issue => issue.fix);
  $("text-box").hidden = rewordable.length < 2;
  $("fix-all-text").textContent = `Use the image's wording in all ${rewordable.length} places`;

  $("cancel").hidden = !busy || meta.state === "finishing";
  $("retry-box").hidden = busy;
  $("check").hidden = busy || !hasResult || !meta.edited;
  $("redraw-flagged").hidden = busy || !hasResult || !meta.flagged_cells.length;
  $("export-box").hidden = $("export-more").hidden = busy || !hasResult;
  if (hasResult) {
    // "No background" and "As an icon" change every download, the SVG and PNG ones too.
    const icon = $("export-icon").checked, transparent = $("export-transparent").checked;
    const options = format => ({ format, transparent: transparent || icon, ...(icon ? { icon: 24, single_colour: true } : {}) });
    const plain = !icon && !transparent;
    $("download-svg").href = plain ? api.url.svg(meta.id) : api.url.export(meta.id, options("svg"));
    $("download-png").href = plain ? api.url.png(meta.id, $("png-width").value)
      : api.url.export(meta.id, { ...options("png"), width: $("png-width").value });
    const format = $("export-format").value;
    $("export-animation").hidden = format !== "animated-svg";
    $("download-other").href = api.url.export(meta.id, { ...options(format), animation: $("export-animation").value });
  }
}

export function initStrip() {
  on("job", render);
  on("live", () => { const meta = selectedMeta(); if (meta && meta.state === "running" && !ticker) render(); });
  $("fix-all-text").onclick = async () => {
    const meta = selectedMeta();
    const rewordable = meta ? (meta.text_issues || []).filter(issue => issue.fix) : [];
    if (!rewordable.length) return;
    if (await edit(rewordable.map(issue => ({ op: "set_text", uid: issue.fix, text: issue.image })), "Fix text")) {
      notice(`Changed ${plural(rewordable.length, "text", "texts")} to the image's wording. Undo takes it back.`);
      attempt(() => api.check(meta.id));
    }
  };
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
  for (const id of ["export-format", "export-animation", "export-transparent", "export-icon"]) $(id).onchange = render;
  // Fetched first, so a format that cannot be made says why instead of opening an error page.
  $("download-other").onclick = async event => {
    event.preventDefault();
    const link = event.currentTarget;
    const response = await fetch(link.href);
    if (!response.ok) {
      let reason = "That export could not be made.";
      try { reason = (await response.json()).detail || reason; } catch {}
      notice(reason, true);
      return;
    }
    const name = (response.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/);
    const url = URL.createObjectURL(await response.blob());
    const save = el("a", { href: url, download: name ? name[1] : "export" });
    document.body.append(save);
    save.click();
    save.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  };
  render();
}
