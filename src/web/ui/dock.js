// The run dock and the top bar: scenarios, ledger state, view switch and the kill switch.

import { api } from "../core/api.js";
import { emit, on } from "../core/bus.js";
import { $, el } from "../core/dom.js";
import { sentence, short, words } from "../core/format.js";
import { act, isRunning, loadHistory, notify, scheduleRefresh, store } from "../core/state.js";

const LIVE_PACE_SECONDS = 1.5;

function renderButtons() {
  const running = isRunning();
  const stopped = Boolean(store.snapshot?.kill_switch_active);
  for (const button of document.querySelectorAll("[data-run], #reset")) {
    // Teamwork stays available while stopped, to show that agents really cannot act.
    const isAttack = button.dataset.run && button.dataset.run !== "teamwork";
    button.disabled = running || (stopped && Boolean(isAttack));
  }
}

function healthText({ agents, kill_switch_active: halted, running }) {
  if (halted) return "A human has stopped the network. No agent can act.";
  if (running) return `Running ${words(running)}.`;
  const out = agents.filter((a) => a.status !== "active").length;
  return `${agents.length - out} of ${agents.length} agents active${out ? `, ${out} blocked` : ""}.`;
}

function renderBar(snapshot) {
  document.body.classList.remove("offline");
  const check = store.verification;
  $("health").textContent = healthText(snapshot);
  const where = check.first_bad_seq === null ? "" : ` at entry ${check.first_bad_seq}`;
  const text = check.ok ? "Ledger verified" : `Ledger broken${where}: ${check.reason}`;
  if ($("ledger-badge").textContent !== text) $("ledger-badge").textContent = text;
  $("ledger").classList.toggle("broken", !check.ok);
  $("ledger-count").textContent = `${check.entries} entries`;
  $("ledger-head").textContent = short(check.head_hash) || "none";

  const halted = snapshot.kill_switch_active;
  $("kill-switch").setAttribute("aria-pressed", String(halted));
  $("kill-state").textContent = halted ? "All agents are stopped" : "Agents are running";
  $("kill-action").textContent = halted ? "Resume agents" : "Stop all agents";
  document.body.classList.toggle("halted", halted);
}

async function runScenario(name) {
  if (isRunning()) return;
  store.busy = true;
  renderButtons();
  emit("run-start", { name });
  await act(async () => {
    try {
      const result = name === "teamwork"
        ? await api("/api/run/teamwork", {
          topic: $("topic").value,
          pace_seconds: $("pace").checked ? LIVE_PACE_SECONDS : 0,
        })
        : await api(`/api/run/attack/${name}`, {});
      emit("run-end", { name, result, error: null });
    } catch (error) {
      emit("run-end", { name, result: null, error });
      if (error.status !== 404) throw error;
    } finally {
      store.busy = false;
    }
  });
}

const reset = () => act(async () => {
  await api("/api/reset", {});
  notify("");
  emit("select", { agentId: null });
  emit("fresh", {});
  await loadHistory();
});

async function loadTopics() {
  const topics = await api("/api/topics");
  $("topic").replaceChildren(...topics.map((topic) => el("option", { value: topic }, sentence(topic))));
}

export function mountDock() {
  for (const button of document.querySelectorAll("[data-run]")) {
    button.addEventListener("click", () => runScenario(button.dataset.run));
  }
  $("reset").addEventListener("click", reset);
  $("kill-switch").addEventListener("click", () => {
    const active = !store.snapshot?.kill_switch_active;
    act(() => api("/api/control/kill-switch", { active }));
  });
  on("snapshot", (snapshot) => {
    renderBar(snapshot);
    renderButtons();
    if (!$("topic").options.length) loadTopics().catch((error) => notify(error.message));
  });
  // The arena runs through the same events, so its runs disable these buttons too.
  on("run-start", () => {
    for (const button of document.querySelectorAll("[data-run], #reset")) button.disabled = true;
  });
  on("run-end", () => {
    if (!store.busy) scheduleRefresh();
  });
  on("offline", ({ message }) => {
    document.body.classList.add("offline");
    $("health").textContent = message;
  });
}
