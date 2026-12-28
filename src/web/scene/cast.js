// The people of the Chamber: who sits where, how they move, and what they do about the ledger.
import * as THREE from "../vendor/three/three.module.js";
import { CSS2DObject } from "../vendor/three/addons/renderers/CSS2DRenderer.js";
import { emit, on } from "../core/bus.js";
import { followLedger } from "../core/replay.js";
import { createChoreographer } from "./choreography.js";
import { createEffects } from "./effects.js";
import { ANKLE, HIP_STAND, createBody, lookFor, makeBodyMaterial } from "./figure.js";

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const WALK_SPEED = 1.35; // metres per second
const STRIDE = 1.0; // metres per full gait cycle
const STAND_CLEAR = 0.14; // how far in front of the chair one stands up
const IDLE_BEFORE_DESK = 75;
const PARAMS = ["hipY", "hipZ", "lean", "twist", "roll", "headYaw", "headPitch",
  "lx", "ly", "lz", "rx", "ry", "rz", "flx", "fly", "flz", "frx", "fry", "frz"];
const FEET = new Set(["flx", "fly", "flz", "frx", "fry", "frz", "hipY"]);

const angleDelta = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b));

/** Critically damped approach: eases in and out, never overshoots. */
function damp(state, key, target, smooth, dt) {
  const omega = 2 / smooth;
  const x = omega * dt;
  const decay = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x);
  const change = state.value[key] - target;
  const temp = (state.speed[key] + omega * change) * dt;
  state.speed[key] = (state.speed[key] - omega * temp) * decay;
  state.value[key] = target + (change + temp) * decay;
}

export function createCast(stage) {
  const root = new THREE.Group();
  root.name = "cast";
  stage.scene.add(root);
  const effects = createEffects(root);
  const agents = new Map();
  const tableHeight = stage.table.height;
  const centre = stage.table.centre.clone();
  const seats = stage.anchors.seats;
  const seatRadius = Math.hypot(seats[0].position.x - centre.x, seats[0].position.z - centre.z);
  const walkRadius = seatRadius + 0.95;

  const sheet = document.createElement("link");
  sheet.rel = "stylesheet";
  sheet.href = new URL("./labels.css", import.meta.url).pathname;
  document.head.append(sheet);

  let snapshot = null, view = "office", selected = null, hovered = null;
  let replay = null, head = null, frozen = false, first = true, lastSeq = 0, quiet = 0, clock = 0;

  const anchorPoint = (name) => stage.anchors[name].getWorldPosition(V());
  const anchorForward = (name) => V(0, 0, 1).applyQuaternion(stage.anchors[name].getWorldQuaternion(new THREE.Quaternion()));

  // --- places -------------------------------------------------------------------
  function placeAt(kind, anchor, extra = {}) {
    const pos = anchor.getWorldPosition(V());
    pos.y = 0;
    const dir = V(0, 0, 1).applyQuaternion(anchor.getWorldQuaternion(new THREE.Quaternion()));
    return { kind, pos, yaw: Math.atan2(dir.x, dir.z), seated: false, seatHeight: anchor.userData.seatHeight ?? 0.47, ...extra };
  }
  const offset = (place, side, forward) => {
    const s = Math.sin(place.yaw), c = Math.cos(place.yaw);
    return V(place.pos.x + c * side + s * forward, 0, place.pos.z - s * side + c * forward);
  };
  const seatPlace = (i) => placeAt("seat", seats[i], { seated: true, index: i });
  const deskPlace = (i) => placeAt("desk", stage.anchors.desks[i % stage.anchors.desks.length], { seated: true, index: i });
  function wallPlace(i) {
    const angle = Math.PI * 0.62 + i * 0.19;
    const pos = V(Math.sin(angle) * (walkRadius + 0.9), 0, Math.cos(angle) * (walkRadius + 0.9));
    return { kind: "wall", pos, yaw: angle + Math.PI, seated: false, index: i };
  }
  function vaultPlace(i) {
    const base = placeAt("vault", stage.anchors.vault);
    base.pos = offset(base, (i % 3 - 1) * 0.42, (Math.floor(i / 3) % 3) * 0.34 - 0.1);
    base.index = i;
    return base;
  }
  function visitPlace(name, i) {
    const base = placeAt(name, stage.anchors[name]);
    if (name === "blindBooth") base.pos = offset(base, (i % 3 - 1) * 0.5, 0);
    return base;
  }
  const samePlace = (a, b) => a && b && a.kind === b.kind && a.pos.distanceTo(b.pos) < 0.05;

  // --- paths ----------------------------------------------------------------------
  /** Where one stands just clear of a place, then the way out to the walking circle. */
  function exitsOf(place) {
    if (place.kind === "seat") return [offset(place, 0, STAND_CLEAR), offset(place, 0.74, 0.06)];
    if (place.kind === "desk") return [offset(place, 0, -0.08), offset(place, 0.7, -0.15)];
    if (place.kind === "vault") return [place.pos.clone(), offset(place, 0, 1.0)];
    if (place.kind === "auditBooth" || place.kind === "blindBooth") return [place.pos.clone(), offset(place, 0, 1.1)];
    return [place.pos.clone()];
  }
  function route(from, fromPlace, to, jitter) {
    const points = [];
    if (fromPlace) points.push(...exitsOf(fromPlace));
    const start = points.at(-1) ?? from;
    const way = exitsOf(to).reverse();
    const end = way[0];
    const r = walkRadius + jitter;
    const a0 = Math.atan2(start.x, start.z);
    const delta = angleDelta(Math.atan2(end.x, end.z), a0);
    const steps = Math.ceil(Math.abs(delta) / 0.22);
    if (start.distanceTo(end) > 1.3) {
      for (let i = 0; i <= steps; i++) {
        const a = a0 + delta * (steps ? i / steps : 0);
        points.push(V(Math.sin(a) * r, 0, Math.cos(a) * r));
      }
    }
    points.push(...way);
    return points;
  }

  // --- one agent ----------------------------------------------------------------
  function createAgent(data) {
    const look = lookFor(data.card, new Set([...agents.values()].map((a) => a.look.outfitIndex)));
    const body = createBody(look);
    const node = new THREE.Group();
    node.name = data.card.agent_id;
    node.scale.setScalar(look.scale);
    node.add(body.mesh);
    root.add(node);

    const proxy = new THREE.Mesh(proxyGeometry, proxyMaterial);
    proxy.visible = false;
    proxy.userData.agentId = data.card.agent_id;
    node.add(proxy);

    const element = document.createElement("div");
    element.className = "cast-label";
    const name = document.createElement("span");
    name.className = "cast-name";
    const score = document.createElement("span");
    score.className = "cast-score";
    element.append(name, score);
    const label = new CSS2DObject(element);
    label.visible = false;
    node.add(label);

    const lamp = new THREE.Group();
    const foot = new THREE.Mesh(lampGeometry.foot, effects.mats.brass);
    const bulb = new THREE.Mesh(lampGeometry.bulb, lampMaterials.on);
    foot.position.y = 0.008;
    bulb.position.y = 0.032;
    lamp.add(foot, bulb);
    root.add(lamp);

    const agent = {
      id: data.card.agent_id, data, look, body, node, proxy, label, element, name, score, lamp, bulb,
      seat: null, desk: null, place: null, goal: null, mode: "idle", path: [], rising: 0, travelled: 0,
      state: { value: {}, speed: {} }, activity: null, attention: null, glance: { yaw: 0, pitch: 0, until: 0 },
      visitUntil: 0, visiting: null, slashed: false, flagged: false, vaulted: false, idleFor: 0, activeUntil: 0,
      pace: 0.9 + look.seed * 0.22, fade: null,
    };
    for (const key of PARAMS) { agent.state.value[key] = 0; agent.state.speed[key] = 0; }

    Object.assign(agent, {
      gesture(kind, dur, point) {
        agent.activity = { kind, until: clock + dur, start: clock, dur, point: point?.clone() };
        agent.activeUntil = clock + dur + 2;
        agent.idleFor = 0;
      },
      lookAt(point, dur) { agent.attention = { point: point.clone(), until: clock + dur }; },
      speak() {
        agent.activeUntil = clock + 3.5;
        agent.idleFor = 0;
        for (const other of agents.values()) {
          if (other !== agent && other.look.seed > 0.25) other.lookAt(agent.headSpot(), 1.2 + other.look.seed);
        }
      },
      headSpot: () => V(node.position.x, (agent.state.value.hipY + 0.73) * look.scale, node.position.z),
      handSpot: () => node.localToWorld(V(-0.1, agent.state.value.hipY + 0.28, 0.42)),
      tableSpot(side = 0) {
        const at = agent.home();
        if (at.kind === "seat" || at.kind === "desk") {
          const p = offset(at, -side, 0.56);
          p.y = tableHeight;
          return p;
        }
        return node.localToWorld(V(-side, 0.95, 0.35));
      },
      coinSpot: () => agent.tableSpot(0.24),
      home: () => (agent.vaulted ? vaultPlace(agent.vaultSlot)
        : agent.desked ? deskPlace(agent.desk)
          : agent.seat !== null ? seatPlace(agent.seat) : wallPlace(agent.wall)),
      visit(placeName, dur, i = 0) {
        if (agent.vaulted) return;
        agent.visiting = visitPlace(placeName, i);
        agent.visitUntil = clock + dur;
        agent.idleFor = 0;
        agent.activeUntil = clock + dur;
      },
      setSlashed(value) {
        agent.slashed = value;
        agent.flash = value ? 1.2 : 0;
        agent.activeUntil = clock + 3;
      },
      setFlagged(value) { agent.flagged = value; agent.activeUntil = clock + 4; },
      quarantine() {
        agent.vaultSlot ??= [...agents.values()].filter((a) => a.vaulted).length;
        agent.vaulted = true;
        agent.visiting = null;
        agent.escorted = true;
      },
      restore() { agent.vaulted = false; agent.vaultSlot = undefined; },
    });
    agents.set(agent.id, agent);
    return agent;
  }

  const proxyGeometry = new THREE.CylinderGeometry(0.28, 0.28, 1.75, 8).translate(0, 0.88, 0);
  const proxyMaterial = new THREE.MeshBasicMaterial();
  const lampGeometry = {
    foot: new THREE.CylinderGeometry(0.045, 0.055, 0.016, 20),
    bulb: new THREE.SphereGeometry(0.024, 14, 10),
  };
  const glow = (color, intensity) => new THREE.MeshStandardMaterial({
    color: "#1b1510", emissive: color, emissiveIntensity: intensity, roughness: 0.3,
  });
  const lampMaterials = { on: glow("#ffb865", 2.4), off: glow("#000000", 0), bad: glow("#d9603b", 3.2) };
  const selection = new THREE.Mesh(
    new THREE.TorusGeometry(0.46, 0.008, 8, 64).rotateX(Math.PI / 2),
    glow("#d2a24c", 1.6),
  );
  selection.visible = false;
  root.add(selection);

  function removeAgent(agent) {
    root.remove(agent.node, agent.lamp);
    agent.label.element.remove();
    agent.body.dispose();
    agents.delete(agent.id);
  }

  // --- seating ------------------------------------------------------------------
  function assign(agent) {
    const taken = (key) => new Set([...agents.values()].filter((a) => a !== agent && !a.vaulted).map((a) => a[key]));
    const free = (set, max) => Array.from({ length: max }, (_, i) => i).find((i) => !set.has(i)) ?? null;
    if (agent.seat === null) {
      // Spread a small group evenly around the table before filling the gaps.
      const order = [6, 3, 9, 5, 7, 2, 10, 4, 8, 1, 11, 0];
      const used = taken("seat");
      agent.seat = order.find((i) => i < seats.length && !used.has(i)) ?? null;
    }
    agent.desk ??= free(taken("desk"), stage.anchors.desks.length) ?? 0;
    if (agent.seat === null) agent.wall ??= free(taken("wall"), 40) ?? 0;
  }

  function teleport(agent, place) {
    agent.place = agent.goal = place;
    agent.path = [];
    agent.mode = "idle";
    agent.node.position.copy(place.pos);
    agent.node.rotation.y = place.yaw;
    const target = poseTargets(agent, 0);
    for (const key of PARAMS) { agent.state.value[key] = target[key]; agent.state.speed[key] = 0; }
  }

  function fadeTo(agent, place) {
    if (agent.fade) { agent.fade.material.dispose(); }
    const material = makeBodyMaterial();
    material.transparent = true;
    const original = agent.fade?.original ?? agent.body.mesh.material;
    agent.body.mesh.material = material;
    agent.fade = { t: 0, place, material, original, moved: false };
  }
  function stepFade(agent, dt) {
    const f = agent.fade;
    f.t += dt;
    if (f.t > 0.18 && !f.moved) { teleport(agent, f.place); f.moved = true; }
    f.material.opacity = Math.min(1, Math.abs(f.t - 0.18) / 0.18);
    if (f.t >= 0.36) {
      agent.body.mesh.material = f.original;
      f.material.dispose();
      agent.fade = null;
    }
  }

  function goTo(agent, place) {
    if (samePlace(agent.goal, place)) return;
    agent.goal = place;
    if (stage.reducedMotion) { fadeTo(agent, place); return; }
    const from = agent.node.position;
    const leaving = agent.mode === "walk" ? null : agent.place;
    agent.path = route(from, leaving, place, (agent.look.seed - 0.5) * 0.35);
    // Stand up before setting off.
    if (agent.mode !== "walk") agent.rising = leaving?.seated ? 0.75 : 0;
    agent.mode = "walk";
    agent.place = null;
  }

  // --- posing -------------------------------------------------------------------
  const pose = {};
  function hands(p, lx, ly, lz, rx = -lx, ry = ly, rz = lz) {
    p.lx = lx; p.ly = ly; p.lz = lz; p.rx = rx; p.ry = ry; p.rz = rz;
  }

  function poseTargets(agent, dt) {
    const p = pose;
    const { look, place } = agent;
    const s = look.scale;
    const t = clock * agent.pace + look.seed * 40;
    const seated = agent.mode !== "walk" && place?.seated;
    const seatHip = ((place?.seatHeight ?? 0.47) + 0.11) / s;
    const top = tableHeight / s + 0.045;
    p.breath = Math.sin(t * 1.5);
    p.twist = 0; p.roll = Math.sin(t * 0.23) * 0.012; p.headYaw = 0; p.headPitch = 0.04;
    p.flx = 0.11; p.frx = -0.11; p.fly = p.fry = ANKLE;

    if (seated) {
      p.hipY = seatHip; p.hipZ = 0; p.lean = 0.1 + p.breath * 0.006;
      p.flx = 0.13; p.frx = -0.13; p.flz = 0.4 + look.seed * 0.05; p.frz = 0.44 - look.seed * 0.07;
      const rest = Math.floor(look.seed * 7 + Math.floor((t + look.seed * 30) / 17)) % 3;
      if (rest === 0) hands(p, 0.17, top, 0.47);
      if (rest === 1) { hands(p, 0.045, top + 0.012, 0.49); p.ry += 0.022; }
      if (rest === 2) { hands(p, 0.17, top, 0.47, -0.11, seatHip + 0.09, 0.26); }
    } else {
      p.hipY = HIP_STAND - 0.006 + p.breath * 0.003; p.hipZ = 0; p.lean = 0.02;
      p.flz = 0.02; p.frz = -0.02;
      if (look.seed > 0.62 && look.role === "member") hands(p, 0.07, 0.9, -0.17);
      else hands(p, 0.25, 0.84, 0.035);
      if (place?.kind === "auditBooth") {
        hands(p, 0.14, 1.04, 0.36); p.headPitch = 0.34; p.lean = 0.14;
      }
    }

    // Idle glances.
    if (clock > agent.glance.until) {
      agent.glance.until = clock + 2.5 + Math.random() * 5;
      const away = Math.random() < 0.55;
      agent.glance.yaw = away ? (Math.random() - 0.5) * 1.1 : 0;
      agent.glance.pitch = away ? (Math.random() - 0.35) * 0.18 : 0;
    }
    p.headYaw = agent.glance.yaw;
    p.headPitch += agent.glance.pitch;

    const act = agent.activity && clock < agent.activity.until ? agent.activity : null;
    if (act && agent.mode !== "walk") {
      const k = (clock - act.start) / act.dur;
      const reachZ = seated ? 0.47 : 0.34;
      const y = seated ? top : 1.0;
      switch (act.kind) {
        case "type": {
          p.lean = 0.17; p.headPitch = 0.34; p.headYaw = 0;
          hands(p, 0.11, y + 0.012, reachZ);
          p.ly += Math.max(0, Math.sin(t * 15)) * 0.02; p.ry += Math.max(0, Math.sin(t * 15 + 2.4)) * 0.02;
          break;
        }
        case "write": {
          p.lean = 0.2; p.headPitch = 0.45; p.headYaw = -0.1;
          hands(p, 0.14, y, reachZ, -0.06 + Math.sin(t * 9) * 0.025, y + 0.015, reachZ + Math.cos(t * 13) * 0.012);
          break;
        }
        case "read": hands(p, 0.12, y + 0.2, reachZ - 0.1); p.headPitch = 0.3; p.headYaw = 0; break;
        case "lean_in": p.lean += 0.17; p.headPitch -= 0.08; break;
        case "give": p.rx = -0.08; p.ry = y + 0.14; p.rz = 0.66; p.lean += 0.14; p.twist = 0.15; break;
        case "raise": p.rx = -0.3; p.ry = seated ? 1.45 : 1.82; p.rz = 0.14; break;
        case "stamp": {
          const lift = k < 0.55 ? Math.sin((k / 0.55) * Math.PI / 2) : Math.max(0, 1 - (k - 0.55) / 0.12);
          p.rx = -0.12; p.ry = y + 0.03 + lift * 0.24; p.rz = reachZ - 0.02; p.headPitch = 0.34; p.lean += 0.08;
          break;
        }
        case "slump":
          p.lean = seated ? 0.3 : 0.16; p.headPitch = 0.55; p.headYaw = 0; p.roll = 0.03;
          if (seated) hands(p, 0.11, seatHip + 0.08, 0.27); else hands(p, 0.2, 0.83, 0.1);
          break;
        case "rise":
          p.hipY = HIP_STAND; p.hipZ = seated ? STAND_CLEAR : 0; p.lean = 0.04;
          p.flz = p.hipZ + 0.02; p.frz = p.hipZ - 0.02;
          hands(p, 0.25, 0.85, p.hipZ + 0.06);
          p.headYaw = Math.sin((clock - act.start) * 2.6) * 0.55;
          break;
        case "shoulder": {
          const local = agent.node.worldToLocal(act.point.clone());
          const reach = Math.min(1, 0.55 / Math.max(0.001, Math.hypot(local.x, local.z)));
          const side = local.x > 0 ? "l" : "r";
          p[`${side}x`] = local.x * reach; p[`${side}y`] = p.hipY + 0.36; p[`${side}z`] = local.z * reach;
          p.twist = THREE.MathUtils.clamp(Math.atan2(local.x, local.z), -0.6, 0.6);
          break;
        }
      }
    }

    const attention = agent.attention && clock < agent.attention.until ? agent.attention.point : null;
    if (attention && (!act || !["type", "write", "read", "slump", "stamp"].includes(act.kind))) {
      const dx = attention.x - agent.node.position.x, dz = attention.z - agent.node.position.z;
      const yaw = THREE.MathUtils.clamp(angleDelta(Math.atan2(dx, dz), agent.node.rotation.y), -1.25, 1.25);
      p.headYaw = yaw * 0.78;
      p.twist += yaw * 0.22;
      p.headPitch = THREE.MathUtils.clamp((p.hipY + 0.72 - attention.y) * 0.25, -0.3, 0.3);
    }
    if (agent.slashed && seated && !act) { p.lean += 0.1; p.headPitch += 0.2; }

    if (agent.mode === "walk") {
      if (agent.rising > 0) {
        p.hipY = HIP_STAND - 0.02; p.hipZ = STAND_CLEAR; p.lean = 0.28 * Math.min(1, agent.rising / 0.4);
        p.flz = p.frz = STAND_CLEAR + 0.02;
      } else {
        const phase = (agent.travelled / STRIDE) % 1;
        for (const [key, shift] of [["fl", 0], ["fr", 0.5]]) {
          const u = (phase + shift) % 1;
          // Stance: the foot moves back exactly as fast as the body moves forward.
          if (u < 0.55) { p[`${key}z`] = 0.275 - u * STRIDE; p[`${key}y`] = ANKLE; }
          else {
            const k = (u - 0.55) / 0.45;
            p[`${key}z`] = -0.275 + 0.55 * (k * k * (3 - 2 * k));
            p[`${key}y`] = ANKLE + Math.sin(Math.PI * k) * 0.1;
          }
        }
        p.flx = 0.085; p.frx = -0.085;
        p.hipY = 0.878 + 0.018 * Math.abs(Math.sin(phase * Math.PI * 2));
        p.hipZ = 0;
        p.lean = agent.escorted ? 0.14 : 0.06;
        const swing = Math.cos(phase * Math.PI * 2) * 0.17;
        hands(p, 0.25, 0.86, -swing, -0.25, 0.86, swing);
        p.twist = swing * 0.3; p.headYaw *= 0.3;
        p.headPitch = agent.escorted ? 0.42 : 0.03;
      }
    }
    return p;
  }

  // --- per frame ----------------------------------------------------------------
  function walk(agent, dt, boost) {
    if (agent.rising > 0) { agent.rising -= dt * boost; return; }
    let remaining = agent.path.reduce((sum, p, i) => sum + p.distanceTo(i ? agent.path[i - 1] : agent.node.position), 0);
    const speed = WALK_SPEED * agent.pace * Math.min(2, boost * Math.max(1, remaining / 7));
    let move = speed * dt * Math.min(1, 0.35 + remaining * 1.6);
    const position = agent.node.position;
    let heading = null;
    while (agent.path.length && move > 0) {
      const next = agent.path[0];
      const dx = next.x - position.x, dz = next.z - position.z;
      const d = Math.hypot(dx, dz);
      if (d > 0.02) heading = Math.atan2(dx, dz);
      const step = Math.min(d, move);
      if (d > 1e-4) { position.x += (dx / d) * step; position.z += (dz / d) * step; }
      agent.travelled += step;
      move -= step;
      remaining -= step;
      if (step >= d) agent.path.shift();
    }
    if (heading !== null) agent.node.rotation.y += angleDelta(heading, agent.node.rotation.y) * Math.min(1, dt * 9);
    if (!agent.path.length) {
      agent.mode = "idle";
      agent.place = agent.goal;
      agent.escorted = false;
    }
  }

  function decide(agent, choreographer) {
    if (agent.visiting && (clock > agent.visitUntil || agent.vaulted)) agent.visiting = null;
    const busy = choreographer.busy(agent.id);
    if (busy) agent.idleFor = 0;
    if (agent.desked && (busy || agent.activeUntil > clock)) agent.desked = false;
    const resident = agent.resident && !agent.vaulted && !agent.visiting && agent.seat !== null;
    if (resident && !agent.desked && agent.idleFor > IDLE_BEFORE_DESK + agent.look.seed * 90) {
      const away = [...agents.values()].filter((a) => a.desked).length;
      if (away < 2) agent.desked = true;
    }
    // Quarantine waits for its own beat, so the walk to the vault is seen.
    if (!replay && agent.data.status === "quarantined" && !agent.vaulted && !busy) agent.quarantine();
    goTo(agent, agent.visiting ?? agent.home());
  }

  function frame(rawDt) {
    if (frozen) { effects.update(0, 0); return; }
    const dt = Math.min(rawDt, 0.05);
    clock += dt;
    const speed = replay ? 1 : choreographer.update(dt);
    const boost = Math.min(1.8, speed);
    quiet = choreographer.idle ? quiet + dt : 0;
    for (const agent of agents.values()) {
      if (agent.fade) stepFade(agent, dt);
      if (!replay) {
        if (quiet > 0) agent.idleFor += dt;
        decide(agent, choreographer);
      }
      if (agent.mode === "walk") walk(agent, dt, boost);
      else if (agent.place) {
        const n = agent.node;
        n.rotation.y += angleDelta(agent.place.yaw, n.rotation.y) * Math.min(1, dt * 6);
      }
      const target = poseTargets(agent, dt);
      const walking = agent.mode === "walk" && agent.rising <= 0;
      for (const key of PARAMS) {
        const smooth = walking ? (FEET.has(key) ? 0.035 : 0.12)
          : (key === "headYaw" || key === "headPitch" ? 0.32 : 0.24) / boost;
        damp(agent.state, key, target[key], smooth, dt);
      }
      agent.state.value.breath = target.breath;
      agent.body.pose(agent.state.value);
      dress(agent, dt);
    }
    if (selected && agents.has(selected)) {
      selection.visible = true;
      selection.position.copy(agents.get(selected).node.position).setY(0.012);
    } else selection.visible = false;
    effects.update(dt * boost, dt);
    layoutLabels();
  }

  // --- labels: keep them apart and clear of the panels ------------------------------
  let panels = [], panelsAt = -1;
  const spot = V();
  function layoutLabels() {
    const box = canvas.getBoundingClientRect();
    if (clock - panelsAt > 0.4) {
      panelsAt = clock;
      panels = [...document.querySelectorAll(".bar, header.topbar, .dock, .inspector, #scrubber, .sheet")]
        .map((el) => el.getBoundingClientRect()).filter((r) => r.width && r.height);
    }
    const shown = [];
    for (const agent of agents.values()) {
      if (!agent.label.visible || !agent.node.visible) continue;
      agent.label.getWorldPosition(spot).project(stage.camera);
      // Measure only when the text changes: reading sizes every frame forces a page layout.
      const text = agent.element.textContent;
      if (agent.sized !== text && agent.element.offsetWidth) {
        agent.sized = text;
        agent.size = [agent.element.offsetWidth, agent.element.offsetHeight];
      }
      const [width, height] = agent.size ?? [130, 22];
      shown.push({
        agent, width, height, depth: spot.z,
        x: box.left + (spot.x + 1) * box.width / 2, y: box.top + (1 - spot.y) * box.height / 2,
        rank: agent.id === selected ? 0 : agent.id === hovered ? 1 : 2,
      });
    }
    shown.sort((a, b) => a.rank - b.rank || a.depth - b.depth);
    const placed = [];
    const hits = (r) => placed.find((o) => r.left < o.right + 4 && r.right > o.left - 4
      && r.top < o.bottom + 3 && r.bottom > o.top - 3);
    for (const item of shown) {
      const rect = { left: item.x - item.width / 2, right: item.x + item.width / 2 };
      let dy = 0, other = null;
      for (let i = 0; i < 6; i++) {
        rect.top = item.y - item.height / 2 + dy;
        rect.bottom = rect.top + item.height;
        other = hits(rect);
        if (!other) break;
        dy = other.top - item.height - 4 - (item.y - item.height / 2);
      }
      const covered = panels.some((p) => rect.left < p.right && rect.right > p.left && rect.top < p.bottom && rect.bottom > p.top);
      item.agent.element.style.visibility = covered || other ? "hidden" : "";
      item.agent.element.style.translate = `0px ${Math.round(dy)}px`;
      if (!covered && !other) placed.push(rect);
    }
  }

  /** Label, lamp and anything else that follows the body. */
  function dress(agent, dt) {
    const v = agent.state.value;
    agent.label.position.set(0, v.hipY + 1.0, v.hipZ);
    const show = agent.id === selected || agent.id === hovered || view === "table" || agent.activeUntil > clock;
    // CSS2DRenderer owns `display`; visibility of the object is what it obeys.
    agent.label.visible = show;
    agent.element.classList.toggle("is-bad", agent.slashed || agent.flagged || agent.vaulted);
    agent.element.classList.toggle("is-selected", agent.id === selected);
    const seatLamp = agent.seat !== null && !agent.vaulted;
    agent.lamp.visible = seatLamp;
    if (seatLamp) {
      const at = offset(seatPlace(agent.seat), 0.27, 0.66);
      agent.lamp.position.set(at.x, tableHeight, at.z);
    }
    agent.flash = Math.max(0, (agent.flash ?? 0) - dt);
    agent.bulb.material = agent.flash > 0 || agent.flagged ? lampMaterials.bad
      : agent.slashed ? lampMaterials.off : lampMaterials.on;
  }

  // --- stakes and cords, from data ------------------------------------------------
  function syncCoins(id, amount) {
    const agent = agents.get(id);
    if (agent) effects.setStack(`bond:${id}`, agent.coinSpot(), amount > 0 ? Math.max(1, amount / 3) : 0);
  }
  const atTable = (a) => !a.vaulted && a.mode !== "walk" && a.node.visible;
  function vouchCord(voucherId, newcomerId, options) {
    const a = agents.get(voucherId), b = agents.get(newcomerId);
    if (!a || !b || !atTable(a) || !atTable(b)) return;
    const at = (agent) => agent.coinSpot().add(V(0, 0.13, 0));
    effects.cord(`vouch:${voucherId}:${newcomerId}`, at(a), at(b), options);
  }

  function reconcileStakes() {
    if (!snapshot || replay) return;
    const wanted = new Set();
    const beating = (id) => choreographer.busy(id);
    for (const data of snapshot.agents) {
      const id = data.card.agent_id;
      if (beating(id)) { wanted.add(`bond:${id}`); continue; }
      if (data.locked_bond > 0) wanted.add(`bond:${id}`);
      syncCoins(id, data.locked_bond);
    }
    for (const vouch of snapshot.vouches ?? []) {
      const a = agents.get(vouch.voucher_id), b = agents.get(vouch.newcomer_id);
      if (!a || !b || vouch.status !== "active" || a.vaulted || b.vaulted) continue;
      const key = `stake:vouch:${a.id}:${b.id}`;
      wanted.add(key);
      effects.setStack(key, b.tableSpot(0.38), Math.max(1, vouch.collateral / 3));
    }
    for (const key of effects.stackKeys()) if (!wanted.has(key)) effects.setStack(key, V(), 0);
  }

  function describe(agent, reputation, status) {
    const note = status === "active" ? "" : ` ${status}`;
    agent.name.textContent = agent.data.card.display_name;
    agent.score.textContent = `${Number(reputation).toFixed(1).replace(/\.0$/, "")}${note}`;
  }

  // --- public -------------------------------------------------------------------
  function setSnapshot(next) {
    if (lastSeq && next.ledger_head_seq < lastSeq) reset();
    lastSeq = next.ledger_head_seq;
    snapshot = next;
    const present = new Set(next.agents.map((a) => a.card.agent_id));
    for (const agent of [...agents.values()]) if (!present.has(agent.id)) removeAgent(agent);
    for (const data of next.agents) {
      let agent = agents.get(data.card.agent_id);
      const fresh = !agent;
      if (fresh) agent = createAgent(data);
      agent.data = data;
      if (fresh) {
        agent.resident = first;
        if (data.status === "quarantined" && first) agent.quarantine();
        assign(agent);
        agent.escorted = false;
        if (first || stage.reducedMotion) teleport(agent, agent.home());
        else {
          // Newcomers come in through the door.
          const door = placeAt("door", stage.anchors.door);
          teleport(agent, door);
          agent.activeUntil = clock + 6;
        }
      }
      if (data.status !== "quarantined" && agent.vaulted && !choreographer.busy(agent.id)) {
        agent.restore();
        assign(agent);
      }
      if (!replay) describe(agent, data.reputation, data.status);
    }
    first = false;
    if (next.kill_switch_active !== frozen) freeze(next.kill_switch_active);
    applyHead();
    reconcileStakes();
    if (replay) showReplay();
  }

  function applyHead() {
    if (!head || replay) return;
    for (const agent of agents.values()) {
      if (choreographer.busy(agent.id)) continue;
      agent.slashed = Boolean(head.agents.get(agent.id)?.slashed);
      agent.flagged = head.flagged.has(agent.id);
    }
  }

  function freeze(active) {
    if (active === frozen) return;
    frozen = active;
    stage.setAlarm(active);
  }

  function reset() {
    choreographer.clear();
    effects.clear();
    for (const agent of [...agents.values()]) removeAgent(agent);
    first = true;
    lastSeq = 0;
    selected = hovered = null;
  }

  function play(entry) {
    lastSeq = Math.max(lastSeq, entry.seq);
    stage.ring.setCount?.(entry.seq);
    stage.ring.pulse?.(entry.seq, ringColour(entry.kind));
    if (!replay) choreographer.push(entry);
  }
  const ringColour = (kind) => (["slash", "quarantine", "sybil_flagged", "security_rejected", "fraud_proof", "kill_switch"]
    .includes(kind) ? stage.palette.rust : kind === "discovery" || kind === "post" ? stage.palette.dusk : stage.palette.brass);

  function showReplay() {
    effects.clear();
    let vault = 0;
    for (const agent of agents.values()) {
      const past = replay.agents.get(agent.id);
      agent.node.visible = Boolean(past);
      if (!past) { agent.lamp.visible = false; continue; }
      agent.slashed = past.slashed;
      agent.flagged = replay.flagged.has(agent.id);
      agent.vaulted = past.status === "quarantined";
      agent.vaultSlot = agent.vaulted ? vault++ : undefined;
      agent.visiting = null;
      agent.desked = false;
      agent.activity = agent.attention = null;
      if (!agent.vaulted) assign(agent);
      if (!samePlace(agent.goal, agent.home())) fadeTo(agent, agent.home());
      agent.goal = agent.home();
      describe(agent, past.reputation, past.status);
    }
    for (const vouch of replay.vouches) {
      const a = agents.get(vouch.voucher_id), b = agents.get(vouch.newcomer_id);
      if (vouch.status !== "active" || !a?.node.visible || !b?.node.visible || a.vaulted || b.vaulted) continue;
      effects.setStack(`stake:vouch:${a.id}:${b.id}`, b.tableSpot(0.38), Math.max(1, vouch.collateral / 3));
    }
  }

  function setReplay(state) {
    if (state) {
      if (!replay) choreographer.clear();
      replay = state;
      showReplay();
    } else if (replay) {
      replay = null;
      effects.clear();
      for (const agent of agents.values()) {
        agent.node.visible = true;
        agent.vaulted = false;
        agent.vaultSlot = undefined;
        if (agent.data.status === "quarantined") agent.quarantine();
        assign(agent);
        fadeTo(agent, agent.home());
        agent.goal = agent.home();
        describe(agent, agent.data.reputation, agent.data.status);
      }
      applyHead();
      reconcileStakes();
    }
  }

  function select(agentId) {
    selected = agentId;
    const agent = agents.get(agentId);
    if (agent) {
      agent.gesture("lean_in", 0.9);
      stage.flyTo(agent.node);
      for (const vouch of snapshot?.vouches ?? []) {
        if (vouch.status === "active" && [vouch.voucher_id, vouch.newcomer_id].includes(agentId)) {
          vouchCord(vouch.voucher_id, vouch.newcomer_id, { ttl: 4 });
        }
      }
    }
  }

  // --- world seen by the choreographer --------------------------------------------
  const choreographer = createChoreographer({
    effects, centre: centre.clone().setY(tableHeight),
    get: (id) => agents.get(id),
    anchor: anchorPoint,
    forward: anchorForward,
    freeze, syncCoins, vouchCord,
    voucherOf: (id) => snapshot?.vouches.find((v) => v.newcomer_id === id)?.voucher_id,
    thread(key, a, b) {
      const from = agents.get(a), to = agents.get(b);
      if (!from || !to || from.vaulted || to.vaulted) return;
      effects.cord(key, from.headSpot().add(V(0, 0.22, 0)), to.headSpot().add(V(0, 0.22, 0)),
        { mat: "rust", sag: -0.3, ttl: 2 });
    },
    everyoneLooksAt(target, seconds) {
      for (const agent of agents.values()) if (agent !== target) agent.lookAt(target.headSpot(), seconds + agent.look.seed);
    },
  });

  // --- input ----------------------------------------------------------------------
  const canvas = stage.renderer.domElement;
  const ray = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  function pick(event) {
    const box = canvas.getBoundingClientRect();
    pointer.set(((event.clientX - box.left) / box.width) * 2 - 1, -((event.clientY - box.top) / box.height) * 2 + 1);
    ray.setFromCamera(pointer, stage.camera);
    const targets = [...agents.values()].filter((a) => a.node.visible).map((a) => a.proxy);
    return ray.intersectObjects(targets, false)[0]?.object.userData.agentId ?? null;
  }
  let down = null, moved = 0;
  const onDown = (e) => { down = [e.clientX, e.clientY]; };
  const onUp = (e) => {
    if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 6) {
      const id = pick(e);
      if (id) emit("select", { agentId: id });
    }
    down = null;
  };
  const onMove = (e) => {
    if (down || performance.now() - moved < 60) return;
    moved = performance.now();
    hovered = pick(e);
    canvas.style.cursor = hovered ? "pointer" : "";
  };
  canvas.addEventListener("pointerdown", onDown);
  canvas.addEventListener("pointerup", onUp);
  canvas.addEventListener("pointermove", onMove);

  const off = [
    on("view", ({ name }) => { view = name; }),
    on("history", (entries) => {
      if (!entries.length || entries.at(-1).seq < lastSeq) reset();
    }),
    followLedger((ledger) => { head = ledger.head(); applyHead(); }),
    stage.onFrame(frame),
  ];

  return {
    setSnapshot, play, select, setReplay,
    /** Read-only numbers for checking pacing and placement by hand. */
    debug: () => ({
      pending: choreographer.pending(), speed: choreographer.speed, effects: effects.group.children.length,
      agents: [...agents.values()].map((a) => [a.id, a.mode, a.place?.kind ?? a.goal?.kind, a.seat]),
    }),
    dispose() {
      off.forEach((stop) => stop());
      canvas.removeEventListener("pointerdown", onDown);
      canvas.removeEventListener("pointerup", onUp);
      canvas.removeEventListener("pointermove", onMove);
      for (const agent of [...agents.values()]) removeAgent(agent);
      effects.dispose();
      root.remove(selection);
      stage.scene.remove(root);
      sheet.remove();
      proxyGeometry.dispose();
      proxyMaterial.dispose();
      Object.values(lampGeometry).forEach((g) => g.dispose());
      Object.values(lampMaterials).forEach((m) => m.dispose());
      selection.geometry.dispose();
      selection.material.dispose();
    },
  };
}
