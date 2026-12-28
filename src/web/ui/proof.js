// Merkle inclusion proof, checked here in the browser. Nothing on this panel trusts
// the server's own verdict: every hash is recomputed with WebCrypto.

import { emit, on } from "../core/bus.js";
import { api } from "../core/api.js";
import { el, svg, clock } from "../core/dom.js";

const PIN_KEY = "verimesh-network-key";
const STEP_MS = 90;
const ROW = 40;

const encoder = new TextEncoder();
const toHex = (bytes) => [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");
const fromHex = (hex) => Uint8Array.from(hex.match(/../g) ?? [], (pair) => parseInt(pair, 16));
const short = (hex) => `${hex.slice(0, 10)}…${hex.slice(-4)}`;

const sha256 = async (bytes) => toHex(await crypto.subtle.digest("SHA-256", bytes));

function joined(prefix, ...hexes) {
  const parts = hexes.map(fromHex);
  const out = new Uint8Array(1 + parts.reduce((n, p) => n + p.length, 0));
  out[0] = prefix;
  let offset = 1;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonical(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

const PREIMAGE_FIELDS = ["seq", "timestamp", "kind", "actor", "subject", "payload", "prev_hash"];

function sameEntry(preimage, entry) {
  try {
    const parsed = JSON.parse(preimage);
    return Object.keys(parsed).length === PREIMAGE_FIELDS.length
      && PREIMAGE_FIELDS.every((field) => canonical(parsed[field]) === canonical(entry[field]));
  } catch {
    return false;
  }
}

// Change one character inside a string value, so the text still parses but says something else.
function tamper(preimage) {
  const match = /"subject":"([^"\\])/.exec(preimage) ?? /[0-9]/.exec(preimage);
  if (!match) return `${preimage} `;
  const at = match.index + match[0].length - 1;
  const swapped = preimage[at] === "x" ? "y" : "x";
  return preimage.slice(0, at) + (/[0-9]/.test(preimage[at]) ? (preimage[at] === "1" ? "2" : "1") : swapped)
    + preimage.slice(at + 1);
}

// RFC 9162: the leaf's position and the tree size fix which side every sibling is on.
function sides(index, size) {
  if (size <= 1) return [];
  let split = 1;
  while (split * 2 < size) split *= 2;
  return index < split ? [...sides(index, split), "right"] : [...sides(index - split, size - split), "left"];
}

async function checkSignature(publicKey, signature, message) {
  let key;
  try {
    key = await crypto.subtle.importKey("raw", fromHex(publicKey), { name: "Ed25519" }, false, ["verify"]);
  } catch {
    return null; // this browser has no Ed25519 in WebCrypto
  }
  try {
    return await crypto.subtle.verify({ name: "Ed25519" }, key, fromHex(signature), encoder.encode(message));
  } catch {
    return false;
  }
}

// The first key seen in this browser session is the one later proofs must use.
let pinned = null;
function pinKey(key) {
  try {
    pinned ??= sessionStorage.getItem(PIN_KEY);
    if (!pinned) sessionStorage.setItem(PIN_KEY, key);
  } catch {
    // storage blocked: the pin then lasts as long as the page
  }
  pinned ??= key;
  return pinned === key;
}

function copyButton(label, value) {
  const button = el("button", { type: "button", class: "copy" }, `Copy ${label}`);
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(value);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Copy was refused";
    }
    setTimeout(() => { button.textContent = `Copy ${label}`; }, 1400);
  });
  return button;
}

function readable(value) {
  if (Array.isArray(value)) {
    if (!value.length) return "none";
    if (value.every((v) => v === null || typeof v !== "object")) return value.join(", ");
    return el("ol", {}, value.map((v) => el("li", {}, readable(v))));
  }
  if (value && typeof value === "object") {
    return el("dl", {}, Object.entries(value).map(([k, v]) => [el("dt", {}, k.replaceAll("_", " ")), el("dd", {}, readable(v))]));
  }
  const text = String(value ?? "none");
  return /^[0-9a-f]{32,}$/.test(text) ? el("code", { title: text }, short(text)) : text;
}

export function mountProof(host) {
  let proof = null;
  let run = 0; // newer requests cancel older animations

  const heading = el("h3", {}, "Pick a ledger entry");
  const previous = el("button", { type: "button", "aria-label": "Previous entry" }, "Previous");
  const next = el("button", { type: "button", "aria-label": "Next entry" }, "Next");
  const toggle = el("input", { type: "checkbox", role: "switch" });
  const verdict = el("p", { class: "proof-verdict", role: "status" }, "Pick a ledger entry to check it.");
  const warning = el("p", { class: "proof-warning", role: "alert", hidden: "" });
  const steps = el("ol", { class: "proof-steps" });
  const tree = el("div", { class: "proof-tree" });
  const content = el("div", { class: "proof-content" });
  const copies = el("div", { class: "proof-copies" });

  host.classList.add("proof-panel");
  host.replaceChildren(
    heading,
    el("div", { class: "proof-tools" }, previous, next,
      el("label", { class: "switch" }, toggle, "Tamper with it")),
    verdict, warning, steps, tree, content, copies);

  previous.addEventListener("click", () => proof && proof.entry.seq > 1 && emit("inspect", { seq: proof.entry.seq - 1 }));
  next.addEventListener("click", () => proof && emit("inspect", { seq: proof.entry.seq + 1 }));
  toggle.addEventListener("change", () => proof && verify());

  function step(label) {
    const state = el("span", { class: "step-state" }, "checking");
    const note = el("span", { class: "step-note" });
    const item = el("li", { class: "pending" }, el("span", { class: "step-label" }, label), state, note);
    steps.append(item);
    return (ok, detail = "") => {
      item.className = ok === null ? "unchecked" : ok ? "pass" : "fail";
      state.textContent = ok === null ? "not checked" : ok ? "matches" : "fails";
      note.textContent = detail;
      return ok;
    };
  }

  async function verify() {
    const mine = ++run;
    const tampered = toggle.checked;
    const { entry, path, tree_head: head } = proof;
    const preimage = tampered ? tamper(proof.preimage) : proof.preimage;
    const pause = () => new Promise((resolve) => setTimeout(resolve,
      matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : STEP_MS));
    const failures = [];
    let number = 0;
    const settle = (done, ok, detail, label) => {
      number += 1;
      done(ok, detail);
      if (ok === false) failures.push(`step ${number}, ${label}`);
    };

    steps.replaceChildren();
    warning.hidden = true;
    verdict.className = "proof-verdict";
    verdict.textContent = tampered ? "Checking the altered copy." : "Checking.";
    showContent(preimage, tampered);

    if (!globalThis.crypto?.subtle) {
      verdict.textContent = "This page cannot verify: WebCrypto needs localhost or HTTPS.";
      return;
    }

    let done = step("Content hashes to the entry hash");
    const hash = await sha256(encoder.encode(preimage));
    if (mine !== run) return;
    settle(done, hash === entry.entry_hash, `sha256 gives ${short(hash)}`, "the content hash");

    done = step("Hashed text is the entry shown");
    settle(done, sameEntry(preimage, entry), "sequence, time, kind, parties, payload, previous hash", "the entry fields");

    done = step("Leaf hash");
    const leaf = await sha256(joined(0, hash));
    if (mine !== run) return;
    settle(done, leaf === proof.leaf_hash, "sha256 of byte 0x00 and the entry hash", "the leaf");

    done = step(`Path of ${path.length} hashes reaches the signed root`);
    const draw = drawTree(path.length);
    draw.node(0, leaf, "leaf");
    let node = leaf;
    for (let i = 0; i < path.length; i += 1) {
      await pause();
      const { side, hash: sibling } = path[i];
      node = await sha256(side === "left" ? joined(1, sibling, node) : joined(1, node, sibling));
      if (mine !== run) return;
      draw.sibling(i, sibling, side);
      draw.node(i + 1, node, i + 1 === path.length ? "root" : "");
    }
    let signed = {};
    try {
      signed = JSON.parse(proof.tree_head_payload);
    } catch {
      // an unreadable payload simply fails the comparison below
    }
    const placed = sides(entry.seq - 1, head.tree_size).join() === path.map((p) => p.side).join();
    const rooted = placed && node === signed.root_hash && node === head.root_hash && signed.tree_size === head.tree_size;
    draw.finish(rooted);
    settle(done, rooted, placed ? `tree of ${head.tree_size} entries, root ${short(node)}` : "the path does not belong to this position", "the root");

    done = step("Network signed that root (Ed25519)");
    const ok = await checkSignature(proof.network_public_key, head.signature, proof.tree_head_payload);
    if (mine !== run) return;
    settle(done, ok, ok === null ? "This browser has no Ed25519 in WebCrypto." : `key ${short(proof.network_public_key)}`,
      "the signature");

    if (!pinKey(proof.network_public_key)) {
      warning.hidden = false;
      warning.textContent = "The network key changed since this session began. Someone else may be signing this log.";
    }
    verdict.className = `proof-verdict ${failures.length ? "fail" : ok === null || !warning.hidden ? "unchecked" : "pass"}`;
    if (failures.length) {
      verdict.textContent = `${tampered ? "Tampering caught" : "Proof rejected"}: fails at ${failures[0]}.`;
    } else if (ok === null) {
      verdict.textContent = `Entry ${entry.seq} is in the tree. Its signature is unchecked in this browser.`;
    } else {
      verdict.textContent = `Entry ${entry.seq} is proven to be in the log the network signed.`;
    }
  }

  // Leaf at the bottom, root at the top; each sibling joins from its real side.
  function drawTree(levels) {
    const height = (levels + 1) * ROW + 8;
    const picture = svg("svg", { viewBox: `0 0 360 ${height}`, role: "img", "aria-label": `Path of ${levels} steps from the leaf to the root` });
    tree.replaceChildren(picture);
    const y = (level) => height - 24 - level * ROW;
    const box = (x, level, hash, tag, type) => svg("g", { class: `tree-node ${type}` },
      svg("rect", { x: x - 54, y: y(level) - 12, width: 108, height: 24, rx: 4 }),
      svg("text", { x, y: y(level) + 4 }, hash.slice(0, 10)),
      svg("title", {}, `${tag} ${hash}`));
    let root = null;
    return {
      node(level, hash, tag) {
        const group = box(180, level, hash, tag || `level ${level}`, "spine");
        if (tag) group.append(svg("text", { class: "tree-tag", x: 180, y: y(level) + (tag === "root" ? -17 : 23) }, tag));
        picture.append(group);
        if (tag === "root") root = group;
      },
      sibling(level, hash, side) {
        const x = side === "left" ? 58 : 302;
        const edge = side === "left" ? x + 54 : x - 54;
        picture.prepend(svg("path", { class: "tree-link", d: `M180 ${y(level) - 12}V${y(level + 1) + 12}M${edge} ${y(level)}H180V${y(level + 1)}` }));
        picture.append(box(x, level, hash, `${side} sibling`, "sibling"));
      },
      finish: (ok) => root?.classList.add(ok ? "pass" : "fail"),
    };
  }

  function showContent(preimage, tampered) {
    let shown = proof.entry;
    try {
      shown = JSON.parse(preimage);
    } catch {
      // keep the entry as received
    }
    content.replaceChildren(
      el("h3", {}, tampered ? "Altered copy (only in this browser)" : "What the entry says"),
      readable({
        kind: String(shown.kind).replaceAll("_", " "), actor: shown.actor, subject: shown.subject,
        time: clock(shown.timestamp), ...shown.payload, previous_hash: shown.prev_hash,
      }));
  }

  on("inspect", async ({ seq }) => {
    const mine = ++run;
    heading.textContent = `Ledger entry ${seq}`;
    verdict.className = "proof-verdict";
    verdict.textContent = "Fetching the proof.";
    try {
      const result = await api(`/api/ledger/proof/${seq}`);
      if (mine !== run) return;
      proof = result;
    } catch (error) {
      if (mine !== run) return;
      proof = null;
      for (const node of [steps, tree, content, copies]) node.replaceChildren();
      verdict.className = "proof-verdict fail";
      verdict.textContent = error.message;
      return;
    }
    toggle.checked = false;
    copies.replaceChildren(
      copyButton("entry hash", proof.entry.entry_hash),
      copyButton("root", proof.tree_head.root_hash),
      copyButton("whole proof", JSON.stringify(proof, null, 2)));
    host.scrollTop = 0;
    verify();
  });
}
