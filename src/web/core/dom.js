// DOM helpers. Agent-supplied text is untrusted: everything is written as text, never as HTML.

export const $ = (id) => document.getElementById(id);

const present = (child) => child !== null && child !== undefined && child !== false;

function build(node, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) {
    if (present(value)) node.setAttribute(name, value);
  }
  node.append(...children.flat(Infinity).filter(present));
  return node;
}

export const el = (tag, attributes = {}, ...children) =>
  build(document.createElement(tag), attributes, children);

export const svg = (tag, attributes = {}, ...children) =>
  build(document.createElementNS("http://www.w3.org/2000/svg", tag), attributes, children);

export const number = (value, digits = 1) => Number(value ?? 0).toFixed(digits).replace(/\.0+$/, "");
export const percent = (share) => `${number(share * 100, 0)}%`;
export const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString();
