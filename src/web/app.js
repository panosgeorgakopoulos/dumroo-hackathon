// Bootstrap: wire the shell, start the data, then load the 3D scene and the tool panels.
// Agent-supplied text is untrusted: everything is written as text, never as HTML.

import { emit, on } from "./core/bus.js";
import { $ } from "./core/dom.js";
import { closeTop, sheet } from "./core/sheet.js";
import { notify, start, store } from "./core/state.js";
import { mountDock } from "./ui/dock.js";
import { mountFeed } from "./ui/feed.js";
import { mountInspector } from "./ui/inspector.js";
import { mountResult } from "./ui/result.js";

const VIEWS = ["office", "table", "graph"];
let scene = null;
let view = "office";

function setView(name) {
  view = name;
  for (const other of VIEWS) $(`view-${other}`).setAttribute("aria-pressed", String(other === name));
  document.body.dataset.view = name;
  if (name !== "graph") scene?.setView(name);
  emit("view", { name });
}

// A panel that fails to load must not take the page with it.
async function mount(path, name, host) {
  try {
    const module = await import(path);
    return await module[name](host);
  } catch (error) {
    console.warn(`${name} is not available: ${error.message}`);
    return null;
  }
}

// Panels that arrive late still need what was already announced.
function replay() {
  if (store.entries.length) emit("history", store.entries);
  if (store.snapshot) emit("snapshot", store.snapshot);
}

async function mountScene() {
  scene = await mount("./scene/index.js", "mountScene", $("scene"));
  $("loading").hidden = true;
  if (scene) {
    $("scene").classList.add("ready");
    if (view !== "graph") scene.setView(view);
    return;
  }
  for (const name of ["office", "table"]) $(`view-${name}`).disabled = true;
  setView("graph");
  notify("The 3D room could not start in this browser, so the trust graph is shown instead.");
}

function wireSheets() {
  const proof = sheet($("proof-sheet"));
  const arena = sheet($("arena-sheet"));
  on("inspect", () => proof.open());
  $("open-arena").addEventListener("click", arena.open);
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-inspect]");
    if (button) emit("inspect", { seq: Number(button.dataset.inspect) });
  });
  $("ledger").addEventListener("click", () => {
    const seq = store.entries.at(-1)?.seq;
    if (seq) emit("inspect", { seq });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (!closeTop()) emit("select", { agentId: null });
  });
}

mountResult();
mountFeed();
mountInspector();
mountDock();
wireSheets();
for (const name of VIEWS) $(`view-${name}`).addEventListener("click", () => setView(name));
on("scrub", ({ seq }) => document.body.classList.toggle("replaying", seq !== null));

// The tool panels listen before the first data arrives; the scene is heavier and follows.
await Promise.all([
  mount("./ui/graph.js", "mountGraph", $("graph-view")),
  mount("./ui/scrubber.js", "mountScrubber", $("scrubber")),
  mount("./ui/proof.js", "mountProof", $("proof")),
  mount("./ui/arena.js", "mountArena", $("arena")),
]);
start();
await mountScene();
replay();
