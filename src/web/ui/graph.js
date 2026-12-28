// Trust graph: who hired, reviewed and vouched for whom. Every state has its own shape
// and word, so nothing depends on colour alone. Nodes persist between updates.

import { emit, on } from "../core/bus.js";
import { el, svg, number } from "../core/dom.js";
import { followLedger } from "../core/replay.js";

const CHAR_PX = 6.1; // average glyph width of the label face at 11.5px
const LINE_PX = 13;
const RIPPLE_MS = 700;
const MIN_GAP = 56; // closer than this along a ring and we add another
const RINGS = [[1], [1, 0.58], [1, 0.7, 0.42], [1, 0.76, 0.53, 0.3]];

const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// Points evenly spaced by arc length along a rounded rectangle (superellipse).
function ring(cx, cy, rx, ry, count, offset = 0) {
  const samples = [];
  let length = 0;
  for (let i = 0; i <= 720; i += 1) {
    const angle = (i / 720) * 2 * Math.PI - Math.PI / 2;
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    const point = { x: cx + rx * Math.sign(c) * Math.abs(c) ** 0.7, y: cy + ry * Math.sign(s) * Math.abs(s) ** 0.7 };
    if (i) length += Math.hypot(point.x - samples[i - 1].x, point.y - samples[i - 1].y);
    samples.push({ ...point, at: length });
  }
  let next = 0;
  const points = [];
  for (let i = 0; i < count; i += 1) {
    const target = (((i + offset) / count) % 1) * length;
    if (i === 0 || target < samples[next].at) next = 0;
    while (samples[next].at < target) next += 1;
    points.push(samples[next]);
  }
  return { points, length };
}

function arrange(ids, width, height) {
  const cx = width / 2;
  const cy = height / 2;
  const rx = Math.max(width / 2 - Math.min(72, width * 0.12), 40);
  const ry = Math.max(height / 2 - 52, 40);
  // Add inner rings until neighbours stop crowding each other.
  for (const scales of RINGS) {
    const total = scales.reduce((sum, k) => sum + k, 0);
    let left = ids.length;
    const bands = scales.map((k, i) => {
      const count = i === scales.length - 1 ? left : Math.min(left, Math.ceil((ids.length * k) / total));
      left -= count;
      return { count, ...ring(cx, cy, rx * k, ry * k, count, i ? i * 0.37 : ids.length % 2 ? 0 : 0.5) };
    });
    const gap = Math.min(...bands.filter((b) => b.count > 1).map((b) => b.length / b.count), Math.max(rx, ry));
    if (gap < MIN_GAP && scales !== RINGS.at(-1)) continue;
    const points = bands.flatMap((b) => b.points);
    const apart = scales.length > 1 ? Math.min(rx, ry) * (scales[0] - scales[1]) : gap;
    return { places: new Map(ids.map((id, i) => [id, points[i]])), gap: Math.min(gap, apart), cx, cy };
  }
  return { places: new Map(), gap: MIN_GAP, cx, cy };
}

const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

// Greedy: try below, above, right, left. A label with no free spot shows on focus instead.
function placeLabels(nodes, width, height) {
  const taken = nodes.map((n) => ({ x: n.x - n.r, y: n.y - n.r, w: 2 * n.r, h: 2 * n.r }));
  for (const node of nodes) {
    const w = Math.max(node.name.length, node.word.length) * CHAR_PX + 4;
    const h = node.word ? LINE_PX * 2 : LINE_PX;
    const spots = [
      { x: node.x - w / 2, y: node.y + node.r + 6 },
      { x: node.x - w / 2, y: node.y - node.r - 6 - h },
      { x: node.x + node.r + 8, y: node.y - h / 2 },
      { x: node.x - node.r - 8 - w, y: node.y - h / 2 },
    ];
    const box = spots.map((s) => ({ ...s, w, h })).find((b) => b.x >= 0 && b.y >= 0
      && b.x + b.w <= width && b.y + b.h <= height && !taken.some((t) => overlaps(b, t)));
    if (box) taken.push(box);
    const at = box ?? { x: Math.max(0, Math.min(spots[0].x, width - w)), y: spots[0].y, w, h };
    node.label = { x: at.x + w / 2 - node.x, y: at.y + 10 - node.y, hidden: !box };
  }
}

function stateOf(agent) {
  if (agent.status === "quarantined") return ["quarantined", agent.slashed ? "slashed, held" : "quarantined"];
  if (agent.status === "revoked") return ["revoked", "revoked"];
  if (agent.flagged) return ["flagged", "fake ring"];
  if (agent.slashed) return ["slashed", "slashed"];
  if (agent.vouched) return ["vouched", "vouched"];
  return ["healthy", ""];
}

function outline(state, r) {
  if (state === "slashed") return `M0 ${-r * 1.18}L${r * 1.18} 0 0 ${r * 1.18} ${-r * 1.18} 0Z`;
  if (state === "quarantined") {
    const a = r * 0.45;
    return `M${-a} ${-r}H${a}L${r} ${-a}V${a}L${a} ${r}H${-a}L${-r} ${a}V${-a}Z`;
  }
  if (state === "revoked") return `M${-r * 0.9} ${-r * 0.9}h${r * 1.8}v${r * 1.8}h${-r * 1.8}Z`;
  if (state === "flagged") return `M0 ${-r * 1.15}L${r * 1.1} ${r * 0.8}H${-r * 1.1}Z`;
  return `M0 ${-r}A${r} ${r} 0 1 1 0 ${r}A${r} ${r} 0 1 1 0 ${-r}Z`;
}

const arc = (r, share) => {
  const angle = Math.min(share, 0.9999) * 2 * Math.PI - Math.PI / 2;
  return share <= 0 ? "" : `M0 ${-r}A${r} ${r} 0 ${share > 0.5 ? 1 : 0} 1 ${r * Math.cos(angle)} ${r * Math.sin(angle)}`;
};

const EDGE_PULL = { hire: 0.12, review: 0.34, vouch: 0.55, cancelled: 0.34 };

function curve(a, b, centre, kind) {
  const pull = EDGE_PULL[kind];
  const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  const length = Math.hypot(b.x - a.x, b.y - a.y) || 1;
  // the sideways nudge keeps A to B and B to A apart
  const control = {
    x: mid.x + (centre.cx - mid.x) * pull - ((b.y - a.y) / length) * 10,
    y: mid.y + (centre.cy - mid.y) * pull + ((b.x - a.x) / length) * 10,
  };
  const trim = (p) => {
    const d = Math.hypot(control.x - p.x, control.y - p.y) || 1;
    return { x: p.x + ((control.x - p.x) / d) * (p.r + 5), y: p.y + ((control.y - p.y) / d) * (p.r + 5) };
  };
  const s = trim(a);
  const e = trim(b);
  const head = Math.atan2(e.y - control.y, e.x - control.x);
  const wing = (turn) => `${e.x - 7 * Math.cos(head + turn)} ${e.y - 7 * Math.sin(head + turn)}`;
  const middle = { x: (s.x + 2 * control.x + e.x) / 4, y: (s.y + 2 * control.y + e.y) / 4 };
  const along = Math.atan2(e.y - s.y, e.x - s.x);
  const cut = (shift) => {
    const x = middle.x + Math.cos(along) * shift;
    const y = middle.y + Math.sin(along) * shift;
    const dx = Math.cos(along + 1.1) * 4.5;
    const dy = Math.sin(along + 1.1) * 4.5;
    return `M${x - dx} ${y - dy}L${x + dx} ${y + dy}`;
  };
  return {
    line: `M${s.x} ${s.y}Q${control.x} ${control.y} ${e.x} ${e.y}`,
    head: `M${wing(0.45)}L${e.x} ${e.y}L${wing(-0.45)}`,
    cut: kind === "cancelled" ? cut(-2) + cut(2) : "",
    middle,
  };
}

export function mountGraph(host) {
  const edgeLayer = svg("g", { class: "g-edges" });
  const effectLayer = svg("g", { class: "g-effects", "aria-hidden": "true" });
  const nodeLayer = svg("g", { class: "g-nodes" });
  const picture = svg("svg", { class: "trust-graph", role: "group", "aria-label": "Trust graph of agents" }, edgeLayer, nodeLayer, effectLayer);
  const legend = el("ul", { class: "g-legend" },
    [["hire", "Hired"], ["review", "Reviewed"], ["vouch", "Vouches for"], ["cancelled", "Cancelled review"]].map(([k, t]) =>
      el("li", {}, svg("svg", { viewBox: "0 0 26 8", "aria-hidden": "true" },
        svg("path", { class: `edge ${k}`, d: k === "cancelled" ? "M1 4H25M10 7L14 1M14 7L18 1" : "M1 4H25" })), t)));
  const note = el("p", { class: "g-empty" }, "No agents yet. Run a scenario to see who trusts whom.");
  host.classList.add("graph");
  host.replaceChildren(picture, note, legend);

  const nodes = new Map(); // id -> DOM parts
  let snapshot = null;
  let past = null; // replay state while travelling
  let ledger = null;
  let before = null; // slashed ids at the previous render, for ripples
  let order = [];
  let selected = null;

  function current() {
    const head = ledger?.head();
    if (past) {
      return {
        agents: [...past.agents].map(([id, a]) => ({ id, ...a, vouched: a.vouchedBy.length > 0, flagged: past.flagged.has(id) })),
        hires: past.hires, reviews: past.reviews, vouches: past.vouches,
      };
    }
    if (!snapshot) return null;
    const vouched = new Set(snapshot.vouches.filter((v) => v.status === "active").map((v) => v.newcomer_id));
    return {
      agents: snapshot.agents.map((a) => {
        const id = a.card.agent_id;
        return { id, reputation: a.reputation, status: a.status, vouched: vouched.has(id),
          slashed: head?.agents.get(id)?.slashed ?? false, flagged: head?.flagged.has(id) ?? false };
      }),
      hires: head?.hires ?? [], reviews: snapshot.review_edges, vouches: snapshot.vouches,
    };
  }

  // Arrival order, with ring members pulled together at the first one's place.
  function reorder(agents) {
    const ids = new Set(agents.map((a) => a.id));
    order = order.filter((id) => ids.has(id));
    order.push(...[...ids].filter((id) => !order.includes(id)));
    const flagged = new Set(agents.filter((a) => a.flagged).map((a) => a.id));
    if (!flagged.size) return order;
    const first = order.findIndex((id) => flagged.has(id));
    const rest = order.filter((id) => !flagged.has(id));
    rest.splice(first, 0, ...order.filter((id) => flagged.has(id)));
    return rest;
  }

  function nodeFor(id) {
    let node = nodes.get(id);
    if (node) return node;
    const parts = {
      title: svg("title"),
      track: svg("circle", { class: "track" }),
      arc: svg("path", { class: "arc" }),
      shape: svg("path", { class: "shape" }),
      score: svg("text", { class: "score", y: 4 }),
      name: svg("text", { class: "name" }, id),
      word: svg("text", { class: "word" }),
    };
    const group = svg("g", { tabindex: 0, role: "button", "data-agent": id },
      parts.title, parts.track, parts.arc, parts.shape, parts.score, parts.name, parts.word);
    group.addEventListener("click", () => emit("select", { agentId: id }));
    group.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      emit("select", { agentId: id });
    });
    group.addEventListener("pointerenter", () => focusOn(id));
    group.addEventListener("pointerleave", () => focusOn(selected));
    group.addEventListener("focus", () => focusOn(id));
    group.addEventListener("blur", () => focusOn(selected));
    nodeLayer.append(group);
    node = { group, ...parts };
    nodes.set(id, node);
    return node;
  }

  function focusOn(id) {
    picture.classList.toggle("focused", Boolean(id));
    for (const edge of edgeLayer.children) {
      edge.classList.toggle("near", edge.dataset.from === id || edge.dataset.to === id);
    }
    for (const [other, node] of nodes) node.group.classList.toggle("chosen", other === selected);
  }

  function ripple(at, delay) {
    const circle = svg("circle", { class: "ripple", cx: at.x, cy: at.y, r: at.r });
    effectLayer.append(circle);
    const animation = circle.animate(
      [{ transform: "scale(1)", opacity: 0.9 }, { transform: "scale(2.6)", opacity: 0 }],
      { duration: RIPPLE_MS, delay, easing: "ease-out", fill: "both" });
    circle.style.transformOrigin = `${at.x}px ${at.y}px`;
    animation.onfinish = () => circle.remove();
  }

  function travel(path, delay) {
    const probe = svg("path", { d: path, class: "probe" });
    const dot = svg("circle", { class: "pulse-dot", r: 4 });
    effectLayer.append(probe);
    const length = probe.getTotalLength();
    const start = performance.now() + delay;
    const frame = (now) => {
      const t = (now - start) / RIPPLE_MS;
      if (t >= 1) {
        dot.remove();
        probe.remove();
        return;
      }
      if (t >= 0) {
        if (!dot.isConnected) effectLayer.append(dot);
        const point = probe.getPointAtLength(length * (1 - (1 - t) ** 2));
        dot.setAttribute("cx", point.x);
        dot.setAttribute("cy", point.y);
      }
      requestAnimationFrame(frame);
    };
    requestAnimationFrame(frame);
  }

  function render() {
    const data = current();
    const width = picture.clientWidth;
    const height = picture.clientHeight;
    note.hidden = Boolean(data?.agents.length);
    if (!data || !width || !height) return;
    picture.setAttribute("viewBox", `0 0 ${width} ${height}`);
    picture.classList.toggle("crowded", data.agents.length > 40);
    const byId = new Map(data.agents.map((a) => [a.id, a]));
    const ids = reorder(data.agents);
    const layout = arrange(ids, width, height);
    const base = Math.max(6, Math.min(26, layout.gap * 0.28));

    const placed = ids.map((id) => {
      const agent = byId.get(id);
      const [state, word] = stateOf(agent);
      const point = layout.places.get(id);
      return { id, agent, state, word, name: id, x: point.x, y: point.y,
        r: base * (0.72 + 0.28 * Math.min(agent.reputation, 100) / 100) };
    });
    placeLabels(placed, width, height);
    const at = new Map(placed.map((n) => [n.id, n]));

    for (const [id, node] of nodes) {
      if (at.has(id)) continue;
      node.group.remove();
      nodes.delete(id);
    }
    for (const item of placed) {
      const node = nodeFor(item.id);
      const { r, agent, state, word } = item;
      const description = `${item.id}: reputation ${number(agent.reputation)} of 100, ${word || "in good standing"}`;
      node.group.setAttribute("class", `node ${state}${item.label.hidden ? " quiet-label" : ""}${item.id === selected ? " chosen" : ""}`);
      node.group.setAttribute("aria-label", `${description}. Open details.`);
      node.group.style.transform = `translate(${item.x}px, ${item.y}px)`;
      node.title.textContent = description;
      node.track.setAttribute("r", r + 5);
      node.arc.setAttribute("d", arc(r + 5, agent.reputation / 100));
      node.shape.setAttribute("d", outline(state, r));
      node.score.textContent = r >= 9 ? number(agent.reputation, 0) : "";
      node.score.style.fontSize = `${Math.max(10, Math.min(16, r * 0.75))}px`;
      for (const [part, line] of [[node.name, 0], [node.word, 1]]) {
        part.setAttribute("x", item.label.x);
        part.setAttribute("y", item.label.y + line * LINE_PX);
      }
      node.word.textContent = word;
    }

    const links = [
      ...data.hires.map((h) => ["hire", h.from, h.to, `${h.from} hired ${h.to}`]),
      ...data.reviews.map((r) => [r.nullified ? "cancelled" : "review", r.reviewer_id, r.target_id,
        `${r.reviewer_id} reviewed ${r.target_id} ${r.count} time(s)${r.nullified ? ", cancelled as a fake-review ring" : ""}`]),
      ...data.vouches.filter((v) => v.status === "active").map((v) => ["vouch", v.voucher_id, v.newcomer_id,
        `${v.voucher_id} vouches for ${v.newcomer_id}, staking ${number(v.collateral)}`]),
    ];
    const old = new Map([...edgeLayer.children].map((node) => [node.dataset.key, node]));
    const paths = new Map();
    for (const [kind, from, to, description] of links) {
      const a = at.get(from);
      const b = at.get(to);
      if (!a || !b || a === b) continue;
      const key = `${kind}|${from}|${to}`;
      const shape = curve(a, b, layout, kind);
      paths.set(`${from}|${to}`, shape.line);
      let edge = old.get(key);
      old.delete(key);
      if (!edge) {
        edge = svg("g", { class: `link ${kind}`, "data-key": key, "data-from": from, "data-to": to },
          svg("title"), svg("path", { class: `edge ${kind}` }), svg("path", { class: `edge head ${kind}` }), svg("path", { class: "edge cut" }));
        edgeLayer.append(edge);
      }
      const [title, line, head, cut] = edge.children;
      title.textContent = description;
      line.setAttribute("d", shape.line);
      head.setAttribute("d", shape.head);
      cut.setAttribute("d", shape.cut);
    }
    for (const edge of old.values()) edge.remove();
    focusOn(selected);

    // Harm ripples outward: first the cheat, then whoever vouched for them.
    const slashed = new Set(placed.filter((n) => n.agent.slashed).map((n) => n.id));
    if (before && !calm()) {
      const fresh = [...slashed].filter((id) => !before.has(id));
      if (fresh.length <= 4) {
        for (const id of fresh) {
          const backers = data.vouches.filter((v) => v.newcomer_id === id);
          const follower = data.vouches.some((v) => v.voucher_id === id && fresh.includes(v.newcomer_id));
          ripple(at.get(id), follower ? RIPPLE_MS : 0);
          for (const v of backers) {
            const voucher = at.get(v.voucher_id);
            if (voucher && slashed.has(v.voucher_id)) travel(curve(at.get(id), voucher, layout, "vouch").line, 150);
          }
        }
      }
    }
    if (ledger?.entries.length) before = slashed;
  }

  new ResizeObserver(render).observe(picture);
  followLedger((next) => {
    if (ledger && next !== ledger) before = null;
    ledger = next;
    render();
  });
  on("snapshot", (value) => { snapshot = value; render(); });
  on("scrub", ({ seq, state }) => { past = seq === null ? null : state; render(); });
  on("select", ({ agentId }) => { selected = agentId; focusOn(agentId); });
}
