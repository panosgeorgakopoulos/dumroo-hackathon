// Bring your own attack: tune it, run it on the live network, or simulate it many times.

import { emit, on } from "../core/bus.js";
import { api } from "../core/api.js";
import { el, svg, number, percent } from "../core/dom.js";
import { outcomeOf, tidy } from "../core/format.js";

const TRIALS = 1000;
const SEED = 7;

const SLIDERS = [
  {
    key: "sybil_count", label: "Fake accounts", min: 2, max: 12, step: 1, value: 6, show: String,
    say: (v) => `${v} invented accounts will praise each other to manufacture reputation.`,
  },
  {
    key: "collusion_size", label: "Protected newcomers", min: 1, max: 6, step: 1, value: 3, show: String,
    say: (v) => `Two trusted insiders will try to lift ${v} newcomer${v === 1 ? "" : "s"} together.`,
  },
  {
    key: "canary_rate", label: "Canary rate", min: 0, max: 1, step: 0.05, value: 0.2, show: percent,
    say: (v) => (v === 0 ? "No planted tests: a lazy or bribed checker is never quizzed."
      : `About ${percent(v)} of audits are planted tests with a known answer.`),
  },
  {
    key: "bug_subtlety", label: "Bug subtlety", min: 0, max: 1, step: 0.05, value: 0.6, show: percent,
    say: (v) => (v === 0 ? "The planted bug is blatant: it fails every test."
      : `The bug asked for still passes about ${percent(v)} of the tests.`),
  },
];

const metricValue = (m) => `${number(m.value, 2)}${m.unit === "%" ? "%" : m.unit ? ` ${m.unit}` : ""}`;

const metrics = (list) => el("dl", { class: "metrics" }, list.map((m) => el("div",
  { class: m.good === true ? "good" : m.good === false ? "bad" : "neutral" },
  el("dt", {}, m.label),
  el("dd", {}, metricValue(m), m.good === null || m.good === undefined ? null
    : el("span", { class: "judgement" }, m.good ? "holds" : "a gap")))));

function interval(rate, [low, high]) {
  return svg("svg", { class: "interval", viewBox: "0 0 300 14", preserveAspectRatio: "none", role: "img",
    "aria-label": `${percent(rate)}, 95% interval ${percent(low)} to ${percent(high)}` },
    svg("rect", { class: "rail", x: 0, y: 5, width: 300, height: 4, rx: 2 }),
    svg("rect", { class: "band", x: low * 300, y: 2, width: Math.max((high - low) * 300, 2), height: 10, rx: 3 }),
    svg("rect", { class: "point", x: Math.min(rate * 300, 298), y: 0, width: 2, height: 14 }));
}

function histogram(bins) {
  const width = 320;
  const height = 130;
  const top = 16;
  const base = height - 18;
  const most = Math.max(...bins, 1);
  const column = width / bins.length;
  const total = bins.reduce((a, b) => a + b, 0);
  const range = (i) => `${i * 10} to ${(i + 1) * 10}`;
  const readout = el("p", { class: "readout" }, "Point at a bar to read it.");
  const bars = bins.map((count, i) => {
    const tall = count ? Math.max((count / most) * (base - top), 2) : 0;
    const x = i * column + 1;
    const r = Math.min(4, tall);
    const label = `Final reputation ${range(i)}: ${count} of ${total} trials`;
    const group = svg("g", { class: "bin", tabindex: 0, role: "img", "aria-label": label },
      svg("rect", { class: "hit", x: i * column, y: 0, width: column, height: base }),
      tall ? svg("path", { class: "bar", d: `M${x} ${base}V${base - tall + r}q0 ${-r} ${r} ${-r}h${column - 2 - 2 * r}q${r} 0 ${r} ${r}V${base}Z` }) : null,
      count === most ? svg("text", { class: "value", x: x + (column - 2) / 2, y: base - tall - 4 }, count) : null);
    const read = () => { readout.textContent = label; };
    group.addEventListener("pointerenter", read);
    group.addEventListener("focus", read);
    return group;
  });
  return el("figure", { class: "histogram" },
    el("figcaption", {}, "Best attacker's final reputation, trials per band"),
    svg("svg", { viewBox: `0 0 ${width} ${height}` },
      bars,
      svg("line", { class: "axis", x1: 0, x2: width, y1: base + 0.5, y2: base + 0.5 }),
      [0, 50, 100].map((v) => svg("text", { class: `tick t${v}`, x: (v / 100) * width, y: height - 4 }, v))),
    readout);
}

function monteCarlo(report) {
  return [
    el("h3", {}, "Simulation"),
    el("p", { class: "model" }, report.model),
    el("p", { class: "headline" }, el("strong", {}, percent(report.survival_rate)),
      ` of ${report.trials} trials left an attacker ahead and unflagged`),
    interval(report.survival_rate, report.ci95),
    el("p", { class: "hint" }, `95% interval ${percent(report.ci95[0])} to ${percent(report.ci95[1])}. Seed ${report.seed}, ${number(report.duration_ms)} ms.`),
    histogram(report.histogram),
    metrics(report.metrics),
  ];
}

function liveRun(report) {
  const link = (seq) => {
    const button = el("button", { type: "button", class: "seq" }, `entry ${seq}`);
    button.addEventListener("click", () => emit("inspect", { seq }));
    return button;
  };
  return [
    el("h3", {}, "Live run on the network"),
    el("p", { class: `headline ${report.defended ? "good" : "bad"}` },
      el("strong", {}, report.defended ? "Blocked" : "Got through"),
      report.defended ? " no attempt got through" : " at least one attempt succeeded"),
    report.reports.map((attack) => el("section", { class: "attack" },
      el("h4", {}, attack.attack.replaceAll("-", " ").replaceAll("_", " ")),
      el("ul", {}, attack.vectors.map((v) => el("li", { class: outcomeOf(v) },
        el("span", { class: "mark" }, { caught: "Caught", untested: "Not tested", missed: "Missed" }[outcomeOf(v)]),
        el("span", {}, tidy(v.name), el("small", {}, tidy(v.network_response)))))))),
    report.canaries?.length ? el("p", { class: "hint" },
      `Planted tests: ${report.canaries.length}. Answered wrongly by the checker: ${report.canaries.filter((c) => c.caught).length}.`) : null,
    metrics(report.metrics),
    report.key_seqs.length ? el("div", { class: "proofs" }, el("span", {}, "Check the proof:"), report.key_seqs.map(link)) : null,
  ];
}

export function mountArena(host) {
  let busy = false;
  let halted = false;
  let running = null;

  const inputs = new Map();
  const fields = SLIDERS.map((s) => {
    const id = `arena-${s.key}`;
    const input = el("input", { id, type: "range", min: s.min, max: s.max, step: s.step, value: s.value, "aria-describedby": `${id}-say` });
    const output = el("output", { for: id });
    const sentence = el("p", { id: `${id}-say` });
    const update = () => {
      const value = Number(input.value);
      output.textContent = s.show(value);
      sentence.textContent = s.say(value);
      input.setAttribute("aria-valuetext", s.show(value));
    };
    input.addEventListener("input", update);
    update();
    inputs.set(s.key, input);
    return el("div", { class: "field" }, el("div", { class: "field-head" }, el("label", { for: id }, s.label), output), input, sentence);
  });

  const live = el("button", { type: "button", class: "primary" }, "Run it live");
  const stress = el("button", { type: "button" }, "Stress test 1,000 trials");
  const status = el("p", { class: "arena-status", role: "status" });
  const liveResult = el("div", { class: "arena-result" });
  const simResult = el("div", { class: "arena-result" });

  host.classList.add("arena");
  host.replaceChildren(
    el("p", { class: "arena-intro" }, "Tune an attacker, then run it against the live network or simulate it many times."),
    el("div", { class: "fields" }, fields),
    el("div", { class: "actions" }, live, stress),
    status, liveResult, simResult);

  const params = () => Object.fromEntries([...inputs].map(([key, input]) => [key, Number(input.value)]));

  function refresh() {
    // The simulation never touches the network, so only the live run is blocked by it.
    live.disabled = busy || halted || Boolean(running);
    stress.disabled = busy || halted;
    if (halted) status.textContent = "The kill switch is on. Release it to run an attack.";
    else if (status.textContent.startsWith("The kill switch")) status.textContent = "";
  }

  async function launch(working, path, body, slot, render) {
    busy = true;
    status.className = "arena-status";
    status.textContent = working;
    slot.classList.add("stale");
    refresh();
    try {
      const report = await api(path, body);
      slot.replaceChildren(...render(report).flat().filter(Boolean));
      status.textContent = "";
      slot.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    } catch (error) {
      slot.replaceChildren();
      status.className = "arena-status bad";
      status.textContent = error.message;
    } finally {
      slot.classList.remove("stale");
      busy = false;
      refresh();
    }
  }

  live.addEventListener("click", () => launch("Running the attack on the live network.", "/api/arena/live", params(), liveResult, liveRun));
  stress.addEventListener("click", () => launch("Simulating 1,000 trials.", "/api/arena/monte-carlo",
    { ...params(), trials: TRIALS, seed: SEED }, simResult, monteCarlo));

  on("kill", ({ active }) => { halted = active; refresh(); });
  on("snapshot", (snapshot) => {
    halted = snapshot.kill_switch_active;
    running = snapshot.running;
    refresh();
  });
  on("run-start", ({ name }) => { running = name; refresh(); });
  on("run-end", () => { running = null; refresh(); });
}
