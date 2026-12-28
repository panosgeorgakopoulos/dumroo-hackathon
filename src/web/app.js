// Mission Control. Agent-supplied text is untrusted: everything is written with
// textContent through el() and svg(), never as HTML.

/* ---------- State ---------- */

const LIVE_PACE_SECONDS = 1.5;
const FEED_LIMIT = 300;
const CHAIN_BLOCK_PX = 16; // one block plus its link
const REFRESH_DELAY_MS = 150;
const POLL_MS = 4000; // catches changes that write no ledger entry, such as tampering

const store = {
  snapshot: null,
  verification: null,
  entries: [], // ledger entries, oldest first
  hires: new Map(), // "requester>worker" -> [requester, worker]
  slashed: new Set(),
  order: [], // agent ids in graph order; only ever appended to
  openAgent: null,
  busy: false,
  refreshTimer: null,
};

const $ = (id) => document.getElementById(id);

/* ---------- DOM helpers ---------- */

function setAttributes(node, attributes) {
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined && value !== false) node.setAttribute(name, value);
  }
}

function append(node, children) {
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  setAttributes(node, attributes);
  return append(node, children);
}

function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  setAttributes(node, attributes);
  return append(node, children);
}

const number = (value, digits = 1) => Number(value ?? 0).toFixed(digits).replace(/\.0+$/, "");
const percent = (share) => `${number(share * 100, 0)}%`;
const clock = (seconds) => new Date(seconds * 1000).toLocaleTimeString();
const facts = (rows) => el("dl", { class: "facts" }, rows.map(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));

function table(headings, rows) {
  return el("table", {},
    el("thead", {}, el("tr", {}, headings.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell) => el("td", {}, cell))))));
}

/* ---------- API ---------- */

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Cannot reach the server. Check that it is still running.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || `The request failed (${response.status}).`);
  return data;
}

function notify(message) {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

// Runs a user action and reports a failure in the notice bar.
async function act(action) {
  notify("");
  try {
    await action();
  } catch (error) {
    notify(error.message);
  }
  await refresh();
}

async function refresh() {
  try {
    [store.snapshot, store.verification] = await Promise.all([api("/api/state"), api("/api/ledger/verify")]);
  } catch (error) {
    $("health").textContent = error.message;
    return;
  }
  renderTopBar();
  renderGraph();
  renderRunButtons();
  if (store.openAgent) renderDrawerFacts();
}

function scheduleRefresh() {
  clearTimeout(store.refreshTimer);
  store.refreshTimer = setTimeout(refresh, REFRESH_DELAY_MS);
}

/* ---------- Top bar ---------- */

function healthText({ agents, kill_switch_active: halted, running }) {
  if (halted) return "A human has stopped the network. No agent can act.";
  const out = agents.filter((a) => a.status !== "active").length;
  const summary = `${agents.length - out} of ${agents.length} agents active`;
  const quarantined = out ? `, ${out} blocked` : "";
  return running ? `${summary}${quarantined}. Running ${running}.` : `${summary}${quarantined}.`;
}

function renderTopBar() {
  const { snapshot, verification } = store;
  $("health").textContent = healthText(snapshot);

  const badge = $("ledger-badge");
  const where = verification.first_bad_seq === null ? "" : ` at entry ${verification.first_bad_seq}`;
  const text = verification.ok ? "Ledger verified" : `Ledger BROKEN${where}: ${verification.reason}`;
  if (badge.textContent !== text) badge.textContent = text;
  badge.className = `badge ${verification.ok ? "ok" : "broken"}`;
  $("ledger-count").textContent = `${verification.entries} entries`;
  $("ledger-head").textContent = verification.head_hash.slice(0, 12) || "none";
  renderChain();

  const halted = snapshot.kill_switch_active;
  $("kill-switch").setAttribute("aria-pressed", String(halted));
  $("kill-state").textContent = halted ? "All agents are stopped" : "Agents are running";
  $("kill-action").textContent = halted ? "Release the kill switch" : "Global kill switch: stop all agents";
}

// One block per ledger entry, each linked to the one before it by its hash.
function renderChain() {
  const badSeq = store.verification?.first_bad_seq;
  const fits = Math.max(Math.floor($("chain").clientWidth / CHAIN_BLOCK_PX), 1); // newest stay visible
  $("chain").replaceChildren(...store.entries.slice(-fits).map((entry) => {
    const category = entry.seq === badSeq ? "broken" : KINDS[entry.kind]?.[1] ?? "other";
    const label = `Entry ${entry.seq}, ${entry.kind.replaceAll("_", " ")}, hash ${entry.entry_hash.slice(0, 12)}`;
    return el("li", { class: category, title: label, "aria-label": label }, el("span"));
  }));
}

/* ---------- Trust graph ---------- */

function nodeState(agent) {
  const id = agent.card.agent_id;
  if (agent.status === "quarantined") return ["quarantined", store.slashed.has(id) ? "slashed, quarantined" : "quarantined"];
  if (agent.status === "revoked") return ["revoked", "lease revoked"];
  if (store.slashed.has(id)) return ["slashed", "slashed"];
  if (store.snapshot.vouches.some((v) => v.status === "active" && v.newcomer_id === id)) return ["vouched", "vouched"];
  return ["healthy", "healthy"];
}

function nodeShape(state) {
  if (state === "slashed") return svg("path", { class: "shape", d: "M0 -28 28 0 0 28 -28 0Z" });
  if (state === "quarantined") return svg("path", { class: "shape", d: "M-11 -25H11L25 -11V11L11 25H-11L-25 11V-11Z" });
  if (state === "revoked") return svg("rect", { class: "shape", x: -22, y: -22, width: 44, height: 44 });
  return svg("circle", { class: "shape", r: 23 });
}

// A point `distance` along the edge of a rectangle, clockwise from the top middle.
function alongRectangle({ left, top, width, height }, distance) {
  const perimeter = 2 * (width + height);
  let d = (distance + width / 2) % perimeter;
  if (d <= width) return { x: left + d, y: top };
  d -= width;
  if (d <= height) return { x: left + width, y: top + d };
  d -= height;
  if (d <= width) return { x: left + width - d, y: top + height };
  return { x: left, y: top + height - (d - width) };
}

// Agents sit evenly around the panel edge, leaving the middle free for links.
// Positions depend only on arrival order and panel size, so nothing jitters.
function layout(width, height) {
  const ids = store.snapshot.agents.map((a) => a.card.agent_id);
  store.order = store.order.filter((id) => ids.includes(id));
  store.order.push(...ids.filter((id) => !store.order.includes(id)));
  const count = store.order.length;
  const byCount = count <= 8 ? 1 : count <= 15 ? 0.82 : 0.7;
  const scale = width < 420 ? Math.min(byCount, 0.7) : byCount;
  const side = 68 * scale;
  const top = 36 * scale;
  const box = {
    left: side, top,
    width: Math.max(width - 2 * side, 100),
    height: Math.max(height - top - 70 * scale, 100),
  };
  const step = (2 * (box.width + box.height)) / count;
  const points = new Map(store.order.map((id, index) => [id, alongRectangle(box, index * step)]));
  return { points, scale };
}

function drawNode(agent, point, scale) {
  const id = agent.card.agent_id;
  const [state, label] = nodeState(agent);
  const circumference = 2 * Math.PI * 32;
  const filled = (circumference * agent.reputation) / 100;
  const description = `${id}: reputation ${number(agent.reputation)} of 100, ${label}`;
  const node = svg("g", {
    class: `node ${state}`, transform: `translate(${point.x} ${point.y}) scale(${scale})`,
    tabindex: 0, role: "button", "aria-label": `${description}. Open details.`, "data-agent": id,
  },
    svg("title", {}, description),
    svg("circle", { class: "hit", r: 38 }),
    svg("circle", { class: "track", r: 32 }),
    svg("circle", { class: "ring", r: 32, "stroke-dasharray": `${filled} ${circumference}`, transform: "rotate(-90)" }),
    nodeShape(state),
    state === "vouched" && svg("circle", { class: "halo", r: 18 }),
    svg("text", { class: "score", y: 6 }, number(agent.reputation, 0)),
    svg("text", { class: "name", y: 50 }, id),
    svg("text", { class: "status", y: 65 }, label));
  node.addEventListener("click", () => openDrawer(id));
  node.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openDrawer(id);
    }
  });
  return node;
}

function drawEdge({ points, scale }, from, to, kind, bend, description, label) {
  const a = points.get(from);
  const b = points.get(to);
  if (!a || !b) return null;
  const length = Math.hypot(b.x - a.x, b.y - a.y) || 1;
  const ux = (b.x - a.x) / length;
  const uy = (b.y - a.y) / length;
  const control = { x: (a.x + b.x) / 2 - uy * bend, y: (a.y + b.y) / 2 + ux * bend };
  const trim = (p, towards) => {
    const distance = Math.hypot(towards.x - p.x, towards.y - p.y) || 1;
    return { x: p.x + ((towards.x - p.x) / distance) * 38 * scale, y: p.y + ((towards.y - p.y) / distance) * 38 * scale };
  };
  const start = trim(a, control);
  const end = trim(b, control);
  return svg("g", {},
    svg("path", {
      class: `edge ${kind}`, d: `M${start.x} ${start.y} Q${control.x} ${control.y} ${end.x} ${end.y}`,
      "marker-end": "url(#arrow)",
    }, svg("title", {}, description)),
    label && svg("text", { class: "edge-label", x: (start.x + 2 * control.x + end.x) / 4, y: (start.y + 2 * control.y + end.y) / 4 }, label));
}

function drawEdges(placed) {
  const { review_edges: reviews, vouches } = store.snapshot;
  return [
    ...[...store.hires.values()].map(([from, to]) => drawEdge(placed, from, to, "hire", 10, `${from} hired ${to}`)),
    ...reviews.map((r) => drawEdge(placed, r.reviewer_id, r.target_id, r.nullified ? "review nullified" : "review", 26,
      `${r.reviewer_id} reviewed ${r.target_id} ${r.count} time(s)${r.nullified ? ", cancelled as a fake-review ring" : ""}`)),
    ...vouches.filter((v) => v.status === "active").map((v) => drawEdge(placed, v.voucher_id, v.newcomer_id, "vouch", -30,
      `${v.voucher_id} vouches for ${v.newcomer_id}, staking ${number(v.collateral)}`, `stake ${number(v.collateral)}`)),
  ];
}

function renderGraph() {
  if (!store.snapshot) return;
  const graph = $("graph");
  const width = Math.max(graph.clientWidth, 320);
  const height = Math.max(graph.clientHeight, 240);
  const focused = document.activeElement?.getAttribute("data-agent");
  const placed = layout(width, height);
  const agents = new Map(store.snapshot.agents.map((a) => [a.card.agent_id, a]));
  graph.setAttribute("viewBox", `0 0 ${width} ${height}`);
  graph.replaceChildren(
    svg("defs", {}, svg("marker", { id: "arrow", viewBox: "0 0 8 8", refX: 7, refY: 4, markerWidth: 7, markerHeight: 7, markerUnits: "userSpaceOnUse", orient: "auto" },
      svg("path", { d: "M0 0 8 4 0 8Z", fill: "context-stroke" }))),
    ...drawEdges(placed).filter(Boolean),
    ...store.order.map((id) => drawNode(agents.get(id), placed.points.get(id), placed.scale)));
  if (focused) graph.querySelector(`[data-agent="${CSS.escape(focused)}"]`)?.focus();
}

/* ---------- Live feed ---------- */

// kind -> [title, category, filter group, sentence]
const KINDS = {
  genesis: ["Joined", "trust", "trust", (e, p) => `${e.subject} joined with reputation ${number(p.reputation)}.`],
  owner_registered: ["Owner", "other", "security", (e) => `Owner ${e.subject} registered its signing key.`],
  agent_registered: ["Profile published", "other", "work", (e) => `${e.subject} published a signed profile, owned by ${e.actor}.`],
  lease_issued: ["Permission granted", "other", "security", (e) => `${e.subject} received a time-limited permission to act.`],
  lease_revoked: ["Permission revoked", "security", "security", (e, p) => `${e.actor} revoked ${e.subject}: ${p.reason}.`],
  discovery: ["Who got hired", "work", "discovery", (e, p) => `${e.actor} looked for help with ${String(p.topic).replaceAll("_", " ")} and chose ${e.subject}.`],
  contract_opened: ["Hired", "work", "work", (e, p) => `${e.actor} hired ${e.subject} (${String(p.task_type).replaceAll("_", " ")}), stake ${number(p.bond)}.`],
  bond_locked: ["Stake locked", "trust", "trust", (e, p) => `${e.subject} put ${number(p.amount)} reputation at risk.`],
  bond_released: ["Stake returned", "trust", "trust", (e, p) => `${e.subject} got its ${number(p.amount)} stake back.`],
  work_submitted: ["Work delivered", "work", "work", (e) => `${e.actor} delivered its work.`],
  verifier_assigned: ["Checker assigned", "work", "work", (e, p) => `${p.verifier_id} will check ${e.subject}'s work.`],
  verification: ["Checked", "work", "work", (e, p) => `${e.actor} checked ${e.subject}'s work: ${verdictText(p.receipt)}.`],
  fraud_proof: ["Fraud proven", "security", "security", (e, p) => `${p.accused_id} delivered bad work. ${p.reason} The network replayed the evidence.`],
  settled: ["Settled", "work", "work", (e, p) => `Contract with ${e.subject} closed: ${p.verdict}${p.verifier_qualified ? "" : " (checker not qualified, so no reward)"}.`],
  reputation: ["Reputation", "trust", "trust", (e, p) => `${e.subject} went from ${number(p.before, 2)} to ${number(p.after, 2)}: ${p.reason}.`],
  review: ["Review", "trust", "trust", (e, p) => `${e.actor} gave ${e.subject} ${p.stars} of 5 stars. Weight ${number(p.weight, 2)}, effect ${number(p.applied_delta, 2)}.`],
  vouch: ["Vouch", "trust", "trust", (e, p) => p.status === "burned"
    ? `${e.subject}'s vouch was forfeited.`
    : `${p.voucher_id} vouched for ${p.newcomer_id}, staking ${number(p.collateral)}.`],
  slash: ["Slashed", "security", "trust", (e, p) => `${e.subject} lost ${number(p.amount)} reputation${p.reason ? `: ${p.reason}` : " for vouching for a cheat"}.`],
  sybil_flagged: ["Fake-review ring", "security", "security", (e, p) => `Caught a ring reviewing itself: ${(p.members ?? []).join(", ")}.`],
  security_rejected: ["Rejected", "security", "security", (e, p) => `Refused a message claiming to be from ${p.claimed_sender}: ${p.reason} (${p.error}).`],
  failover: ["Failover", "security", "work", (e, p) => `Replacing ${e.subject}, which ${p.reason}.`],
  kill_switch: ["Kill switch", "security", "security", (e, p) => p.active ? `${e.actor} stopped all agents: ${p.reason}.` : `${e.actor} released the kill switch.`],
  quarantine: ["Quarantined", "security", "security", (e, p) => `${e.actor} quarantined ${e.subject}: ${p.reason}.`],
  restore: ["Restored", "security", "security", (e) => `${e.actor} restored ${e.subject}.`],
  scope_changed: ["Limits changed", "security", "security", (e, p) => `${e.actor} ${p.override === "cleared" ? "cleared the limits on" : "limited"} ${e.subject}.`],
  post: ["Post", "other", "posts", (e) => `${e.actor} posted`],
  workflow: ["Workflow", "work", "work", (e, p) => `Work with ${e.subject} ${p.event}: ${p.reason ?? ""}.`],
  attack_report: ["Attack report", "security", "security", (e, p) => `Attack "${e.subject}" ${p.defended ? "was blocked" : "was NOT blocked"}.`],
};

function verdictText(receipt) {
  if (!receipt) return "no receipt";
  if (receipt.safety_violations.length) return "rejected, unsafe code that was never run";
  const passed = receipt.test_results.filter((r) => r.passed).length;
  const outcome = receipt.verdict === "PASS" ? "passed" : "failed";
  return `${outcome}, ${passed} of ${receipt.test_results.length} tests`;
}

// Score bars for a discovery decision: one hue, because it is one measure.
function scorecard(candidates, chosenId) {
  return candidates.map((c) => {
    const chosen = c.agent_id === chosenId;
    const state = chosen ? "hired" : c.eligible ? number(c.composite, 3) : "not eligible";
    return el("div", { class: `candidate${c.eligible ? "" : " excluded"}` },
      el("div", { class: "candidate-head" },
        el("strong", {}, c.agent_id),
        el("span", {}, chosen ? `hired, ${number(c.composite, 3)}` : state)),
      c.eligible && el("div", {}, `Skills ${percent(c.capability_fit)}, trust ${number(c.effective_reputation, 0)} of 100, track record ${percent(c.reliability_rate)}, room to stake ${percent(c.bond_capacity)}`),
      c.eligible
        ? svg("svg", { class: "bar", viewBox: "0 0 100 8", preserveAspectRatio: "none", role: "img", "aria-label": `score ${number(c.composite, 3)} out of 1` },
          svg("rect", { class: "track", width: 100, height: 8 }),
          svg("rect", { class: "fill", width: c.composite * 100, height: 8 }))
        : el("div", {}, c.exclusion_reasons.map((reason) => el("div", {}, reason.replace(/^[A-Z_]+: /, "")))));
  });
}

function feedItem(entry) {
  const [title, category, group, sentence] = KINDS[entry.kind] ?? [entry.kind, "other", "work", () => entry.subject];
  const payload = entry.payload;
  return el("li", { class: `event ${category}`, "data-group": group },
    el("div", { class: "event-head" }, el("strong", {}, title), el("time", {}, clock(entry.timestamp))),
    el("p", {}, sentence(entry, payload)),
    entry.kind === "post" && el("blockquote", {}, payload.text),
    entry.kind === "discovery" && el("details", {},
      el("summary", {}, "Why this agent?"),
      scorecard(payload.candidates, entry.subject),
      el("p", { class: "hint" }, "Score out of 1, combining skills, trust, track record and room to stake.")),
    el("details", {},
      el("summary", {}, `Entry ${entry.seq} hashes`),
      facts([["this", el("code", {}, entry.entry_hash)], ["previous", el("code", {}, entry.prev_hash)]])));
}

function applyFilter() {
  const wanted = $("feed-filter").value;
  let shown = 0;
  for (const item of $("feed").children) {
    item.hidden = wanted !== "all" && item.dataset.group !== wanted;
    shown += item.hidden ? 0 : 1;
  }
  $("feed-empty").hidden = shown > 0;
}

function track(entry) {
  if (entry.kind === "contract_opened") store.hires.set(`${entry.actor}>${entry.subject}`, [entry.actor, entry.subject]);
  if (entry.kind === "verifier_assigned") {
    const verifier = entry.payload.verifier_id;
    store.hires.set(`${entry.actor}>${verifier}`, [entry.actor, verifier]);
  }
  if (entry.kind === "slash") store.slashed.add(entry.subject);
  if (entry.kind === "restore") store.slashed.delete(entry.subject);
}

function receive(entry) {
  if (entry.seq <= (store.entries.at(-1)?.seq ?? 0)) return;
  store.entries.push(entry);
  if (store.entries.length > FEED_LIMIT) store.entries.shift();
  track(entry);
  $("feed").prepend(feedItem(entry));
  while ($("feed").children.length > FEED_LIMIT) $("feed").lastElementChild.remove();
  applyFilter();
  scheduleRefresh();
}

function clearHistory() {
  store.entries = [];
  store.hires.clear();
  store.slashed.clear();
  store.order = [];
  $("feed").replaceChildren();
  applyFilter();
  closeDrawer();
  scheduleRefresh();
}

function connect() {
  const source = new EventSource("/api/events");
  source.onmessage = (message) => receive(JSON.parse(message.data));
  source.addEventListener("reset", clearHistory);
  source.onerror = scheduleRefresh;
}

/* ---------- Outcome panel ---------- */

function summary(tone, title, ...details) {
  return el("div", { class: `summary ${tone}` }, el("h3", {}, title), details.map((d) => el("p", {}, d)));
}

function showResult(...content) {
  showTab("result");
  $("result").replaceChildren(...content.flat(Infinity).filter(Boolean));
  $("result").scrollTop = 0;
}

function workflowView(result) {
  const halted = result.halted && !result.success;
  const head = result.success
    ? summary("good", "Lesson delivered and verified", result.message)
    : summary(halted ? "amber" : "bad", halted ? "Stopped by a human before delivery" : "Not delivered",
      result.message, halted ? "Stakes were returned and nobody was penalised." : "");
  const changes = [...result.settlements.flatMap((s) => s.changes), ...result.reviews.map((r) => r.change)];
  return [
    head,
    el("h3", {}, "What happened"),
    el("ol", { class: "steps" }, result.lineage.map((step) => el("li", {}, step))),
    result.receipts.map((r) => el("p", {}, `${r.auditor_id}: ${verdictText(r)}. Isolation: ${r.isolation_layers.join(", ") || "none"}.`)),
    changes.length > 0 && table(["Agent", "Before", "After", "Why"],
      changes.map((c) => [c.agent_id, number(c.before, 2), number(c.after, 2), c.reason])),
    result.decisions.map((d) => el("details", {},
      el("summary", {}, `Why ${d.chosen_agent_id ?? "nobody"}? (${d.spec.task_type.replaceAll("_", " ")})`),
      scorecard(d.candidates, d.chosen_agent_id))),
  ];
}

function attackHeadline(report) {
  const blocked = report.vectors.filter((v) => v.blocked).length;
  const total = report.vectors.length;
  if (report.defended) return summary("good", `Blocked: ${blocked} of ${total} attempts stopped`, report.network_response);
  const known = report.attack === "residual-risk";
  return summary(known ? "amber" : "bad",
    known ? "NOT defended: this attack gets through" : `NOT defended: ${total - blocked} of ${total} attempts got through`,
    report.network_response,
    report.mitigation ? `Mitigation: ${report.mitigation}` : "");
}

function attackView(report) {
  const open = report.attack === "residual-risk" ? "amber" : "bad";
  return [
    attackHeadline(report),
    el("p", {}, `Attacker ${report.attacker_id}. ${report.attempted}`),
    report.vectors.map((v) => el("div", { class: "vector" },
      el("h4", {}, el("span", { class: `tag ${v.blocked ? "good" : open}` }, v.blocked ? "Blocked" : "Not blocked"), v.name),
      facts([["Attempted", v.attempted], ["Network response", v.network_response], ["Outcome code", v.observed]]))),
    report.evidence.lineage && [el("h3", {}, "How it unfolded"), el("ol", { class: "steps" }, report.evidence.lineage.map((step) => el("li", {}, step)))],
    table(["Reputation", "Before", "After"], Object.entries(report.reputation_before).map(([id, before]) =>
      [id, number(before, 2), number(report.reputation_after[id], 2)])),
    el("p", { class: "hint" }, "Evidence hash ", el("code", {}, report.evidence_hash)),
  ];
}

/* ---------- Delivered lesson (a small, safe Markdown subset) ---------- */

function inline(text) {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/).map((part, index) => {
    if (index % 2 === 0) return part; // odd entries are the matched markers
    if (part.startsWith("`")) return el("code", {}, part.slice(1, -1));
    if (part.startsWith("**")) return el("strong", {}, part.slice(2, -2));
    return el("em", {}, inline(part.slice(1, -1)));
  });
}

function pipeTable(lines) {
  const [head, ...rows] = lines
    .filter((line) => !/^[|\s:-]+$/.test(line)) // drop the |---| divider
    .map((line) => line.replace(/^\||\|\s*$/g, "").split("|").map((cell) => inline(cell.trim())));
  return table(head, rows);
}

// Fenced code, headings, lists, tables and paragraphs. Everything else is plain text.
function markdown(source) {
  const blocks = [];
  let open = null; // the paragraph or list still collecting lines
  const close = () => {
    if (open?.tag === "p") blocks.push(el("p", {}, inline(open.lines.join(" "))));
    else if (open?.tag === "table") blocks.push(pipeTable(open.lines));
    else if (open) blocks.push(el(open.tag, {}, open.lines.map((line) => el("li", {}, inline(line)))));
    else return;
    open = null;
  };
  let code = null;
  for (const line of source.split("\n")) {
    if (line.startsWith("```")) {
      close();
      if (code) blocks.push(el("pre", {}, code.join("\n")));
      code = code ? null : [];
      continue;
    }
    if (code) {
      code.push(line);
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    const item = line.match(/^\s*(?:([-*])|\d+\.)\s+(.*)$/);
    if (line.startsWith("|")) {
      if (open?.tag !== "table") {
        close();
        open = { tag: "table", lines: [] };
      }
      open.lines.push(line);
    } else if (heading) {
      close();
      blocks.push(el(heading[1].length < 3 ? "h3" : "h4", {}, inline(heading[2])));
    } else if (item) {
      const tag = item[1] ? "ul" : "ol";
      if (open?.tag !== tag) {
        close();
        open = { tag, lines: [] };
      }
      open.lines.push(item[2]);
    } else if (!line.trim()) {
      close();
    } else if ((open?.tag === "ul" || open?.tag === "ol") && /^\s/.test(line)) {
      open.lines[open.lines.length - 1] += ` ${line.trim()}`;
    } else {
      if (open?.tag !== "p") {
        close();
        open = { tag: "p", lines: [] };
      }
      open.lines.push(line.trim());
    }
  }
  close();
  if (code) blocks.push(el("pre", {}, code.join("\n")));
  return blocks;
}

function showLesson(artifact) {
  $("lesson").replaceChildren(
    el("p", { class: "hint" }, `Written by ${artifact.author_id}. Content hash `, el("code", {}, artifact.artifact_hash)),
    ...markdown(artifact.lesson_markdown),
    el("h3", {}, "Reference code"),
    el("pre", {}, artifact.reference_code),
    el("h3", {}, "Exercises"),
    el("ol", {}, artifact.exercises.map((text) => el("li", {}, inline(text)))));
}

function showTab(name) {
  for (const tab of ["result", "lesson"]) {
    $(tab).hidden = tab !== name;
    $(`tab-${tab}`).setAttribute("aria-pressed", String(tab === name));
  }
}

/* ---------- Scenarios ---------- */

function renderRunButtons() {
  const running = store.busy || Boolean(store.snapshot?.running);
  const stopped = Boolean(store.snapshot?.kill_switch_active);
  for (const button of document.querySelectorAll("[data-run], #reset")) {
    // Teamwork stays available while stopped, to show that agents really cannot act.
    const isAttack = button.dataset.run && button.dataset.run !== "teamwork";
    button.disabled = running || (stopped && Boolean(isAttack));
  }
}

async function runScenario(name) {
  const teamwork = name === "teamwork";
  store.busy = true;
  renderRunButtons();
  showResult(summary("", `Running ${name.replaceAll("-", " ")}`,
    teamwork ? "Follow the live feed. The kill switch works at any moment." : "Sending hostile messages to the network."));
  await act(async () => {
    try {
      if (teamwork) {
        const result = await api("/api/run/teamwork", {
          topic: $("topic").value,
          pace_seconds: $("pace").checked ? LIVE_PACE_SECONDS : 0,
        });
        showResult(workflowView(result));
        if (result.artifact) showLesson(result.artifact);
      } else {
        showResult(attackView(await api(`/api/run/attack/${name}`, {})));
      }
    } catch (error) {
      showResult(summary("bad", "The scenario did not run", error.message));
      throw error;
    } finally {
      store.busy = false;
    }
  });
}

async function resetNetwork() {
  await act(async () => {
    await api("/api/reset", {});
    showResult(el("p", { class: "empty" }, "Fresh network. Run a scenario to begin."));
    $("lesson").replaceChildren(el("p", { class: "empty" }, "No lesson yet. Run teamwork and the delivered lesson appears here."));
  });
}

/* ---------- Agent drawer ---------- */

const findAgent = (id) => store.snapshot?.agents.find((a) => a.card.agent_id === id);
const scopeText = (scope) => [
  scope.allowed_tools.join(", ") || "no tools",
  `risk level ${scope.max_risk_tier}`,
  `${scope.rate_limit_per_minute} messages a minute`,
].join("; ");

function renderDrawerFacts() {
  const agent = findAgent(store.openAgent);
  if (!agent) return closeDrawer();
  const { card, lease } = agent;
  $("drawer-title").textContent = card.agent_id;
  $("quarantine").disabled = agent.status === "quarantined";
  $("restore").disabled = agent.status === "active";
  const content = [
    el("p", {}, card.description),
    facts([
      ["Owner", card.owner_id],
      ["Status", agent.status_reason ? `${agent.status}: ${agent.status_reason}` : agent.status],
      ["Reputation", `${number(agent.reputation, 2)} (with vouches ${number(agent.effective_reputation, 2)})`],
      ["Reliability", `${number(agent.reliability_rate * 100, 0)}%`],
      ["Review weight", number(agent.review_weight, 2)],
      ["Stake locked", `${number(agent.locked_bond)} across ${agent.open_contracts} open contract(s)`],
      ["Capabilities", card.capabilities.join(", ")],
      ["Lease", lease ? `active until ${new Date(lease.expires_at * 1000).toLocaleString()}` : "none, cannot act"],
      ["Card asks for", scopeText(card.scope)],
      ["Allowed now", `${scopeText(agent.effective_scope)}${agent.scope_narrowed ? " (limited by a human)" : ""}`],
    ]),
    el("h3", {}, "Signed profile card"),
    el("p", {}, el("span", { class: `tag ${agent.signature_valid ? "good" : "bad"}` }, agent.signature_valid ? "Valid" : "INVALID"),
      "Signed by the agent and countersigned by its owner."),
    facts([
      ["DID", el("code", {}, card.did)],
      ["Public key", el("code", {}, card.public_key)],
      ["Agent signature", el("code", {}, card.agent_signature)],
      ["Owner signature", el("code", {}, card.owner_signature)],
    ]),
  ];
  $("drawer-facts").replaceChildren(...content);
}

// Filled on open and after a change only, so polling never overwrites what you are typing.
function fillScopeForm() {
  const agent = findAgent(store.openAgent);
  if (!agent) return;
  const { card, effective_scope: scope } = agent;
  const legend = $("scope-tools").querySelector("legend");
  $("scope-tools").replaceChildren(legend, ...card.scope.allowed_tools.map((tool) => {
    const allowed = scope.allowed_tools.includes(tool);
    return el("label", { class: "check" },
      el("input", { type: "checkbox", name: "tool", value: tool, checked: allowed, disabled: !allowed }), tool);
  }));
  $("scope-risk").value = scope.max_risk_tier;
  $("scope-rate").value = scope.rate_limit_per_minute;
}

function openDrawer(agentId) {
  store.openAgent = agentId;
  $("drawer").hidden = false;
  renderDrawerFacts();
  fillScopeForm();
  $("drawer").scrollTop = 0;
  $("drawer-close").focus();
}

function closeDrawer() {
  if (!store.openAgent) return;
  const id = store.openAgent;
  store.openAgent = null;
  $("drawer").hidden = true;
  $("graph").querySelector(`[data-agent="${CSS.escape(id)}"]`)?.focus();
}

async function control(action, body) {
  const id = encodeURIComponent(store.openAgent);
  await act(() => api(`/api/control/agents/${id}/${action}`, body));
  fillScopeForm();
}

function applyScope(event) {
  event.preventDefault();
  const tools = [...$("scope-tools").querySelectorAll("input:checked")].map((input) => input.value);
  control("scope", {
    allowed_tools: tools,
    max_risk_tier: Number($("scope-risk").value),
    rate_limit_per_minute: Number($("scope-rate").value),
  });
}

/* ---------- Wiring ---------- */

function toggleKillSwitch() {
  const active = !store.snapshot?.kill_switch_active;
  act(() => api("/api/control/kill-switch", { active }));
}

async function loadTopics() {
  const topics = await api("/api/topics");
  $("topic").replaceChildren(...topics.map((topic) => el("option", { value: topic }, topic.replace(/[_-]/g, " "))));
}

function wire() {
  $("kill-switch").addEventListener("click", toggleKillSwitch);
  for (const button of document.querySelectorAll("[data-run]")) {
    button.addEventListener("click", () => runScenario(button.dataset.run));
  }
  $("reset").addEventListener("click", resetNetwork);
  $("feed-filter").addEventListener("change", applyFilter);
  $("tab-result").addEventListener("click", () => showTab("result"));
  $("tab-lesson").addEventListener("click", () => showTab("lesson"));
  $("drawer-close").addEventListener("click", closeDrawer);
  $("quarantine").addEventListener("click", () => control("quarantine", { quarantined: true }));
  $("restore").addEventListener("click", () => control("quarantine", { quarantined: false }));
  $("scope-form").addEventListener("submit", applyScope);
  $("scope-clear").addEventListener("click", () => control("scope", { clear: true }));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeDrawer();
  });
  new ResizeObserver(renderGraph).observe($("graph"));
}

wire();
applyFilter();
act(loadTopics);
connect();
setInterval(refresh, POLL_MS);
