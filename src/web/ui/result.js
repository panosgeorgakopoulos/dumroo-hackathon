// Outcome and lesson: what a run tried, how the network answered, and what was delivered.

import { api } from "../core/api.js";
import { on } from "../core/bus.js";
import { $, el, number } from "../core/dom.js";
import { delta, facts, outcomeOf, scorecard, section, sentence, short, table, tag, tidy, verdictText, words } from "../core/format.js";
import { lastSeq } from "../core/state.js";

const AUDIT_KINDS = ["blind_audit", "semantic_audit", "canary"];
let startSeq = 0;
let run = 0;

const summary = (tone, title, ...details) =>
  el("div", { class: `summary ${tone}` }, el("h3", {}, title), details.filter(Boolean).map((d) => el("p", {}, tidy(d))));

function show(...content) {
  const host = $("result");
  host.replaceChildren(...content.flat(Infinity).filter(Boolean));
  $("panel-result").scrollTop = 0;
}

const welcome = () => show(el("div", { class: "welcome" },
  el("p", { class: "lead" }, "Start with “Run teamwork” to watch agents hire, work and check each other."),
  el("p", {}, "Then run an attack and see what the network does about it. Every step lands in the ledger, where you can verify it.")));

const changesTable = (rows) => rows.length > 0 && section("Reputation",
  table(["Agent", "Before", "After", "Change"], rows.map(([id, before, after, why]) =>
    [el("span", {}, id, why && el("span", { class: "fine block-line" }, why)),
      number(before, 2), number(after, 2), delta(before, after)])));

function checkView(receipt) {
  const layers = receipt.isolation_layers;
  const count = `${layers.length} protection${layers.length === 1 ? "" : "s"}`;
  return el("div", {},
    el("p", {}, `${receipt.auditor_id}: ${verdictText(receipt)}.`),
    layers.length === 0
      ? el("p", { class: "fine" }, "No code was run.")
      : el("details", { class: "isolation fine" },
        el("summary", {}, `Ran in an isolated sandbox (${count})`),
        el("ul", {}, layers.map((layer) => el("li", {}, words(layer))))));
}

function workflowView(result) {
  const halted = result.halted && !result.success;
  const head = result.success
    ? summary("good", "Lesson delivered and verified", result.message)
    : summary(halted ? "amber" : "bad", halted ? "Stopped by a human before delivery" : "Not delivered",
      result.message, halted && "Stakes were returned and nobody was penalised.");
  const changes = [
    ...result.settlements.flatMap((s) => s.changes),
    ...result.reviews.map((r) => r.change),
  ].map((c) => [c.agent_id, c.before, c.after, c.reason]);
  return [
    head,
    section("What happened", el("ol", { class: "steps" }, result.lineage.map((step) => el("li", {}, tidy(step))))),
    result.receipts.length > 0 && section("Checks", result.receipts.map(checkView)),
    changesTable(changes),
    result.decisions.length > 0 && section("Who got hired, and why", result.decisions.map((d) =>
      el("details", {},
        el("summary", {}, `${d.chosen_agent_id ?? "Nobody"} for ${words(d.spec.task_type)}`),
        el("p", { class: "fine" }, d.rationale),
        scorecard(d.candidates, d.chosen_agent_id)))),
  ];
}

function attackView(report) {
  const known = report.attack === "residual-risk";
  const open = known ? "amber" : "bad";
  const blocked = report.vectors.filter((v) => v.blocked).length;
  const total = report.vectors.length;
  const untested = report.vectors.some((v) => outcomeOf(v) === "untested");
  const head = report.defended && untested
    ? summary("amber", "Not tested: the attacker was never hired", report.network_response)
    : report.defended ? summary("good", `Blocked: ${blocked} of ${total} attempts stopped`, report.network_response)
    : summary(open, known ? "Not defended: this attack gets through" : `Not defended: ${total - blocked} of ${total} attempts got through`,
      report.network_response, report.mitigation && `Mitigation: ${report.mitigation}`);
  return [
    head,
    el("p", { class: "fine" }, `Attacker ${report.attacker_id}. ${report.attempted}`),
    section("Attempts", report.vectors.map((v) => el("details", { class: "vector" },
      el("summary", {}, ...{
        caught: [tag("good", "Blocked")], untested: [tag("amber", "Not tested")], missed: [tag(open, "Got through")],
      }[outcomeOf(v)], tidy(v.name)),
      facts([["Attempted", tidy(v.attempted)], ["Network response", tidy(v.network_response)], ["Outcome code", v.observed]])))),
    report.evidence.lineage && section("How it unfolded",
      el("ol", { class: "steps" }, report.evidence.lineage.map((step) => el("li", {}, tidy(step))))),
    changesTable(Object.entries(report.reputation_before).map(([id, before]) =>
      [id, before, report.reputation_after[id]])),
    el("p", { class: "fine" }, "Evidence hash ", el("code", {}, report.evidence_hash)),
  ];
}

const tone = (status) => status === "PASS" || status === "supported" ? "good"
  : status === "FAIL" || status === "contradicted" ? "bad" : "amber";

function claimList(claims) {
  return [
    el("ul", { class: "claims" }, (claims ?? []).map((c) => el("li", {},
      tag(tone(c.status), sentence(c.status)),
      el("span", {}, inline(c.claim)),
      el("p", { class: "fine" }, `${words(c.kind)}: ${c.evidence}`)))),
    el("p", { class: "fine" }, "Only sentences the checker can test are listed. The others are not judged."),
  ];
}

const proofButton = (seq) =>
  el("button", { type: "button", class: "link", "data-inspect": seq }, `Proof of entry ${seq}`);

function auditView(entries) {
  const semantic = new Map(entries.filter((e) => e.kind === "semantic_audit")
    .map((e) => [e.payload.contract_id, e]));
  const audits = entries.filter((e) => e.kind === "blind_audit").map((e) => {
    const p = e.payload;
    const track = semantic.get(p.contract_id);
    semantic.delete(p.contract_id);
    return el("div", { class: "receipt" },
      el("div", { class: "split" }, el("strong", {}, `Work by ${e.subject}`),
        tag(tone(p.final_verdict), `Final: ${sentence(p.final_verdict.toLowerCase())}`)),
      el("div", { class: "tracks" },
        el("div", {}, el("span", { class: "fine" }, "Code track"), tag(tone(p.code_status), sentence(p.code_status.toLowerCase()))),
        el("div", {}, el("span", { class: "fine" }, "Semantic track"), tag(tone(p.semantic_status), sentence(p.semantic_status)))),
      track && claimList(track.payload.claims),
      p.draw && el("p", { class: "fine" }, p.draw.chosen.length > 0
        ? `Blind draw picked ${p.draw.chosen.join(", ")} from ${p.draw.pool.length} eligible. Output `
        : "No other independent auditor was free, so the network ran the hidden tests itself. Draw output ",
        el("code", {}, short(p.draw.output))),
      p.votes?.length > 0 && table(["Auditor", "Seat", "Vote"], p.votes.map((v) =>
        [v.auditor_id, v.source, tag(tone(v.verdict), sentence(v.verdict.toLowerCase()))])),
      proofButton(e.seq));
  });
  const alone = [...semantic.values()].map((e) => el("div", { class: "receipt" },
    el("div", { class: "split" }, el("strong", {}, `Claims by ${e.subject}`), tag(tone(e.payload.status), sentence(e.payload.status))),
    claimList(e.payload.claims), proofButton(e.seq)));
  const canaries = entries.filter((e) => e.kind === "canary");
  return [
    (audits.length > 0 || alone.length > 0) && section("Dual receipts", audits, alone),
    canaries.length > 0 && section("Canary tasks",
      el("p", { class: "fine" }, "Tasks with a known answer, slipped to auditors as ordinary work."),
      table(["Auditor", "Truth", "Said", "Result"], canaries.map((e) => {
        const p = e.payload;
        const missed = p.truth !== p.observed;
        return [e.subject, sentence(p.truth.toLowerCase()), sentence(p.observed.toLowerCase()),
          tag(missed ? "bad" : "good", missed ? "Wrong" : "Right")];
      }))),
  ];
}

// The receipts and canaries are read back from the ledger, so they are exactly what was recorded.
async function appendAudit(after, mine) {
  const query = AUDIT_KINDS.map((kind) => `&kind=${kind}`).join("");
  try {
    const entries = await api(`/api/ledger?after_seq=${after}&limit=200${query}`);
    if (mine === run) $("result").append(...auditView(entries).flat().filter(Boolean));
  } catch {
    // A server without these entry kinds answers 422: there is simply nothing extra to show.
  }
}

/* A small, safe Markdown subset for the delivered lesson. */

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
      if (code) blocks.push(el("pre", { tabindex: 0 }, code.join("\n")));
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
      const tagName = item[1] ? "ul" : "ol";
      if (open?.tag !== tagName) {
        close();
        open = { tag: tagName, lines: [] };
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
  if (code) blocks.push(el("pre", { tabindex: 0 }, code.join("\n")));
  return blocks;
}

function showLesson(artifact) {
  $("lesson").replaceChildren(
    el("p", { class: "fine" }, `Written by ${artifact.author_id}. Content hash `, el("code", {}, artifact.artifact_hash)),
    ...markdown(artifact.lesson_markdown),
    el("h3", {}, "Reference code"),
    el("pre", { tabindex: 0 }, artifact.reference_code),
    el("h3", {}, "Exercises"),
    el("ol", {}, artifact.exercises.map((text) => el("li", {}, inline(text)))));
}

const noLesson = () => $("lesson").replaceChildren(
  el("p", { class: "empty" }, "No lesson yet. Run teamwork and the delivered lesson appears here."));

export function mountResult() {
  welcome();
  noLesson();
  on("fresh", () => {
    run += 1;
    welcome();
    noLesson();
  });
  on("run-start", ({ name }) => {
    run += 1;
    startSeq = lastSeq();
    show(el("div", { class: "working", role: "status" },
      el("h3", {}, `Running ${words(name)}`),
      el("p", {}, name === "teamwork" ? "Watch the table. You can stop all agents at any moment." : "Sending hostile messages to the network.")));
  });
  on("run-end", ({ name, result, error }) => {
    if (error) {
      const missing = error.status === 404;
      show(summary(missing ? "amber" : "bad", missing ? "Not available yet" : "The run did not start",
        missing ? `This server does not offer the ${words(name)} run.` : error.message));
      return;
    }
    if (result?.vectors) show(attackView(result));
    else if (result?.lineage) {
      show(workflowView(result));
      if (result.artifact) showLesson(result.artifact);
    } else return; // the arena shows its own report
    appendAudit(startSeq, run);
  });
}
