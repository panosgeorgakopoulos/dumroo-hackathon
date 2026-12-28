// The one copy of server state. It polls the snapshot, follows the ledger stream and tells
// everyone else through the bus.

import { api } from "./api.js";
import { emit } from "./bus.js";

const REFRESH_DELAY_MS = 150;
const POLL_MS = 4000; // catches changes that write no ledger entry, such as tampering
const PAGE = 5000; // the server's largest page
const KEEP = 2000;

export const store = {
  snapshot: null,
  verification: null,
  entries: [], // ledger entries, oldest first
  busy: false, // a run started from this page is in flight
};

export const lastSeq = () => store.entries.at(-1)?.seq ?? 0;
export const findAgent = (id) => store.snapshot?.agents.find((a) => a.card.agent_id === id);
export const isRunning = () => store.busy || Boolean(store.snapshot?.running);

let timer = null;
let source = null;
let halted = false;
let generation = 0; // drops the answer of a history load that a newer one replaced

export function notify(message) {
  const notice = document.getElementById("notice");
  notice.textContent = message;
  notice.hidden = !message;
}

export async function refresh() {
  try {
    [store.snapshot, store.verification] = await Promise.all([
      api("/api/state"),
      api("/api/ledger/verify"),
    ]);
  } catch (error) {
    emit("offline", { message: error.message });
    return;
  }
  emit("snapshot", store.snapshot);
  if (store.snapshot.kill_switch_active !== halted) {
    halted = store.snapshot.kill_switch_active;
    emit("kill", { active: halted });
  }
}

export function scheduleRefresh() {
  clearTimeout(timer);
  timer = setTimeout(refresh, REFRESH_DELAY_MS);
}

// Runs a user action, reports a failure in plain words, then reloads the state.
export async function act(action) {
  notify("");
  try {
    await action();
  } catch (error) {
    notify(error.message);
  }
  await refresh();
}

function receive(entry) {
  if (entry.seq <= lastSeq()) return;
  store.entries.push(entry);
  if (store.entries.length > KEEP) store.entries.shift();
  emit("entry", entry);
  scheduleRefresh();
}

export async function loadHistory() {
  const mine = ++generation;
  source?.close();
  store.entries = [];
  try {
    let page;
    let after = 0;
    let all = [];
    do {
      page = await api(`/api/ledger?after_seq=${after}&limit=${PAGE}`);
      all = all.concat(page).slice(-KEEP);
      after = page.at(-1)?.seq ?? after;
    } while (page.length === PAGE);
    if (mine !== generation) return;
    store.entries = all;
  } catch (error) {
    emit("offline", { message: error.message });
    setTimeout(() => mine === generation && loadHistory(), POLL_MS);
    return;
  }
  emit("history", store.entries);
  source = new EventSource(`/api/events?after_seq=${lastSeq()}`);
  source.onmessage = (message) => receive(JSON.parse(message.data));
  source.addEventListener("reset", () => {
    emit("select", { agentId: null });
    loadHistory().then(refresh);
  });
  source.onerror = scheduleRefresh;
}

export function start() {
  loadHistory().then(refresh);
  setInterval(refresh, POLL_MS);
}
