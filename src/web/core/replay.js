// Time travel: the ledger folded back into the state the server showed at that moment.
//
// State shape, returned by buildReplay(entries).at(seq):
//   agents  Map(id -> {reputation, status, slashed, vouchedBy: [voucherId]})
//   hires   [{from, to, count}]
//   reviews [{reviewer_id, target_id, count, nullified}]
//   vouches [{vouch_id, voucher_id, newcomer_id, collateral, status}]
//   flagged Set(id)   members of a detected fake-review ring

import { on } from "./bus.js";
import { api } from "./api.js";

const KEYFRAME_EVERY = 50;
const PAGE = 5000;

const empty = () => ({ agents: new Map(), hires: new Map(), reviews: new Map(), vouches: new Map(), flagged: new Set() });

const copyMap = (map) => new Map([...map].map(([key, value]) => [key, { ...value }]));
const clone = (s) => ({
  agents: copyMap(s.agents), hires: copyMap(s.hires), reviews: copyMap(s.reviews),
  vouches: copyMap(s.vouches), flagged: new Set(s.flagged),
});

function agent(state, id) {
  let found = state.agents.get(id);
  if (!found) {
    found = { reputation: 0, status: "active", slashed: false };
    state.agents.set(id, found);
  }
  return found;
}

function hire(state, from, to) {
  if (!from || !to) return;
  const key = `${from}>${to}`;
  const found = state.hires.get(key);
  if (found) found.count += 1;
  else state.hires.set(key, { from, to, count: 1 });
}

const APPLY = {
  agent_registered: (s, e) => agent(s, e.subject),
  genesis: (s, e, p) => { agent(s, e.subject).reputation = p.reputation; },
  reputation: (s, e, p) => { agent(s, e.subject).reputation = p.after; },
  quarantine: (s, e) => { agent(s, e.subject).status = "quarantined"; },
  lease_revoked: (s, e) => {
    const found = agent(s, e.subject);
    if (found.status === "active") found.status = "revoked"; // never softens a quarantine
  },
  restore: (s, e) => Object.assign(agent(s, e.subject), { status: "active", slashed: false }),
  slash: (s, e) => { agent(s, e.subject).slashed = true; },
  contract_opened: (s, e) => hire(s, e.actor, e.subject),
  verifier_assigned: (s, e, p) => hire(s, e.actor, p.verifier_id),
  review: (s, e) => {
    const key = `${e.actor}>${e.subject}`;
    const found = s.reviews.get(key);
    if (found) found.count += 1;
    else s.reviews.set(key, { reviewer_id: e.actor, target_id: e.subject, count: 1, nullified: false });
  },
  sybil_flagged: (s, e, p) => {
    for (const id of p.members ?? []) s.flagged.add(id);
    for (const review of s.reviews.values()) {
      if (s.flagged.has(review.reviewer_id) && s.flagged.has(review.target_id)) review.nullified = true;
    }
  },
  vouch: (s, e, p) => {
    s.vouches.set(p.vouch_id, { status: "active", ...s.vouches.get(p.vouch_id), ...p });
  },
};

const apply = (state, entry) => APPLY[entry.kind]?.(state, entry, entry.payload);

function publicState(s) {
  const vouches = [...s.vouches.values()];
  const agents = new Map([...s.agents].map(([id, a]) => [id, { ...a, vouchedBy: [] }]));
  for (const v of vouches) {
    if (v.status === "active") agents.get(v.newcomer_id)?.vouchedBy.push(v.voucher_id);
  }
  return {
    agents,
    hires: [...s.hires.values()].map((h) => ({ ...h })),
    reviews: [...s.reviews.values()].map((r) => ({ ...r })),
    vouches: vouches.map((v) => ({ ...v })),
    flagged: new Set(s.flagged),
  };
}

export function buildReplay(entries = []) {
  const log = [];
  const frames = [empty()]; // frames[i] is the state after i * KEYFRAME_EVERY entries
  const head = empty();
  const push = (entry) => {
    log.push(entry);
    apply(head, entry);
    if (log.length % KEYFRAME_EVERY === 0) frames.push(clone(head));
  };
  entries.forEach(push);
  return {
    entries: log,
    push,
    at(seq) {
      // entries are ordered by seq: count those at or before it
      let low = 0;
      let high = log.length;
      while (low < high) {
        const middle = (low + high) >> 1;
        if (log[middle].seq <= seq) low = middle + 1;
        else high = middle;
      }
      const frame = Math.floor(low / KEYFRAME_EVERY);
      const state = clone(frames[frame]);
      for (let i = frame * KEYFRAME_EVERY; i < low; i += 1) apply(state, log[i]);
      return publicState(state);
    },
    head: () => publicState(head),
  };
}

// One ledger copy shared by the scrubber and the graph. It reads /api/ledger itself so
// it is complete even if a panel mounts after the shell announced the history.
let replay = buildReplay();
const listeners = new Set();
let pending = false;
let started = false;

const lastSeq = () => replay.entries.at(-1)?.seq ?? 0;

function notify() {
  if (pending) return;
  pending = true;
  setTimeout(() => { // one repaint for a burst of entries
    pending = false;
    for (const listener of listeners) listener(replay);
  }, 30);
}

let loading = false;
let generation = 0;

async function fill() {
  if (loading) return;
  loading = true;
  const mine = generation;
  try {
    for (;;) {
      const page = await api(`/api/ledger?after_seq=${lastSeq()}&limit=${PAGE}`);
      if (mine !== generation) break; // a reset arrived while we were reading
      for (const entry of page) if (entry.seq > lastSeq()) replay.push(entry);
      if (page.length < PAGE) break;
    }
  } catch {
    // the shell reports an unreachable server; the next entry retries
  } finally {
    loading = false;
  }
  notify();
}

function accept(entry) {
  if (entry.seq <= lastSeq()) return;
  if (entry.seq === lastSeq() + 1) {
    replay.push(entry);
    notify();
  } else {
    fill(); // a gap: fetch what was missed, in order
  }
}

export function followLedger(listener) {
  listeners.add(listener);
  if (!started) {
    started = true;
    on("entry", accept);
    on("history", (entries) => {
      const stale = entries.length === 0 || entries.at(-1).seq < lastSeq()
        || (replay.entries[0] && entries[0].seq === 1 && entries[0].entry_hash !== replay.entries[0].entry_hash);
      if (stale) {
        generation += 1;
        replay = buildReplay();
        loading = false;
        notify();
      }
      fill();
    });
    fill();
  } else {
    listener(replay);
  }
  return () => listeners.delete(listener);
}
