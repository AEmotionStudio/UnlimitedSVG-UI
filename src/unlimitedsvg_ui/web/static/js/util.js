// Small DOM helpers shared by every module.

export const $ = id => document.getElementById(id);

// el("li", {class: "row", onclick: fn}, child, "text") -> element. Strings become text nodes, never markup.
export function el(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(properties)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key in node && key !== "list") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.filter(child => child !== null && child !== undefined && child !== false));
  return node;
}

export const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;

// Any CSS colour as #rrggbb for <input type="color">, or null if it has no such form.
const probe = document.createElement("canvas").getContext("2d");
export function toHex(colour) {
  probe.fillStyle = "#000000";
  probe.fillStyle = colour;
  const first = probe.fillStyle;
  probe.fillStyle = "#ffffff";
  probe.fillStyle = colour;
  return first === probe.fillStyle && /^#[0-9a-f]{6}$/.test(first) ? first : null;
}

export function debounce(run, wait) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => run(...args), wait); };
}
