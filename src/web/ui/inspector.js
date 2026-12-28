// The right column: tabs, the selected agent and the human controls.

import { api } from "../core/api.js";
import { emit, on } from "../core/bus.js";
import { $, el, number } from "../core/dom.js";
import { facts, tag } from "../core/format.js";
import { act, findAgent, store } from "../core/state.js";

const TABS = ["result", "lesson", "activity", "agent"];
let selected = null;
let rosterKey = "";

export function showTab(name, { focus = false } = {}) {
  for (const tab of TABS) {
    const active = tab === name;
    $(`panel-${tab}`).hidden = !active;
    $(`tab-${tab}`).setAttribute("aria-selected", String(active));
    $(`tab-${tab}`).tabIndex = active ? 0 : -1;
  }
  setCollapsed(false);
  if (focus) $(`tab-${name}`).focus();
}

function setCollapsed(collapsed) {
  document.body.classList.toggle("inspector-collapsed", collapsed);
  $("collapse").setAttribute("aria-expanded", String(!collapsed));
  $("collapse").textContent = collapsed ? "Show panel" : "Hide";
}

const scopeText = (scope) => [
  scope.allowed_tools.join(", ") || "no tools",
  `risk level ${scope.max_risk_tier}`,
  `${scope.rate_limit_per_minute} messages a minute`,
].join("; ");

function leaseText(lease) {
  if (!lease) return "none, cannot act";
  const at = new Date(lease.expires_at * 1000);
  return `${at > Date.now() ? "active until" : "expired at"} ${at.toLocaleTimeString()}`;
}

function renderRoster() {
  const agents = store.snapshot?.agents ?? [];
  const key = JSON.stringify(agents.map((a) => [a.card.agent_id, a.status, number(a.reputation)]));
  if (key === rosterKey) return;
  rosterKey = key;
  const held = document.activeElement?.dataset?.agent;
  $("roster").replaceChildren(...agents.map((a) => el("li", {},
    el("button", { type: "button", class: "row-button", "data-agent": a.card.agent_id, "aria-pressed": String(a.card.agent_id === selected) },
      el("span", {}, a.card.agent_id),
      a.status !== "active" && tag("bad", a.status),
      el("span", { class: "num" }, number(a.reputation, 0))))));
  if (held) $("roster").querySelector(`[data-agent="${CSS.escape(held)}"]`)?.focus();
}

function markRoster() {
  for (const button of $("roster").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.agent === selected));
  }
}

function renderAgent() {
  const agent = selected && findAgent(selected);
  $("agent-detail").hidden = !agent;
  $("agent-empty").hidden = Boolean(agent);
  if (!agent) return;
  const { card, lease } = agent;
  $("agent-name").textContent = card.agent_id;
  $("quarantine").disabled = agent.status === "quarantined";
  $("restore").disabled = agent.status === "active";
  // Rebuilt on every poll, so the open state of the card section has to be carried over.
  const cardOpen = $("agent-facts").querySelector("details")?.open;
  const identity = el("details", {},
    el("summary", {}, "Signed profile card ", tag(agent.signature_valid ? "good" : "bad", agent.signature_valid ? "Valid" : "Invalid")),
    el("p", { class: "fine" }, "Signed by the agent and countersigned by its owner."),
    facts([
      ["DID", el("code", {}, card.did)],
      ["Public key", el("code", {}, card.public_key)],
      ["Agent signature", el("code", {}, card.agent_signature)],
      ["Owner signature", el("code", {}, card.owner_signature)],
    ]));
  identity.open = Boolean(cardOpen);
  if (document.activeElement?.closest("#agent-facts details")) return;
  $("agent-facts").replaceChildren(
    el("p", { class: "fine" }, card.description),
    el("div", { class: "reputation" },
      el("span", { class: "figure" }, number(agent.reputation, 1)),
      el("span", { class: "fine" }, `reputation, ${number(agent.effective_reputation, 1)} with vouches`)),
    facts([
      ["Status", agent.status_reason ? `${agent.status}: ${agent.status_reason}` : agent.status],
      ["Owner", card.owner_id],
      ["Reliability", `${number(agent.reliability_rate * 100, 0)}%`],
      ["Review weight", number(agent.review_weight, 2)],
      ["Stake locked", `${number(agent.locked_bond)} across ${agent.open_contracts} open contract(s)`],
      ["Capabilities", card.capabilities.join(", ")],
      ["Permission", leaseText(lease)],
      ["Card asks for", scopeText(card.scope)],
      ["Allowed now", `${scopeText(agent.effective_scope)}${agent.scope_narrowed ? " (limited by a human)" : ""}`],
    ]),
    identity);
}

// Filled on selection and after a change only, so polling never overwrites what you are typing.
function fillScopeForm() {
  const agent = selected && findAgent(selected);
  if (!agent) return;
  const { card, effective_scope: scope } = agent;
  const legend = $("scope-tools").querySelector("legend");
  $("scope-tools").replaceChildren(legend, ...card.scope.allowed_tools.map((tool) => {
    const allowed = scope.allowed_tools.includes(tool);
    return el("label", { class: "check" },
      el("input", { type: "checkbox", value: tool, checked: allowed ? "" : null, disabled: allowed ? null : "" }), tool);
  }));
  $("scope-risk").value = scope.max_risk_tier;
  $("scope-rate").value = scope.rate_limit_per_minute;
}

async function control(action, body) {
  const id = encodeURIComponent(selected);
  await act(() => api(`/api/control/agents/${id}/${action}`, body));
  fillScopeForm();
}

function wireTabs() {
  for (const [index, name] of TABS.entries()) {
    $(`tab-${name}`).addEventListener("click", () => showTab(name));
    $(`tab-${name}`).addEventListener("keydown", (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      showTab(TABS[(index + step + TABS.length) % TABS.length], { focus: true });
    });
  }
}

export function mountInspector() {
  wireTabs();
  $("collapse").addEventListener("click", () => setCollapsed(!document.body.classList.contains("inspector-collapsed")));
  $("roster").addEventListener("click", (event) => {
    const button = event.target.closest("[data-agent]");
    if (button) emit("select", { agentId: button.dataset.agent });
  });
  $("agent-close").addEventListener("click", () => emit("select", { agentId: null }));
  $("quarantine").addEventListener("click", () => control("quarantine", { quarantined: true }));
  $("restore").addEventListener("click", () => control("quarantine", { quarantined: false }));
  $("scope-clear").addEventListener("click", () => control("scope", { clear: true }));
  $("scope-form").addEventListener("submit", (event) => {
    event.preventDefault();
    control("scope", {
      allowed_tools: [...$("scope-tools").querySelectorAll("input:checked")].map((input) => input.value),
      max_risk_tier: Number($("scope-risk").value),
      rate_limit_per_minute: Number($("scope-rate").value),
    });
  });
  on("select", ({ agentId }) => {
    const changed = agentId !== selected;
    selected = agentId;
    renderAgent();
    markRoster();
    if (!agentId) return;
    if (changed) fillScopeForm();
    showTab("agent");
  });
  on("snapshot", () => {
    renderRoster();
    renderAgent();
  });
  on("run-start", () => showTab("result"));
}
