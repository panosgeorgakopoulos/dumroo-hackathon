import { on } from "../core/bus.js";
import { createStage } from "./stage.js";

export async function mountScene(host) {
  const stage = createStage(host);
  let cast = null;
  try {
    const module = await import("./cast.js");
    cast = module.createCast(stage);
  } catch (error) {
    // The room still works without its people.
    console.error("cast unavailable", error);
  }
  const off = [
    on("snapshot", (snapshot) => cast?.setSnapshot(snapshot)),
    on("entry", (entry) => cast?.play(entry)),
    on("select", ({ agentId }) => cast?.select(agentId)),
    on("scrub", ({ seq, state }) => cast?.setReplay(seq === null ? null : state)),
    on("view", ({ name }) => name !== "graph" && stage.flyTo(name)),
    on("kill", ({ active }) => stage.setAlarm(active)),
  ];
  const observer = new ResizeObserver(() => stage.resize());
  observer.observe(host);
  return {
    stage,
    setView: (name) => stage.flyTo(name),
    resize: () => stage.resize(),
    dispose() {
      off.forEach((stop) => stop());
      observer.disconnect();
      cast?.dispose();
      stage.dispose();
    },
  };
}
