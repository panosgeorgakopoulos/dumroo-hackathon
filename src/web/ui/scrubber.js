// Time travel bar: the whole ledger as a density track, with a handle that replays it.

import { emit, on } from "../core/bus.js";
import { el, clock, number } from "../core/dom.js";
import { followLedger } from "../core/replay.js";

const RATE = 3; // entries per second at 1x
const SPEEDS = [1, 4, 16];
const PAGE_STEP = 20;

// meaning -> [css colour variable, fallback, height share]. Height repeats the meaning
// so the track reads without colour.
const TONES = {
  harm: ["--rust", "#d9603b", 1],
  proof: ["--brass", "#d2a24c", 0.68],
  message: ["--dusk", "#6f9fc0", 0.46],
  quiet: ["--ash", "#9aa5a6", 0.24],
};
const RANK = ["quiet", "message", "proof", "harm"];
const KIND_TONE = {
  slash: "harm", quarantine: "harm", sybil_flagged: "harm", security_rejected: "harm",
  lease_revoked: "harm", kill_switch: "harm",
  fraud_proof: "proof", settled: "proof", verification: "proof", blind_audit: "proof",
  semantic_audit: "proof", canary: "proof",
  discovery: "message", contract_opened: "message", work_submitted: "message", review: "message",
  post: "message", bid: "message", verifier_assigned: "message",
};

const words = (text) => String(text ?? "").replaceAll("_", " ");

const CAPTIONS = {
  genesis: (e, p) => `${e.subject} joined with reputation ${number(p.reputation)}.`,
  agent_registered: (e) => `${e.subject} published a signed profile.`,
  owner_registered: (e) => `Owner ${e.subject} registered a key.`,
  lease_issued: (e) => `${e.subject} received a time-limited permission.`,
  lease_revoked: (e) => `${e.subject} had its permission revoked.`,
  discovery: (e) => `${e.actor} chose ${e.subject} for a job.`,
  contract_opened: (e) => `${e.actor} hired ${e.subject}.`,
  bond_locked: (e, p) => `${e.subject} put ${number(p.amount)} reputation at stake.`,
  bond_released: (e, p) => `${e.subject} got its stake of ${number(p.amount)} back.`,
  work_submitted: (e) => `${e.actor} delivered its work.`,
  verifier_assigned: (e, p) => `${p.verifier_id} was asked to check ${e.subject}.`,
  verification: (e) => `${e.actor} checked the work of ${e.subject}.`,
  blind_audit: (e, p) => `A blind audit of ${e.subject} ended: ${words(p.final_verdict)}.`,
  semantic_audit: (e, p) => `The lesson claims of ${e.subject} were checked: ${words(p.status)}.`,
  canary: (e, p) => `${e.subject} answered a planted test ${p.caught ? "wrongly" : "correctly"}.`,
  fraud_proof: (e, p) => `Fraud proven against ${p.accused_id ?? e.subject}.`,
  settled: (e, p) => `The contract with ${e.subject} closed: ${words(p.verdict)}.`,
  reputation: (e, p) => `${e.subject} went from ${number(p.before)} to ${number(p.after)}.`,
  review: (e, p) => `${e.actor} gave ${e.subject} ${p.stars} of 5 stars.`,
  vouch: (e, p) => (p.status === "active" ? `${p.voucher_id} vouched for ${p.newcomer_id}.`
    : `A vouch of ${e.subject} was ${words(p.status)}.`),
  vouch_policy: (e) => `${e.subject} set its vouching limits.`,
  bid: (e) => `${e.actor} bid for a job.`,
  slash: (e, p) => `${e.subject} lost ${number(p.amount)} reputation.`,
  sybil_flagged: (e, p) => `Caught a ring reviewing itself: ${(p.members ?? []).join(", ")}.`,
  security_rejected: (e, p) => `Refused a message claiming to be from ${p.claimed_sender}.`,
  failover: (e) => `Replacing ${e.subject}.`,
  kill_switch: (e, p) => (p.active ? "A human stopped all agents." : "A human released the kill switch."),
  quarantine: (e) => `${e.subject} was quarantined.`,
  restore: (e) => `${e.subject} was restored.`,
  scope_changed: (e) => `Limits changed for ${e.subject}.`,
  post: (e) => `${e.actor} posted a message.`,
  workflow: (e, p) => `Work with ${e.subject} ${words(p.event)}.`,
  attack_report: (e, p) => `Attack "${e.subject}" ${p.defended ? "was blocked" : "was not blocked"}.`,
};

const caption = (entry) => CAPTIONS[entry.kind]?.(entry, entry.payload) ?? `${words(entry.kind)}: ${entry.subject}.`;

export function mountScrubber(host) {
  let replay = null;
  let index = null; // position in replay.entries while travelling; null means live
  let timer = null;
  let speed = 1;

  const playButton = el("button", { type: "button", class: "scrub-play", "aria-label": "Play the ledger" }, "Play");
  const speedButton = el("button", { type: "button", class: "scrub-speed", "aria-label": "Playback speed 1x" }, "1x");
  const canvas = el("canvas", { "aria-hidden": "true" });
  const handle = el("span", { class: "scrub-handle", "aria-hidden": "true" });
  const track = el("div", {
    class: "scrub-track", role: "slider", tabindex: 0, "aria-label": "Ledger timeline",
    "aria-valuemin": 0, "aria-valuemax": 0, "aria-valuenow": 0,
  }, canvas, handle);
  const text = el("p", { class: "scrub-caption" }, "Waiting for the ledger.");
  const stamp = el("span", { class: "scrub-stamp" });
  const inspect = el("button", { type: "button", class: "scrub-proof" }, "Show proof");
  const live = el("button", { type: "button", class: "scrub-live", disabled: "" }, "Back to live");

  host.classList.add("scrubber");
  host.replaceChildren(
    el("div", { class: "scrub-row" }, playButton, speedButton, track),
    el("div", { class: "scrub-info" }, text, stamp, inspect, live));

  const count = () => replay?.entries.length ?? 0;

  function drawTrack() {
    const width = track.clientWidth;
    const height = track.clientHeight;
    if (!width || !height) return;
    const ratio = Math.min(devicePixelRatio || 1, 2);
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    const context = canvas.getContext("2d");
    context.scale(ratio, ratio);
    const style = getComputedStyle(host);
    const colour = (tone) => style.getPropertyValue(TONES[tone][0]).trim() || TONES[tone][1];
    const total = count();
    if (!total) return;
    const columns = Math.min(total, Math.floor(width / 3));
    const tones = new Array(columns).fill(0);
    replay.entries.forEach((entry, i) => {
      const column = Math.floor((i * columns) / total);
      tones[column] = Math.max(tones[column], RANK.indexOf(KIND_TONE[entry.kind] ?? "quiet"));
    });
    const step = width / columns;
    tones.forEach((rank, column) => {
      const tone = RANK[rank];
      const tall = Math.max(TONES[tone][2] * (height - 6), 3);
      context.fillStyle = colour(tone);
      context.globalAlpha = tone === "quiet" ? 0.45 : 0.9;
      context.fillRect(column * step, (height - tall) / 2, Math.max(Math.min(step - 1, 6), 1), tall);
    });
  }

  function showPosition() {
    const total = count();
    const at = index ?? total - 1;
    const entry = replay?.entries[at];
    handle.hidden = !entry;
    inspect.hidden = !entry;
    live.disabled = index === null;
    host.classList.toggle("travelling", index !== null);
    if (!entry) {
      text.textContent = "The ledger is empty. Run a scenario to fill it.";
      stamp.textContent = "";
      return;
    }
    handle.style.left = `${((at + 0.5) / total) * 100}%`;
    text.textContent = caption(entry);
    stamp.textContent = `${index === null ? "Live" : "Replay"} · ${clock(entry.timestamp)} · ${entry.seq} of ${replay.entries.at(-1).seq}`;
    track.setAttribute("aria-valuemin", replay.entries[0].seq);
    track.setAttribute("aria-valuemax", replay.entries.at(-1).seq);
    track.setAttribute("aria-valuenow", entry.seq);
    track.setAttribute("aria-valuetext", `Entry ${entry.seq}: ${text.textContent}`);
  }

  function goTo(target) {
    if (!count()) return;
    index = Math.max(0, Math.min(Math.round(target), count() - 1));
    const { seq } = replay.entries[index];
    showPosition();
    emit("scrub", { seq, state: replay.at(seq) });
  }

  function pause() {
    clearInterval(timer);
    timer = null;
    playButton.textContent = "Play";
    playButton.setAttribute("aria-label", "Play the ledger");
  }

  function goLive() {
    pause();
    if (index === null) return;
    index = null;
    showPosition();
    emit("scrub", { seq: null, state: null });
  }

  function play() {
    if (!count()) return;
    if (index === null || index >= count() - 1) goTo(0);
    playButton.textContent = "Pause";
    playButton.setAttribute("aria-label", "Pause playback");
    timer = setInterval(() => {
      if (index === null || index >= count() - 1) goLive();
      else goTo(index + 1);
    }, 1000 / (RATE * speed));
  }

  playButton.addEventListener("click", () => (timer ? pause() : play()));
  speedButton.addEventListener("click", () => {
    speed = SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length];
    speedButton.textContent = `${speed}x`;
    speedButton.setAttribute("aria-label", `Playback speed ${speed}x`);
    if (timer) {
      pause();
      play();
    }
  });
  live.addEventListener("click", goLive);
  inspect.addEventListener("click", () => {
    const entry = replay.entries[index ?? count() - 1];
    if (entry) emit("inspect", { seq: entry.seq });
  });

  const fromPointer = (event) => {
    const box = track.getBoundingClientRect();
    goTo(Math.floor(((event.clientX - box.left) / box.width) * count()));
  };
  track.addEventListener("pointerdown", (event) => {
    pause();
    track.setPointerCapture(event.pointerId);
    track.focus();
    fromPointer(event);
  });
  track.addEventListener("pointermove", (event) => {
    if (track.hasPointerCapture(event.pointerId)) fromPointer(event);
  });
  track.addEventListener("keydown", (event) => {
    const at = index ?? count() - 1;
    const moves = {
      ArrowLeft: at - 1, ArrowDown: at - 1, ArrowRight: at + 1, ArrowUp: at + 1,
      PageDown: at - PAGE_STEP, PageUp: at + PAGE_STEP, Home: 0, End: count() - 1,
    };
    if (!(event.key in moves)) return;
    event.preventDefault();
    event.stopPropagation();
    pause();
    if (event.key === "End") goLive();
    else goTo(moves[event.key]);
  });

  new ResizeObserver(drawTrack).observe(track);
  followLedger((next) => {
    const restarted = replay && next !== replay;
    replay = next;
    if (restarted && index !== null) goLive(); // the history it pointed into is gone
    drawTrack();
    showPosition();
  });
  on("history", () => index === null || goLive());
}
