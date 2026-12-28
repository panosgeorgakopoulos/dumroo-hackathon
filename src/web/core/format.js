// Small shared pieces of markup used by the panels.

import { el, number } from "./dom.js";

export const words = (text) => String(text ?? "").replace(/[_-]/g, " ");
export const sentence = (text) => words(text).replace(/^./, (first) => first.toUpperCase());
// Network messages are written for logs; this makes them read as sentences on the page.
export const tidy = (text) => String(text ?? "")
  .replace(/ -> /g, " → ")
  .replace(/^stopped \(\w+\): /, "Stopped: ")
  .replace(/(^|[.] )([a-z])(?=[a-z]*[ ,])/g, (match, lead, letter) => lead + letter.toUpperCase());
// A step can be harmless without the defence being tried: the attacker may never have been hired.
export const outcomeOf = (vector) => !vector.blocked ? "missed"
  : vector.observed === vector.expected_defense ? "caught" : "untested";
export const short = (hash) => String(hash ?? "").slice(0, 12);

export const facts = (rows) =>
  el("dl", { class: "facts" }, rows.map(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));

export const table = (headings, rows) =>
  el("table", {},
    el("thead", {}, el("tr", {}, headings.map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell) => el("td", {}, cell))))));

export const tag = (tone, text) => el("span", { class: `tag ${tone}` }, text);

export const section = (title, ...children) =>
  el("section", { class: "block" }, el("h3", {}, title), children);

export const delta = (before, after) => {
  const change = after - before;
  const tone = change > 0.004 ? "up" : change < -0.004 ? "down" : "same";
  const text = tone === "same" ? "0" : `${change > 0 ? "+" : "−"}${number(Math.abs(change), 2)}`;
  return el("span", { class: `delta ${tone}` }, text);
};

export function verdictText(receipt) {
  if (!receipt) return "no receipt";
  if (receipt.safety_violations.length) return "rejected, unsafe code that was never run";
  const passed = receipt.test_results.filter((r) => r.passed).length;
  const outcome = receipt.verdict === "PASS" ? "passed" : "failed";
  return `${outcome}, ${passed} of ${receipt.test_results.length} tests`;
}

// Score bars for a discovery decision: one hue, because it is one measure.
export function scorecard(candidates, chosenId) {
  return (candidates ?? []).map((c) => {
    const chosen = c.agent_id === chosenId;
    const state = chosen ? `hired, ${number(c.composite, 3)}`
      : c.eligible ? number(c.composite, 3) : "not eligible";
    const meter = el("meter", {
      class: "score", min: 0, max: 1, value: c.composite,
      "aria-label": `score ${number(c.composite, 3)} out of 1`,
    });
    return el("div", { class: `candidate${c.eligible ? "" : " excluded"}${chosen ? " chosen" : ""}` },
      el("div", { class: "split" }, el("strong", {}, c.agent_id), el("span", {}, state)),
      c.eligible
        ? [meter, el("p", { class: "fine" },
          `Skills ${number(c.capability_fit * 100, 0)}%, trust ${number(c.effective_reputation, 0)}, `
          + `track record ${number(c.reliability_rate * 100, 0)}%, room to stake ${number(c.bond_capacity * 100, 0)}%`)]
        : c.exclusion_reasons.map((r) => el("p", { class: "fine" }, r.replace(/^[A-Z_]+: /, ""))));
  });
}
