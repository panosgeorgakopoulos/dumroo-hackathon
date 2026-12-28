// Turns ledger entries into things people do. A small scheduler runs "beats": it speeds up and
// drops minor ones when entries arrive faster than they can be watched, and never drops harm.
import * as THREE from "../vendor/three/three.module.js";

const LAG_LIMIT = 4; // seconds of queued action we tolerate
const LANES = 3; // beats that may run at once, on different people
const MAX_SPEED = 3;

const MAJOR = new Set(["slash", "quarantine", "sybil_flagged", "kill_switch"]);
const DURATION = {
  discovery: 2.0, contract_opened: 1.0, bond_locked: 0.6, work_submitted: 1.1, verifier_assigned: 1.2,
  verification: 1.6, fraud_proof: 1.2, blind_audit: 2.2, semantic_audit: 2.0, settled: 1.0, bond_released: 0.4,
  review: 0.7, vouch: 1.8, slash: 1.6, sybil_flagged: 2.4, quarantine: 0.8, security_rejected: 1.8,
  canary: 1.8, post: 0.5, failover: 1.0, restore: 0.8, agent_registered: 0.6,
};
const MINOR = new Set(["post", "review", "bond_released", "bond_locked", "agent_registered", "discovery", "settled"]);

const isMajor = (entry) => MAJOR.has(entry.kind) || (entry.kind === "canary" && !entry.payload.caught);

export function createChoreographer(world) {
  const queue = [];
  const running = [];
  const timers = [];
  let speed = 1;

  const after = (seconds, fn) => timers.push({ left: seconds, fn });

  function involved(entry) {
    const p = entry.payload;
    const ids = [entry.actor, entry.subject, p.verifier_id, p.auditor_id, p.voucher_id, p.newcomer_id];
    return ids.filter((id) => id && world.get(id));
  }

  function push(entry) {
    if (entry.kind === "kill_switch") {
      world.freeze(Boolean(entry.payload.active));
      return;
    }
    if (!(entry.kind in DURATION)) return;
    // Repeats of small things between the same two parties become one beat.
    if (MINOR.has(entry.kind) || entry.kind === "security_rejected") {
      const twin = queue.find((b) => b.entry.kind === entry.kind && b.entry.actor === entry.actor
        && b.entry.subject === entry.subject);
      if (twin) { twin.count += 1; twin.entry = entry; return; }
    }
    queue.push({ entry, count: 1, major: isMajor(entry), age: 0, dur: DURATION[entry.kind] });
    if (queue.length > 24) trim();
  }

  const backlog = () => (queue.reduce((sum, b) => sum + b.dur, 0)
    + running.reduce((sum, b) => sum + Math.max(0, b.left), 0)) / LANES;

  function trim() {
    for (let i = 0; i < queue.length && backlog() > LAG_LIMIT * MAX_SPEED; ) {
      if (queue[i].major) i += 1;
      else if (MINOR.has(queue[i].entry.kind)) queue.splice(i, 1);
      else i += 1;
    }
    while (backlog() > LAG_LIMIT * MAX_SPEED) {
      const oldest = queue.findIndex((b) => !b.major);
      if (oldest < 0) break;
      queue.splice(oldest, 1);
    }
  }

  function start(beat) {
    beat.left = beat.dur;
    beat.ids = involved(beat.entry);
    running.push(beat);
    PLAY[beat.entry.kind]?.(beat.entry, beat);
  }

  function update(dt) {
    speed = Math.min(MAX_SPEED, Math.max(1, backlog() / (LAG_LIMIT / 2)));
    const step = dt * speed;
    for (let i = timers.length - 1; i >= 0; i--) {
      timers[i].left -= step;
      if (timers[i].left <= 0) timers.splice(i, 1)[0].fn();
    }
    for (let i = running.length - 1; i >= 0; i--) {
      running[i].left -= step;
      if (running[i].left <= 0) running.splice(i, 1);
    }
    for (const beat of queue) beat.age += dt;
    const busy = new Set(running.flatMap((b) => b.ids));
    for (let i = 0; i < queue.length; i++) {
      const beat = queue[i];
      const ids = involved(beat.entry);
      // Someone not yet in the snapshot: wait a moment for it.
      if (!world.get(beat.entry.subject) && !world.get(beat.entry.actor) && beat.age < 1.5) continue;
      const free = running.length < LANES && ids.every((id) => !busy.has(id));
      const overdue = beat.age > LAG_LIMIT && beat.major;
      if (beat.age > LAG_LIMIT && !beat.major) { queue.splice(i--, 1); continue; }
      if (!free && !overdue) continue;
      queue.splice(i--, 1);
      start(beat);
      ids.forEach((id) => busy.add(id));
    }
    return speed;
  }

  // --- the vocabulary -----------------------------------------------------------
  const { effects: fx } = world;
  const up = (v, y) => v.clone().add(new THREE.Vector3(0, y, 0));

  function send(kind, fromId, toId, options = {}) {
    const a = world.get(fromId), b = world.get(toId);
    if (!b) return;
    const from = a ? a.handSpot() : up(world.centre, 0.3);
    if (a) a.gesture("give", 1.0);
    fx.fly(kind, from, b.tableSpot(), { lift: 0.3, dur: 0.85, ...options });
  }

  const PLAY = {
    discovery(e) {
      const requester = world.get(e.actor);
      if (!requester) return;
      const candidates = (e.payload.candidates ?? []).map((c) => world.get(c.agent_id)).filter(Boolean).slice(0, 6);
      requester.gesture("rise", 1.8);
      requester.speak();
      candidates.forEach((c, i) => after(0.2 + i * 0.22, () => {
        requester.lookAt(c.headSpot(), 0.3);
        fx.fly("token", requester.headSpot(), c.headSpot(), { mat: "dusk", dur: 0.45, lift: 0.2, linger: 0.1 });
      }));
      after(0.3 + candidates.length * 0.22, () => {
        const chosen = world.get(e.subject);
        if (!chosen) return;
        requester.lookAt(chosen.headSpot(), 1.2);
        chosen.lookAt(requester.headSpot(), 1.4);
        chosen.gesture("lean_in", 1.2);
      });
    },
    contract_opened(e) {
      send("letter", e.actor, e.subject, { onArrive: () => world.get(e.subject)?.gesture("read", 1.8) });
      world.get(e.actor)?.speak();
    },
    bond_locked(e) {
      world.get(e.subject)?.gesture("lean_in", 0.9);
      world.syncCoins(e.subject, e.payload.amount);
    },
    bond_released(e) { world.syncCoins(e.subject, 0); },
    work_submitted(e) {
      const worker = world.get(e.subject);
      if (!worker) return;
      worker.gesture("type", 1.1);
      after(0.7, () => {
        worker.gesture("give", 0.8);
        fx.fly("page", worker.handSpot(), up(worker.tableSpot(0.35), 0.01), { dur: 0.6, lift: 0.12, linger: 1.2 });
      });
    },
    verifier_assigned(e) {
      const auditor = world.get(e.payload.verifier_id);
      if (!auditor) return;
      send("page", e.subject, e.payload.verifier_id, { dur: 0.9 });
      auditor.visit("auditBooth", 6);
    },
    verification(e) {
      const auditor = world.get(e.actor);
      if (!auditor) return;
      auditor.speak();
      auditor.gesture("write", 0.8);
      after(0.8, () => auditor.gesture("stamp", 0.8));
      const passed = String(e.payload.verdict ?? e.payload.receipt?.verdict) === "PASS";
      after(1.25, () => fx.fly("token", auditor.handSpot(), up(auditor.headSpot(), 0.3),
        { mat: passed ? "moss" : "rust", dur: 0.5, lift: 0.05, linger: 0.9 }));
    },
    fraud_proof(e) {
      send("letter", e.actor, e.subject, { mat: "rust" });
      world.get(e.payload.accused_id)?.gesture("slump", 2.0);
    },
    blind_audit(e) {
      const votes = e.payload.votes ?? [];
      const booth = world.anchor("blindBooth");
      votes.forEach((vote, i) => {
        const voter = world.get(vote.auditor_id);
        voter?.visit("blindBooth", 6, i);
        const at = up(booth, 1.95).add(new THREE.Vector3((i - (votes.length - 1) / 2) * 0.16, 0, 0));
        after(0.7 + i * 0.3, () => fx.fly("token", up(booth, 1.3), at,
          { mat: vote.verdict === "PASS" ? "brass" : "rust", dur: 0.5, lift: 0.1, linger: 2.2 }));
      });
    },
    semantic_audit(e) {
      const subject = world.get(e.subject);
      if (!subject) return;
      const claims = (e.payload.claims ?? []).slice(0, 6);
      const base = up(subject.tableSpot(0.3), 0.32);
      fx.fly("page", base, base, { dur: 0.05, lift: 0, linger: 2.0 });
      claims.forEach((claim, i) => after(0.3 + i * 0.22, () => {
        const at = base.clone().add(new THREE.Vector3(0.13, 0.1 - i * 0.045, 0));
        const mat = claim.status === "contradicted" ? "rust" : claim.status === "supported" ? "moss" : "grey";
        fx.fly("token", base, at, { mat, dur: 0.3, lift: 0.05, linger: 1.2 });
      }));
    },
    settled(e) {
      const worker = world.get(e.subject);
      if (!worker) return;
      fx.fly("coin", up(world.centre, 0.05), worker.coinSpot(), { dur: 0.8, lift: 0.35, linger: 0.8, spin: 6 });
      worker.gesture("lean_in", 0.9);
      world.syncCoins(e.subject, 0);
    },
    review(e, beat) {
      for (let i = 0; i < Math.min(3, beat.count); i++) {
        send("token", e.actor, e.subject, { mat: e.payload.stars >= 4 ? "brass" : "grey", delay: i * 0.12, dur: 0.6 });
      }
    },
    vouch(e) {
      const p = e.payload;
      const voucher = world.get(p.voucher_id), newcomer = world.get(p.newcomer_id);
      if (!voucher || !newcomer) return;
      if (p.status === "burned") { fx.cut(`vouch:${p.voucher_id}:${p.newcomer_id}`); return; }
      voucher.gesture("shoulder", 1.6, newcomer.headSpot());
      newcomer.lookAt(voucher.headSpot(), 1.6);
      voucher.speak();
      after(0.5, () => {
        fx.fly("coin", voucher.coinSpot(), newcomer.coinSpot(), { dur: 0.7, lift: 0.3, linger: 0.4, spin: 6 });
        world.vouchCord(p.voucher_id, p.newcomer_id);
      });
    },
    slash(e) {
      const agent = world.get(e.subject);
      if (!agent) return;
      fx.sweep(`bond:${e.subject}`, world.centre);
      for (let i = 0; i < 5; i++) {
        fx.fly("coin", up(agent.coinSpot(), 0.02 * i), up(world.centre, 0.02), { dur: 0.7, lift: 0.3, delay: i * 0.05, spin: 5 });
      }
      agent.setSlashed(true);
      agent.gesture("slump", 3.0);
      const voucher = e.payload.newcomer_id ? null : world.voucherOf(e.subject);
      if (voucher) world.vouchCord(voucher, e.subject, { mat: "rust", ttl: 1.8 });
      world.everyoneLooksAt(agent, 1.4);
    },
    sybil_flagged(e) {
      const ids = (e.payload.members ?? String(e.subject).split(",")).filter((id) => world.get(id));
      ids.forEach((id, i) => {
        world.get(id).setFlagged(true);
        const next = ids[(i + 1) % ids.length];
        if (ids.length > 1) after(i * 0.12, () => world.thread(`ring:${id}`, id, next));
      });
      after(1.8, () => ids.forEach((id) => fx.cut(`ring:${id}`)));
    },
    quarantine(e) {
      const agent = world.get(e.subject);
      if (!agent) return;
      fx.sweep(`bond:${e.subject}`, world.centre);
      agent.gesture("slump", 0.8);
      after(0.6, () => agent.quarantine());
    },
    restore(e) {
      const agent = world.get(e.subject);
      agent?.setSlashed(false);
      agent?.restore();
    },
    security_rejected(e, beat) {
      const sill = up(world.anchor("door"), 1.1).add(world.forward("door").multiplyScalar(0.5));
      const from = sill.clone().add(world.forward("door").multiplyScalar(-0.5));
      fx.fly("letter", from, sill, { mat: "rust", dur: 0.6, lift: 0.1, linger: 0.15 });
      after(0.75, () => {
        for (let i = 0; i < Math.min(14, 4 + beat.count * 2); i++) {
          const to = sill.clone().add(new THREE.Vector3(Math.sin(i * 2.4) * 0.3, 0, Math.cos(i * 1.7) * 0.3));
          to.y = 0.02;
          fx.fly("shard", sill, to, { dur: 0.7, lift: 0.15, linger: 1.0, spin: 3 + (i % 4) });
        }
      });
    },
    canary(e) {
      const auditor = world.get(e.subject);
      if (!auditor) return;
      fx.fly("letter", up(auditor.headSpot(), 0.9), auditor.tableSpot(0.2), {
        mat: "grey", dur: 0.9, lift: 0, linger: 0.5,
        onArrive: () => {
          auditor.gesture("read", 1.0);
          fx.fly("token", auditor.tableSpot(0.2), up(auditor.headSpot(), 0.35),
            { mat: e.payload.caught ? "moss" : "rust", dur: 0.6, lift: 0, linger: 1.0, delay: 0.3 });
        },
      });
    },
    post(e) {
      const agent = world.get(e.actor);
      if (!agent) return;
      agent.gesture("write", 0.7);
      fx.fly("slip", agent.handSpot(), agent.tableSpot(-0.15), { dur: 0.5, lift: 0.15, linger: 1.0 });
    },
    failover(e) { world.get(e.subject)?.gesture("slump", 1.0); },
    agent_registered(e) { world.get(e.subject)?.speak(); },
  };

  return {
    push,
    update,
    get speed() { return speed; },
    get idle() { return !queue.length && !running.length; },
    busy: (id) => running.some((b) => b.ids.includes(id))
      || queue.some((b) => b.entry.subject === id || b.entry.actor === id),
    clear() { queue.length = running.length = timers.length = 0; speed = 1; },
    pending: () => queue.length,
  };
}
