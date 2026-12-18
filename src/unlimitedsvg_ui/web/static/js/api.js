// Calls to the UnlimitedSVG-UI server. Every failure becomes an Error whose message can be shown as it is.

async function request(method, url, body) {
  const options = { method };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) { options.body = JSON.stringify(body); options.headers = { "Content-Type": "application/json" }; }
  let response;
  try { response = await fetch(url, options); }
  catch { throw new Error("This page lost its connection to UnlimitedSVG-UI. Check that it is still running."); }
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw new Error(typeof detail === "string" ? detail : `The request failed (${response.status}).`);
  }
  return response.json();
}

const job = id => `/api/jobs/${id}`;

export const api = {
  health: () => request("GET", "/api/health"),
  jobs: () => request("GET", "/api/jobs"),
  job: id => request("GET", job(id)),
  add(files) {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    return request("POST", "/api/jobs", form);
  },
  remove: id => request("DELETE", job(id)),
  clear: () => request("DELETE", "/api/jobs"),
  cancel: id => request("POST", `${job(id)}/cancel`),
  retry: (id, temperature) => request("POST", `${job(id)}/retry`, { temperature }),
  redraw: (id, area) => request("POST", `${job(id)}/redraw`, area),
  redrawFlagged: id => request("POST", `${job(id)}/redraw`, { flagged: true }),
  choose: (id, attempt) => request("POST", `${job(id)}/choose`, { attempt }),
  check: id => request("POST", `${job(id)}/check`),
  drawState: () => request("GET", "/api/draw"),
  draw: (prompt, flat) => request("POST", "/api/draw", { prompt, flat }),
  document: id => request("GET", `${job(id)}/document`),
  points: (id, uid) => request("GET", `${job(id)}/points/${encodeURIComponent(uid)}`),
  ops: (id, ops, label) => request("POST", `${job(id)}/ops`, { ops, label }),
  undo: id => request("POST", `${job(id)}/undo`),
  redo: id => request("POST", `${job(id)}/redo`),
  assistant: () => request("GET", "/api/assistant"),
  conversation: id => request("GET", `${job(id)}/assistant`),
  ask: (id, body) => request("POST", `${job(id)}/assistant`, body),
  stopAssistant: () => request("POST", "/api/assistant/stop"),
  forget: id => request("DELETE", `${job(id)}/assistant`),
  select: (id, uids) => request("POST", `${job(id)}/selection`, { uids }),
  async resultText(id) {
    const response = await fetch(`${job(id)}/result.svg`);
    if (!response.ok) throw new Error("The SVG could not be read.");
    return response.text();
  },
  url: {
    // A text-to-SVG job's picture replaces a blank one once ComfyUI has drawn it.
    input: meta => `${job(meta.id)}/input.png${meta.drawing ? "?v=blank" : ""}`,
    thumb: meta => `${job(meta.id)}/thumb.png${meta.drawing ? "?v=blank" : ""}`,
    attempt: (id, number) => `${job(id)}/attempts/${number}.png`,
    diff: (id, version) => `${job(id)}/diff.png?v=${version}`,
    svg: id => `${job(id)}/result.svg?download_file=true`,
    png: (id, width) => `${job(id)}/result.png?width=${width}`,
    export: (id, options) => `${job(id)}/export?${new URLSearchParams(options)}`,
  },
};
