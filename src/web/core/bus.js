// One tiny event bus. Panels and the 3D scene never import each other: they listen here.
//
//   snapshot      NetworkSnapshot plus `running`, after every refresh
//   history       LedgerEntry[] loaded at start or after a reset (do not animate these)
//   entry         one LedgerEntry, live (animate this)
//   run-start     { name }                 name: "teamwork" or an attack name
//   run-end       { name, result, error }  result is the API response, or null
//   select        { agentId }              null closes the inspector
//   inspect       { seq }                  open the Merkle proof of this ledger entry
//   scrub         { seq, state }           seq null means live again; state: see core/replay.js
//   view          { name }                 "office" | "table" | "graph"
//   kill          { active }

const listeners = new Map();

export function on(type, handler) {
  if (!listeners.has(type)) listeners.set(type, new Set());
  listeners.get(type).add(handler);
  return () => listeners.get(type).delete(handler);
}

export function emit(type, data) {
  for (const handler of listeners.get(type) ?? []) {
    try {
      handler(data);
    } catch (error) {
      console.error(`listener for "${type}" failed`, error);
    }
  }
}
