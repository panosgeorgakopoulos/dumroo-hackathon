// Small physical things that move: letters, pages, tokens, coins, cords and dust. All pooled.
import * as THREE from "../vendor/three/three.module.js";

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const ease = (k) => (k < 0.5 ? 4 * k * k * k : 1 - (-2 * k + 2) ** 3 / 2);
const MAX_COINS = 320;

export function createEffects(parent) {
  const group = new THREE.Group();
  group.name = "cast-effects";
  parent.add(group);
  const std = (color, roughness, metalness = 0, glow = 0) =>
    new THREE.MeshStandardMaterial({ color, roughness, metalness, emissive: color, emissiveIntensity: glow });
  const mats = {
    paper: std("#e6dfcd", 0.85, 0, 0.12), brass: std("#d2a24c", 0.32, 0.85, 0.12),
    grey: std("#8f989a", 0.4, 0.7), rust: std("#c4522f", 0.55, 0.2, 0.45), moss: std("#7fae7a", 0.6, 0.1, 0.3),
    dusk: std("#6f9fc0", 0.6, 0.1, 0.45), ink: std("#3a4046", 0.7), cord: std("#d2a24c", 0.45, 0.6, 0.35),
  };
  const box = (w, h, d) => new THREE.BoxGeometry(w, h, d);
  const disc = (r, h) => new THREE.CylinderGeometry(r, r, h, 20);
  const geo = {
    letter: box(0.2, 0.014, 0.13), seal: disc(0.026, 0.008), page: box(0.19, 0.005, 0.26),
    line: box(0.14, 0.003, 0.012), token: disc(0.042, 0.016), shard: box(0.085, 0.006, 0.06),
    slip: box(0.09, 0.004, 0.11), coin: disc(0.04, 0.012),
  };

  const build = {
    letter: (mat) => {
      const m = new THREE.Mesh(geo.letter, mats.paper);
      const seal = new THREE.Mesh(geo.seal, mats[mat ?? "brass"]);
      seal.position.y = 0.01;
      m.add(seal);
      return m;
    },
    page: () => {
      const m = new THREE.Mesh(geo.page, mats.paper);
      for (let i = 0; i < 5; i++) {
        const line = new THREE.Mesh(geo.line, mats.ink);
        line.position.set(0, 0.004, -0.08 + i * 0.038);
        m.add(line);
      }
      return m;
    },
    token: (mat) => new THREE.Mesh(geo.token, mats[mat ?? "brass"]),
    shard: () => new THREE.Mesh(geo.shard, mats.paper),
    slip: (mat) => new THREE.Mesh(geo.slip, mats[mat ?? "paper"]),
    coin: () => new THREE.Mesh(geo.coin, mats.brass),
  };
  const pool = new Map();
  const live = new Set();

  function take(kind, mat) {
    const key = `${kind}:${mat ?? ""}`;
    const mesh = pool.get(key)?.pop() ?? build[kind](mat);
    mesh.userData.key = key;
    mesh.scale.setScalar(1);
    mesh.rotation.set(0, 0, 0);
    mesh.castShadow = true;
    group.add(mesh);
    return mesh;
  }
  function give(mesh) {
    group.remove(mesh);
    const key = mesh.userData.key;
    if (!pool.has(key)) pool.set(key, []);
    pool.get(key).push(mesh);
  }

  /** Carry one object along an arc, rest a moment, shrink away. */
  function fly(kind, from, to, { mat, dur = 0.8, lift = 0.25, linger = 0.5, delay = 0, spin = 0, onArrive } = {}) {
    if (live.size > 140) { onArrive?.(); return null; }
    const mesh = take(kind, mat);
    const item = { mesh, from: from.clone(), to: to.clone(), dur, lift, linger, t: -delay, spin, onArrive };
    mesh.position.copy(from);
    mesh.visible = delay <= 0;
    live.add(item);
    return item;
  }

  function stepFlights(dt) {
    for (const f of live) {
      f.t += dt;
      if (f.t < 0) continue;
      f.mesh.visible = true;
      const k = Math.min(1, f.t / f.dur);
      f.mesh.position.lerpVectors(f.from, f.to, ease(k));
      f.mesh.position.y += Math.sin(Math.PI * k) * f.lift;
      f.mesh.rotation.y = f.spin * ease(k);
      f.mesh.rotation.x = f.spin ? Math.sin(Math.PI * k) * 0.5 : 0;
      if (k === 1 && f.onArrive) { const done = f.onArrive; f.onArrive = null; done(); }
      const after = f.t - f.dur - f.linger;
      if (after > 0) {
        f.mesh.scale.setScalar(Math.max(0.001, 1 - after / 0.3));
        if (after >= 0.3) { live.delete(f); give(f.mesh); }
      }
    }
  }

  // --- coin stacks: the amount at stake, drawn from data -----------------------
  const coins = new THREE.InstancedMesh(geo.coin, mats.brass, MAX_COINS);
  coins.castShadow = true;
  coins.frustumCulled = false;
  coins.count = 0;
  group.add(coins);
  const stacks = new Map(); // key -> { at, n, age: number[] }
  const dummy = new THREE.Object3D();

  function setStack(key, at, n) {
    n = Math.max(0, Math.min(14, Math.round(n)));
    let s = stacks.get(key);
    if (!s) { if (!n) return; stacks.set(key, (s = { at: at.clone(), ages: [] })); }
    s.at.copy(at);
    while (s.ages.length < n) s.ages.push(-0.06 * s.ages.length);
    s.ages.length = n;
    if (!n) stacks.delete(key);
  }

  function stepCoins(dt) {
    let i = 0;
    for (const s of stacks.values()) {
      s.ages.forEach((age, level) => {
        if (i >= MAX_COINS) return;
        s.ages[level] = age + dt;
        const k = Math.min(1, Math.max(0, age + dt) / 0.35);
        const pile = Math.floor(level / 7);
        dummy.position.set(s.at.x + pile * 0.09, s.at.y + 0.007 + (level % 7) * 0.0128 + (1 - k * k) * 0.25,
          s.at.z + ((level * 37) % 5 - 2) * 0.0014);
        dummy.scale.setScalar(age + dt < 0 ? 0 : 1);
        dummy.updateMatrix();
        coins.setMatrixAt(i++, dummy.matrix);
      });
    }
    coins.count = i;
    coins.instanceMatrix.needsUpdate = true;
  }

  /** Slashed coins: scattered off towards the centre of the table. */
  function sweep(key, toward) {
    const s = stacks.get(key);
    if (!s) return;
    s.ages.forEach((_, level) => {
      const from = s.at.clone().add(V(0, 0.012 * level, 0));
      const to = from.clone().lerp(toward, 0.65);
      to.y = toward.y;
      to.x += ((level * 53) % 11 - 5) * 0.03;
      to.z += ((level * 29) % 11 - 5) * 0.03;
      fly("coin", from, to, { dur: 0.7, lift: 0.18, linger: 0.35, delay: level * 0.03, spin: 4 });
    });
    stacks.delete(key);
  }

  // --- cords and threads ------------------------------------------------------
  const cords = new Map(); // key -> { mesh, a, b, mat, dying, glow }

  function curve(a, b, sag) {
    const mid = a.clone().lerp(b, 0.5);
    mid.y += sag;
    return new THREE.QuadraticBezierCurve3(a, mid, b);
  }
  function cord(key, a, b, { mat = "cord", sag = -0.1, ttl = 2.6 } = {}) {
    const old = cords.get(key);
    if (old && !old.dying && old.a.distanceTo(a) < 0.02 && old.b.distanceTo(b) < 0.02 && old.mat === mat) {
      old.ttl = ttl;
      return;
    }
    if (old) drop(key);
    const geometry = new THREE.TubeGeometry(curve(a.clone(), b.clone(), sag), 40, mat === "rust" ? 0.004 : 0.005, 6);
    const mesh = new THREE.Mesh(geometry, mats[mat]);
    mesh.geometry.setDrawRange(0, 0);
    group.add(mesh);
    cords.set(key, { mesh, a: a.clone(), b: b.clone(), mat, ttl, grow: 0, dying: false });
  }
  function drop(key) {
    const c = cords.get(key);
    if (!c) return;
    group.remove(c.mesh);
    c.mesh.geometry.dispose();
    cords.delete(key);
  }
  function cut(key) {
    const c = cords.get(key);
    if (c) c.dying = true;
  }
  function stepCords(dt) {
    for (const [key, c] of cords) {
      const total = c.mesh.geometry.index.count;
      if ((c.ttl -= dt) <= 0) c.dying = true;
      c.grow = Math.max(0, Math.min(1, c.grow + (c.dying ? -dt * 1.4 : dt * 1.6)));
      // Segments are 6 faces of 6 indices: always reveal whole rings.
      c.mesh.geometry.setDrawRange(0, Math.floor(c.grow * (total / 36)) * 36);
      if (c.dying) c.mesh.position.y -= dt * 0.25;
      if (c.dying && c.grow === 0) drop(key);
    }
  }

  // --- dust in the light over the table ---------------------------------------
  const count = 160;
  const seeds = Float32Array.from({ length: count * 3 }, (_, i) => ((Math.sin(i * 91.7) * 43758.5) % 1 + 1) % 1);
  const dustGeometry = new THREE.BufferGeometry();
  dustGeometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(count * 3), 3));
  const dustMaterial = new THREE.PointsMaterial({
    color: "#ffd9a0", size: 0.009, transparent: true, opacity: 0.4, depthWrite: false, blending: THREE.AdditiveBlending,
  });
  const dust = new THREE.Points(dustGeometry, dustMaterial);
  dust.frustumCulled = false;
  group.add(dust);
  let clock = 0;
  function stepDust(dt) {
    clock += dt;
    const p = dustGeometry.attributes.position;
    for (let i = 0; i < count; i++) {
      const [a, b, c] = [seeds[i * 3], seeds[i * 3 + 1], seeds[i * 3 + 2]];
      const r = Math.sqrt(a) * 2.1, angle = b * Math.PI * 2 + clock * 0.015 * (c - 0.5) * 4;
      p.setXYZ(i, Math.cos(angle) * r, 0.9 + ((c + clock * 0.012 * (0.4 + a)) % 1) * 2.0, Math.sin(angle) * r);
    }
    p.needsUpdate = true;
  }

  return {
    group, mats, fly, setStack, sweep, cord, cut, drop, cords,
    hasStack: (key) => stacks.has(key),
    stackKeys: () => [...stacks.keys()],
    update(dt, drift = dt) { stepFlights(dt); stepCoins(dt); stepCords(dt); stepDust(drift); },
    /** Forget every transient and every stack, e.g. after a reset or before showing the past. */
    clear() {
      for (const f of live) give(f.mesh);
      live.clear();
      stacks.clear();
      for (const key of [...cords.keys()]) drop(key);
      coins.count = 0;
    },
    dispose() {
      this.clear();
      parent.remove(group);
      Object.values(geo).forEach((g) => g.dispose());
      Object.values(mats).forEach((m) => m.dispose());
      dustGeometry.dispose();
      dustMaterial.dispose();
      coins.dispose();
    },
  };
}
