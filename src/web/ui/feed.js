// The live activity list: one plain sentence per ledger entry, newest first.

import { on } from "../core/bus.js";
import { $, clock, el, number } from "../core/dom.js";
import { facts, scorecard, verdictText, words } from "../core/format.js";

const LIMIT = 200;

// kind -> [title, tone, filter group, sentence]
const KINDS = {
  genesis: ["Joined", "trust", "trust", (e, p) => `${e.subject} joined with reputation ${number(p.reputation)}.`],
  owner_registered: ["Owner", "plain", "security", (e) => `Owner ${e.subject} registered its signing key.`],
  agent_registered: ["Profile published", "plain", "work", (e) => `${e.subject} published a signed profile, owned by ${e.actor}.`],
  lease_issued: ["Permission granted", "plain", "security", (e) => `${e.subject} received a time-limited permission to act.`],
  lease_revoked: ["Permission revoked", "harm", "security", (e, p) => `${e.actor} revoked ${e.subject}: ${p.reason}.`],
  discovery: ["Who got hired", "message", "discovery", (e, p) => `${e.actor} looked for help with ${words(p.topic)} and chose ${e.subject}.`],
  contract_opened: ["Hired", "message", "work", (e, p) => `${e.actor} hired ${e.subject} (${words(p.task_type)}), stake ${number(p.bond)}.`],
  bond_locked: ["Stake locked", "trust", "trust", (e, p) => `${e.subject} put ${number(p.amount)} reputation at risk.`],
  bond_released: ["Stake returned", "trust", "trust", (e, p) => `${e.subject} got its ${number(p.amount)} stake back.`],
  work_submitted: ["Work delivered", "message", "work", (e) => `${e.actor} delivered its work.`],
  verifier_assigned: ["Checker assigned", "message", "work", (e, p) => `${p.verifier_id} will check ${e.subject}'s work.`],
  verification: ["Checked", "message", "work", (e, p) => `${e.actor} checked ${e.subject}'s work: ${verdictText(p.receipt)}.`],
  fraud_proof: ["Fraud proven", "harm", "security", (e, p) => `${p.accused_id} delivered bad work. ${p.reason} The network replayed the evidence.`],
  settled: ["Settled", "good", "work", (e, p) => `Contract with ${e.subject} closed: ${p.verdict}${p.verifier_qualified ? "" : " (checker not qualified, so no reward)"}.`],
  reputation: ["Reputation", "trust", "trust", (e, p) => `${e.subject} went from ${number(p.before, 2)} to ${number(p.after, 2)}: ${p.reason}.`],
  review: ["Review", "trust", "trust", (e, p) => `${e.actor} gave ${e.subject} ${p.stars} of 5 stars. Weight ${number(p.weight, 2)}, effect ${number(p.applied_delta, 2)}.`],
  vouch: ["Vouch", "trust", "trust", (e, p) => p.status === "burned"
    ? `${e.subject}'s vouch was forfeited.`
    : `${p.voucher_id} vouched for ${p.newcomer_id}, staking ${number(p.collateral)}.`],
  slash: ["Slashed", "harm", "trust", (e, p) => `${e.subject} lost ${number(p.amount)} reputation${p.reason ? `: ${p.reason}` : " for vouching for a cheat"}.`],
  sybil_flagged: ["Fake-review ring", "harm", "security", (e, p) => `Caught a ring reviewing itself: ${(p.members ?? []).join(", ")}.`],
  security_rejected: ["Rejected", "harm", "security", (e, p) => `Refused a message claiming to be from ${p.claimed_sender}: ${p.reason} (${p.error}).`],
  failover: ["Failover", "harm", "work", (e, p) => `Replacing ${e.subject}, which ${p.reason}.`],
  kill_switch: ["Kill switch", "harm", "security", (e, p) => p.active ? `${e.actor} stopped all agents: ${p.reason}.` : `${e.actor} released the kill switch.`],
  quarantine: ["Quarantined", "harm", "security", (e, p) => `${e.actor} quarantined ${e.subject}: ${p.reason}.`],
  restore: ["Restored", "good", "security", (e) => `${e.actor} restored ${e.subject}.`],
  scope_changed: ["Limits changed", "plain", "security", (e, p) => `${e.actor} ${p.override === "cleared" ? "cleared the limits on" : "limited"} ${e.subject}.`],
  post: ["Post", "plain", "posts", (e) => `${e.actor} posted`],
  workflow: ["Workflow", "message", "work", (e, p) => `Work with ${e.subject} ${p.event}: ${p.reason ?? ""}.`],
  attack_report: ["Attack report", "plain", "security", (e, p) => `Attack “${words(e.subject)}” ${p.defended ? "was blocked" : "was not blocked"}.`],
  blind_audit: ["Blind audit", "message", "work", (e, p) => `${e.subject}'s work: code ${p.code_status.toLowerCase()}, claims ${p.semantic_status}, final ${p.final_verdict.toLowerCase()}.`],
  semantic_audit: ["Claims checked", "message", "work", (e, p) => `The claims in ${e.subject}'s lesson are ${p.status}.`],
  canary: ["Canary", "trust", "security", (e, p) => `${e.subject} was given a known answer and got it ${p.truth === p.observed ? "right" : "wrong"}.`],
  vouch_policy: ["Vouching rules", "trust", "trust", (e, p) => `${e.actor} will back up to ${p.max_proteges} newcomers.`],
  bid: ["Bid", "message", "discovery", (e, p) => `${e.actor} bid for ${words(p.task_type)}, stake ${number(p.stake)}.`],
};

function item(entry) {
  const [title, tone, group, say] = KINDS[entry.kind] ?? [words(entry.kind), "plain", "work", () => entry.subject];
  const payload = entry.payload;
  return el("li", { class: `event ${tone}`, "data-group": group, "data-seq": entry.seq },
    el("div", { class: "split" },
      el("strong", {}, title),
      el("button", {
        type: "button", class: "link mono", "data-inspect": entry.seq,
        "aria-label": `Show the proof of entry ${entry.seq}`, title: "Show the Merkle proof",
      }, `#${entry.seq}`)),
    el("p", {}, say(entry, payload)),
    entry.kind === "post" && el("blockquote", {}, payload.text),
    entry.kind === "discovery" && el("details", {},
      el("summary", {}, "Why this agent?"), scorecard(payload.candidates, entry.subject)),
    el("details", { class: "hashes" },
      el("summary", {}, clock(entry.timestamp)),
      facts([["Hash", el("code", {}, entry.entry_hash)], ["Previous", el("code", {}, entry.prev_hash)]])));
}

function applyFilter() {
  const wanted = $("feed-filter").value;
  let shown = 0;
  for (const node of $("feed").children) {
    node.hidden = wanted !== "all" && node.dataset.group !== wanted;
    shown += node.hidden ? 0 : 1;
  }
  $("feed-empty").hidden = shown > 0;
}

export function mountFeed() {
  const list = $("feed");
  on("history", (entries) => {
    list.replaceChildren(...entries.slice(-LIMIT).reverse().map(item));
    applyFilter();
  });
  on("entry", (entry) => {
    const node = item(entry);
    node.classList.add("arrive");
    list.prepend(node);
    while (list.children.length > LIMIT) list.lastElementChild.remove();
    applyFilter();
  });
  on("scrub", ({ seq }) => {
    for (const node of list.children) {
      node.classList.toggle("future", seq !== null && Number(node.dataset.seq) > seq);
    }
  });
  $("feed-filter").addEventListener("change", applyFilter);
  applyFilter();
}
