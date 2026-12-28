// The room. Static pieces are merged per material and repeated pieces are instanced,
// which keeps the whole chamber under a few dozen draw calls.
import * as THREE from "../vendor/three/three.module.js";
import { RoundedBoxGeometry } from "../vendor/three/addons/geometries/RoundedBoxGeometry.js";
import { mergeGeometries } from "../vendor/three/addons/utils/BufferGeometryUtils.js";

const UP = new THREE.Vector3(0, 1, 0);
const PI = Math.PI;

function seeded(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function matrix(x, y, z, yaw = 0, pitch = 0, roll = 0, sx = 1, sy = 1, sz = 1) {
  const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(pitch, yaw, roll, "YXZ"));
  return new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), q, new THREE.Vector3(sx, sy, sz));
}

// Box-projected UVs in metres, so every material keeps one texel density on every size of part.
function metricUV(geometry) {
  const p = geometry.attributes.position, n = geometry.attributes.normal;
  const uv = new Float32Array(p.count * 2);
  for (let i = 0; i < p.count; i++) {
    const ax = Math.abs(n.getX(i)), ay = Math.abs(n.getY(i)), az = Math.abs(n.getZ(i));
    if (ay >= ax && ay >= az) uv.set([p.getX(i), p.getZ(i)], i * 2);
    else if (ax >= az) uv.set([p.getY(i), p.getZ(i)], i * 2);
    else uv.set([p.getX(i), p.getY(i)], i * 2);
  }
  geometry.setAttribute("uv", new THREE.BufferAttribute(uv, 2));
  return geometry;
}

const box = (w, h, d, r = 0.012, x = 0, y = 0, z = 0, yaw = 0, pitch = 0, roll = 0) =>
  metricUV(new RoundedBoxGeometry(w, h, d, 2, Math.min(r, w / 2.2, h / 2.2, d / 2.2)))
    .applyMatrix4(matrix(x, y, z, yaw, pitch, roll));

const cylinder = (top, bottom, h, x = 0, y = 0, z = 0, segments = 20, open = false) =>
  metricUV(new THREE.CylinderGeometry(top, bottom, h, segments, 1, open).toNonIndexed())
    .translate(x, y, z);

const merge = (parts) => mergeGeometries(parts.map((g) => (g.index ? g.toNonIndexed() : g)));

export function buildOffice({ scene, materials: m, layout, anchors, quality }) {
  const random = seeded(7);
  const group = new THREE.Group();
  group.name = "chamber";
  scene.add(group);
  const owned = [];
  const own = (thing) => (owned.push(thing), thing);
  const { halfX, back, front, height } = layout.room;

  const batches = new Map(); // material -> geometries in world space
  const add = (material, geometry, at) => {
    if (at) geometry.applyMatrix4(at);
    if (!batches.has(material)) batches.set(material, []);
    batches.get(material).push(geometry);
  };

  function instanced(geometry, material, transforms, colors, { cast = true, receive = true } = {}) {
    const mesh = new THREE.InstancedMesh(own(geometry), material, transforms.length);
    transforms.forEach((t, i) => mesh.setMatrixAt(i, t));
    if (colors) colors.forEach((c, i) => mesh.setColorAt(i, c));
    mesh.castShadow = cast;
    mesh.receiveShadow = receive;
    mesh.computeBoundingSphere();
    group.add(mesh);
    return mesh;
  }
  const jitter = (hex, amount = 0.14) =>
    new THREE.Color(hex).multiplyScalar(1 - amount + random() * amount * 2);
  const tinted = (count, hex = 0xffffff, amount) => Array.from({ length: count }, () => jitter(hex, amount));

  // ---- shell -------------------------------------------------------------
  const floorGeometry = own(new THREE.PlaneGeometry(halfX * 2, front - back).rotateX(-PI / 2)
    .translate(0, 0, (front + back) / 2));
  metricUV(floorGeometry);
  // Its own copy: the reflection patch must not reach the other stone in the room.
  const floor = new THREE.Mesh(floorGeometry, own(m.stone.clone()));
  floor.receiveShadow = true;
  group.add(floor);

  // Inward-facing planes: an orbiting camera that leaves the room still sees in.
  const wall = (w, h, x, y, z, yaw, pitch = 0) =>
    add(m.plaster, metricUV(new THREE.PlaneGeometry(w, h).toNonIndexed()), matrix(x, y, z, yaw, pitch));
  const depth = front - back, midZ = (front + back) / 2;
  wall(depth, height, halfX, height / 2, midZ, -PI / 2);
  wall(halfX * 2, height, 0, height / 2, front, PI);
  wall(halfX * 2, depth, 0, height, midZ, 0, PI / 2);
  for (let z = back + 1.9; z < front; z += 2.6) add(m.walnut, box(halfX * 2, 0.34, 0.22, 0.02, 0, height - 0.17, z));
  add(m.walnut, box(0.26, 0.3, depth, 0.02, 0, height - 0.15, midZ));

  // Window walls, built along local X with +Z into the room.
  const mullions = [];
  function windowWall(length, centres, width, at) {
    const sill = 0.42, top = 5.5;
    const local = (w, h, d, x, y, z, material, r = 0.012) => add(material, box(w, h, d, r, x, y, z), at);
    local(length, sill, 0.34, 0, sill / 2, -0.1, m.plaster);
    local(length, height - top, 0.34, 0, (height + top) / 2, -0.1, m.plaster);
    local(length, 0.05, 0.48, 0, sill + 0.025, -0.06, m.walnut);
    let edge = -length / 2;
    for (const c of centres) {
      local(c - width / 2 - edge, top - sill, 0.34, (edge + c - width / 2) / 2, (top + sill) / 2, -0.1, m.plaster);
      edge = c + width / 2;
      for (const dx of [-width / 2 + 0.03, -width / 6, width / 6, width / 2 - 0.03]) {
        mullions.push(at.clone().multiply(matrix(c + dx, (top + sill) / 2, -0.16, 0, 0, 0, 0.038, top - sill, 0.09)));
      }
      for (const y of [sill + 0.07, 2.2, 3.95, top - 0.03]) {
        mullions.push(at.clone().multiply(matrix(c, y, -0.16, 0, 0, 0, width, 0.038, 0.075)));
      }
    }
    local(length / 2 - edge, top - sill, 0.34, (edge + length / 2) / 2, (top + sill) / 2, -0.1, m.plaster);
    for (let i = 0; i <= centres.length; i++) {
      const x = i === 0 ? centres[0] - width / 2 - 0.2
        : i === centres.length ? centres[i - 1] + width / 2 + 0.2 : (centres[i - 1] + centres[i]) / 2;
      local(0.2, height, 0.16, x, height / 2, 0.1, m.walnut, 0.03);
      local(0.28, 0.16, 0.24, x, 0.08, 0.1, m.dark);
      local(0.28, 0.1, 0.24, x, top + 0.1, 0.1, m.brass);
    }
  }
  windowWall(halfX * 2, [-4.4, -2.2, 0, 2.2, 4.4], 1.82, matrix(0, 0, back));
  windowWall(depth, [-5.6, -2.8, 0, 2.8, 5.6], 2.2, matrix(-halfX, 0, midZ, PI / 2));
  instanced(new THREE.BoxGeometry(1, 1, 1), m.dark, mullions, null, { cast: true });
  // Skirting.
  add(m.walnut, box(0.05, 0.14, depth, 0.01, halfX - 0.025, 0.07, midZ));
  add(m.walnut, box(halfX * 2, 0.14, 0.05, 0.01, 0, 0.07, front - 0.025));

  // ---- the city at blue hour --------------------------------------------
  const sky = own(new THREE.CylinderGeometry(70, 70, 50, 48, 24, true).translate(0, 17, 0));
  const skyColors = [];
  const zenith = new THREE.Color(0x0e1a2c), middle = new THREE.Color(0x3d6488), horizon = new THREE.Color(0xc09a86);
  for (let i = 0; i < sky.attributes.position.count; i++) {
    const y = sky.attributes.position.getY(i);
    const c = y < 5 ? horizon.clone().lerp(middle, Math.max(0, y) / 5)
      : middle.clone().lerp(zenith, Math.min(1, (y - 5) / 12));
    skyColors.push(c.r, c.g, c.b);
  }
  sky.setAttribute("color", new THREE.Float32BufferAttribute(skyColors, 3));
  const skyMaterial = own(new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.BackSide, fog: false }));
  group.add(new THREE.Mesh(sky, skyMaterial));

  const towers = [], towerColors = [], lights = [], lightColors = [];
  const haze = new THREE.Color(0x4b6279);
  const warm = [0xffc27a, 0xffd9a0, 0xf6a85c, 0xbcd6ee];
  for (const side of ["back", "left"]) {
    for (let row = 0; row < 3; row++) {
      for (let along = -26; along < 26; along += 1.5 + random() * 1.6) {
        const w = 1.1 + random() * 1.5;
        const h = 1.2 + random() * random() * (3.5 + row * 3);
        const distance = 5 + row * 6 + random() * 3;
        const x = side === "back" ? along : -halfX - distance;
        const z = side === "back" ? back - distance : along;
        if (side === "left" && z < back - 3) continue;
        const yaw = side === "back" ? 0 : PI / 2;
        towers.push(matrix(x, h / 2 - 0.4, z, yaw, 0, 0, w, h, 1.2));
        towerColors.push(jitter(0x131d2a, 0.25).lerp(haze, row * 0.3));
        const face = matrix(x, 0, z, yaw);
        const lit = 0.12 + random() * 0.38;
        const tone = warm[Math.floor(random() * warm.length)];
        for (let wy = 0.2; wy < h - 0.7; wy += 0.24) {
          for (let wx = -w / 2 + 0.14; wx < w / 2 - 0.1; wx += 0.2) {
            if (random() > lit) continue;
            lights.push(face.clone().multiply(matrix(wx, wy, 0.61)));
            lightColors.push(new THREE.Color(tone).multiplyScalar(0.35 + random() ** 3 * 1.5).lerp(haze, row * 0.22));
          }
        }
      }
    }
  }
  const towerMaterial = own(new THREE.MeshBasicMaterial({ fog: false }));
  const glowMaterial = own(new THREE.MeshBasicMaterial({ fog: false }));
  instanced(new THREE.BoxGeometry(1, 1, 1), towerMaterial, towers, towerColors, { cast: false, receive: false });
  instanced(new THREE.PlaneGeometry(0.09, 0.12), glowMaterial, lights, lightColors, { cast: false, receive: false });
  add(m.dark, box(60, 0.1, 30, 0.01, 0, -0.5, back - 16));

  // ---- table and ledger ring --------------------------------------------
  const { radius, height: tableHeight } = layout.table;
  const profile = [[0, -0.085], [radius - 0.12, -0.085], [radius - 0.02, -0.055], [radius, -0.018],
    [radius - 0.006, -0.005], [radius - 0.022, 0], [0, 0]].map(([x, y]) => new THREE.Vector2(x, y));
  const top = own(new THREE.LatheGeometry(profile, 128));
  const topUV = top.attributes.uv;
  for (let i = 0; i < topUV.count; i++) topUV.setXY(i, top.attributes.position.getX(i), top.attributes.position.getZ(i));
  top.computeVertexNormals();
  const tableTop = new THREE.Mesh(top, m.tableTop);
  tableTop.position.y = tableHeight;
  tableTop.castShadow = tableTop.receiveShadow = true;
  group.add(tableTop);
  add(m.walnut, cylinder(0.62, 0.72, tableHeight - 0.13, 0, (tableHeight - 0.13) / 2 + 0.045, 0, 48));
  add(m.dark, cylinder(1.05, 1.1, 0.05, 0, 0.025, 0, 64));
  add(m.brass, cylinder(0.735, 0.735, 0.04, 0, 0.09, 0, 48, true));
  const flatRing = (material, inner, outer, y) => add(material,
    metricUV(new THREE.RingGeometry(inner, outer, 160).rotateX(-PI / 2).toNonIndexed()).translate(0, y, 0));
  const ringR = layout.ringRadius;
  flatRing(m.dark, ringR - 0.075, ringR + 0.075, tableHeight + 0.0012);
  flatRing(m.brass, ringR - 0.094, ringR - 0.076, tableHeight + 0.002);
  flatRing(m.brass, ringR + 0.076, ringR + 0.094, tableHeight + 0.002);
  flatRing(m.brass, radius - 0.2, radius - 0.19, tableHeight + 0.0015);
  flatRing(m.brass, 0.34, 0.355, tableHeight + 0.0015);
  const ring = createRing(group, m.brass, ringR, tableHeight, own);

  // ---- chairs -------------------------------------------------------------
  const chairSoft = merge([
    box(0.52, 0.09, 0.5, 0.04, 0, layout.seatHeight - 0.045, 0.02),
    box(0.5, 0.5, 0.075, 0.035, 0, 0.8, -0.265, 0, -0.1),
  ]);
  const chairFrame = merge([
    box(0.54, 0.05, 0.52, 0.015, 0, layout.seatHeight - 0.11, 0.02),
    ...[-0.235, 0.235].flatMap((x) => [
      box(0.04, 0.38, 0.04, 0.012, x, 0.18, 0.23, 0, -0.04),
      box(0.04, 0.72, 0.04, 0.012, x, 0.37, -0.25, 0, 0.06),
      box(0.05, 0.035, 0.44, 0.015, x * 1.17, 0.66, -0.04),
      box(0.035, 0.24, 0.035, 0.012, x * 1.17, 0.54, 0.14),
    ]),
  ]);
  const chairs = [...anchors.seats, ...anchors.desks].map((a) => a.matrixWorld.clone());
  instanced(chairSoft, m.leather, chairs);
  instanced(chairFrame, m.walnut, chairs);

  // ---- desks --------------------------------------------------------------
  const desks = anchors.desks.map((a) => a.matrixWorld.clone().multiply(matrix(0, 0, 0.62)));
  instanced(merge([box(1.56, 0.045, 0.72, 0.014, 0, 0.74, 0),
    box(0.04, 0.72, 0.66, 0.01, -0.72, 0.36, 0), box(0.04, 0.72, 0.66, 0.01, 0.72, 0.36, 0),
    box(1.4, 0.36, 0.03, 0.01, 0, 0.53, 0.3)]), m.walnut, desks);
  const at = (x, y, z, yaw = 0, pitch = 0) => desks.map((d) => d.clone().multiply(matrix(x, y, z, yaw, pitch)));
  instanced(merge([cylinder(0.085, 0.095, 0.022, 0, 0.774), cylinder(0.011, 0.011, 0.4, 0, 0.98),
    cylinder(0.055, 0.14, 0.11, 0, 1.21, 0, 24, true)]), own(Object.assign(m.brass.clone(), { side: THREE.DoubleSide })),
    at(-0.55, 0, 0.06));
  instanced(merge([box(0.56, 0.34, 0.028, 0.008, 0, 1.06, 0), box(0.05, 0.14, 0.03, 0.008, 0, 0.84, 0.03),
    box(0.22, 0.014, 0.16, 0.005, 0, 0.77, 0.02)]), m.dark, at(0.22, 0, 0.14));
  const screen = own(new THREE.MeshBasicMaterial({ color: 0xffffff }));
  instanced(new THREE.PlaneGeometry(0.525, 0.305).rotateY(PI), screen, at(0.22, 1.06, 0.1245),
    anchors.desks.map(() => jitter(0x2c4a60, 0.3)), { cast: false, receive: false });
  const papers = [];
  for (const desk of desks) {
    for (let stack = 0; stack < 2; stack++) {
      const x = stack ? 0.5 : -0.16, z = -0.14 + random() * 0.08;
      for (let i = 0; i < 2 + Math.floor(random() * 4); i++) {
        papers.push(desk.clone().multiply(matrix(x + random() * 0.02, 0.765 + i * 0.0045, z, random() * 0.5 - 0.25)));
      }
    }
  }
  instanced(box(0.21, 0.004, 0.297, 0.001), m.cloth, papers, tinted(papers.length, 0xb9b09c, 0.12)).layers.set(1);

  // ---- shelves, books, binders -------------------------------------------
  const books = [], binders = [], bookColors = [], binderColors = [];
  const spines = [0x5b2e26, 0x2f4550, 0x7b6a45, 0x3d4a36, 0x8d8473, 0x272c33, 0x6d4326, 0xa59a80];
  function shelfUnit(frame, width) {
    const put = (geometry, material = m.walnut) => add(material, geometry, frame);
    for (const x of [-width / 2, width / 2]) put(box(0.05, 3.3, 0.36, 0.008, x, 1.65, 0));
    put(box(width, 3.3, 0.02, 0.004, 0, 1.65, -0.17));
    put(box(width + 0.1, 0.09, 0.4, 0.015, 0, 3.34, 0.01));
    put(box(width, 0.03, 0.02, 0.006, 0, 3.29, 0.18), m.brass);
    for (let level = 0; level < 7; level++) {
      const y = 0.1 + level * 0.46;
      put(box(width - 0.05, 0.035, 0.34, 0.006, 0, y, 0));
      if (level === 6) break;
      const binderRow = level < 2 || level === 4;
      for (let x = -width / 2 + 0.07; x < width / 2 - 0.1;) {
        if (random() < 0.05) { x += 0.12 + random() * 0.16; continue; }
        const w = binderRow ? 0.062 : 0.022 + random() * 0.038;
        const h = binderRow ? 0.32 : 0.22 + random() * 0.17;
        const lean = !binderRow && random() < 0.04 ? 0.16 : 0;
        const t = frame.clone().multiply(matrix(x + w / 2 + lean * h / 2, y + 0.018 + h / 2,
          0.02 + random() * 0.035, 0, 0, -lean, w, h, 0.24));
        (binderRow ? binders : books).push(t);
        (binderRow ? binderColors : bookColors).push(
          jitter(binderRow ? [0x4d5a60, 0x8a7f6a, 0x3b3f45][level % 3] : spines[Math.floor(random() * spines.length)]));
        x += w + 0.004 + lean * h;
      }
    }
  }
  for (const z of [-4.75, 0.55, 2.45, 4.35, 6.25]) shelfUnit(matrix(halfX - 0.2, 0, z, -PI / 2), 1.8);
  for (const x of [-4.6, -2.5, 2.5, 4.6]) shelfUnit(matrix(x, 0, front - 0.2, PI), 2);
  const unitBox = (r) => new RoundedBoxGeometry(1, 1, 1, 1, r);
  instanced(unitBox(0.06), m.cloth, books, bookColors, { cast: false }).layers.set(1);
  instanced(unitBox(0.03), m.cloth, binders, binderColors, { cast: false }).layers.set(1);
  instanced(new THREE.PlaneGeometry(0.038, 0.09), m.cloth,
    binders.map((b) => {
      const p = new THREE.Vector3(), q = new THREE.Quaternion(), s = new THREE.Vector3();
      b.decompose(p, q, s);
      p.add(new THREE.Vector3(0, 0, 0.1215).applyQuaternion(q));
      return new THREE.Matrix4().compose(p, q, new THREE.Vector3(1, 1, 1));
    }), tinted(binders.length, 0xc9bfa6, 0.1), { cast: false }).layers.set(1);

  // ---- booths, quarantine vault, door, lectern ---------------------------
  function booth(anchor, pane) {
    const f = anchor.matrixWorld;
    const put = (geometry, material) => add(material, geometry, f);
    // A dark plinth with a leather inlay below, a deep coffered roof above.
    put(box(2.5, 0.07, 2.1, 0.02, 0, 0.035, 0), m.dark);
    put(box(2.2, 0.012, 1.8, 0.004, 0, 0.072, 0), m.leather);
    put(box(2.52, 0.012, 0.03, 0.004, 0, 0.074, 1.02), m.brass);
    put(box(2.56, 0.24, 2.16, 0.035, 0, 2.68, 0), m.dark);
    put(box(2.3, 0.07, 1.9, 0.02, 0, 2.83, 0), m.walnut);
    put(box(2.59, 0.022, 2.19, 0.006, 0, 2.57, 0), m.brass);
    put(box(2.59, 0.022, 2.19, 0.006, 0, 2.79, 0), m.brass);
    for (const x of [-1.18, 1.18]) {
      for (const z of [-0.98, 0.98]) put(box(0.05, 2.55, 0.05, 0.01, x, 1.3, z), m.brass);
      put(box(0.035, 0.035, 1.96, 0.008, x, 1.02, 0), m.brass);
      const panel = new THREE.Mesh(own(metricUV(new THREE.PlaneGeometry(1.94, 2.45))), pane);
      panel.applyMatrix4(f.clone().multiply(matrix(x, 1.3, 0, PI / 2)));
      group.add(panel);
    }
    const rear = new THREE.Mesh(own(metricUV(new THREE.PlaneGeometry(2.34, 2.45))), pane);
    rear.applyMatrix4(f.clone().multiply(matrix(0, 1.3, -0.98)));
    group.add(rear);
    put(box(1.3, 0.045, 0.55, 0.014, 0, 0.98, 0.55), m.walnut);
    put(box(0.08, 0.9, 0.4, 0.02, 0, 0.5, 0.55), m.dark);
  }
  booth(anchors.auditBooth, m.glass);
  booth(anchors.blindBooth, m.fluted);

  const vault = anchors.vault.matrixWorld;
  const inVault = (geometry, material) => add(material, geometry, vault);
  inVault(box(2.3, 2.9, 0.16, 0.03, 0, 1.45, -0.86), m.steel);
  for (const x of [-1.12, 1.12]) inVault(box(0.22, 2.9, 1.7, 0.04, x, 1.45, -0.02), m.stone);
  inVault(box(2.46, 0.36, 1.8, 0.04, 0, 2.9, -0.02), m.stone);
  inVault(box(2.3, 0.05, 1.7, 0.01, 0, 0.025, -0.02), m.steel);
  for (const x of [-0.99, 0.99]) inVault(box(0.07, 2.66, 0.12, 0.02, x, 1.39, 0.82), m.brass);
  inVault(box(2.06, 0.07, 0.12, 0.02, 0, 2.7, 0.82), m.brass);
  // Bars across the back and a cold strip overhead, so the cell reads as a cell.
  for (let x = -0.9; x <= 0.91; x += 0.225) inVault(cylinder(0.018, 0.018, 2.6, x, 1.36, -0.62, 10), m.steel);
  const cell = new THREE.Mesh(own(new THREE.BoxGeometry(1.5, 0.02, 0.07)),
    own(new THREE.MeshBasicMaterial({ color: new THREE.Color(0x9fc0e0).multiplyScalar(1.8), fog: false })));
  cell.applyMatrix4(vault.clone().multiply(matrix(0, 2.7, -0.3)));
  group.add(cell);
  // The heavy door, standing open on its hinge.
  const leaf = vault.clone().multiply(matrix(-1.02, 0, 0.92, -1.35));
  const onLeaf = (geometry, material) => add(material, geometry, leaf);
  onLeaf(box(1.96, 2.58, 0.17, 0.05, 0.98, 1.36, 0), m.steel);
  onLeaf(box(1.7, 2.3, 0.05, 0.02, 0.98, 1.36, 0.09), m.steel);
  onLeaf(box(1.7, 2.3, 0.05, 0.02, 0.98, 1.36, -0.09), m.steel);
  for (const y of [0.55, 2.17]) {
    for (const z of [-0.13, 0.13]) onLeaf(box(1.5, 0.09, 0.03, 0.012, 0.98, y, z), m.brass);
  }
  onLeaf(metricUV(new THREE.TorusGeometry(0.3, 0.028, 10, 40).toNonIndexed()).translate(1.02, 1.36, -0.16), m.brass);
  for (let i = 0; i < 3; i++) onLeaf(box(0.6, 0.035, 0.035, 0.012, 1.02, 1.36, -0.15, 0, 0, (i * PI) / 3), m.brass);
  onLeaf(metricUV(new THREE.TorusGeometry(0.3, 0.028, 10, 40).toNonIndexed()).translate(1.02, 1.36, 0.16), m.brass);
  for (let i = 0; i < 3; i++) onLeaf(box(0.6, 0.035, 0.035, 0.012, 1.02, 1.36, 0.15, 0, 0, (i * PI) / 3), m.brass);
  for (const y of [0.3, 0.8, 1.36, 1.9, 2.4]) {
    for (const x of [0.22, 1.74]) onLeaf(cylinder(0.035, 0.035, 0.05, 0, 0, 0, 12).rotateX(PI / 2).translate(x, y, 0.13), m.brass);
  }

  const doorway = anchors.door.matrixWorld;
  for (const x of [-0.46, 0.46]) {
    add(m.walnut, box(0.88, 2.7, 0.07, 0.015, x, 1.35, -0.06), doorway);
    add(m.walnut, box(0.6, 1.1, 0.03, 0.01, x, 1.95, -0.015), doorway);
    add(m.walnut, box(0.6, 0.85, 0.03, 0.01, x, 0.68, -0.015), doorway);
    add(m.brass, box(0.03, 0.24, 0.045, 0.012, x * 0.22, 1.1, 0.02), doorway);
  }
  for (const x of [-0.98, 0.98]) add(m.brass, box(0.08, 2.82, 0.14, 0.02, x, 1.41, -0.05), doorway);
  add(m.brass, box(2.04, 0.08, 0.14, 0.02, 0, 2.85, -0.05), doorway);

  const lectern = anchors.lectern.matrixWorld;
  add(m.walnut, box(0.16, 1.02, 0.12, 0.03, 0, 0.53, 0.45), lectern);
  add(m.walnut, box(0.56, 0.04, 0.38, 0.012, 0, 1.08, 0.45, 0, 0.3), lectern);
  add(m.brass, box(0.56, 0.035, 0.025, 0.008, 0, 1.03, 0.26), lectern);
  add(m.dark, box(0.5, 0.04, 0.4, 0.012, 0, 0.02, 0.45), lectern);

  // ---- plants --------------------------------------------------------------
  const leaves = [], leafColors = [];
  for (const [x, z, s] of [[-8.3, -7.5, 1.3], [8.3, 7.0, 1.1], [-8.3, 7.4, 1.25], [5.3, -7.7, 0.9], [-5.3, -7.7, 0.9]]) {
    add(m.dark, cylinder(0.27 * s, 0.2 * s, 0.52 * s, x, 0.26 * s, z, 28));
    add(m.brass, cylinder(0.278 * s, 0.278 * s, 0.035, x, 0.5 * s, z, 28, true));
    for (let i = 0; i < 170; i++) {
      const a = random() * PI * 2, lift = random();
      const spread = Math.sin(lift * PI * 0.85 + 0.25) * 0.42 * s * Math.sqrt(random());
      leaves.push(matrix(x + Math.cos(a) * spread, (0.55 + lift * 1.15) * s, z + Math.sin(a) * spread,
        a, random() * 1.3 - 0.4, random() - 0.5, s, s, s));
      leafColors.push(jitter(0x3f5a3c, 0.35));
    }
  }
  instanced(new THREE.SphereGeometry(1, 8, 5).scale(0.045, 0.006, 0.11), m.cloth, leaves, leafColors);

  // ---- lamps ---------------------------------------------------------------
  // Each lamp has a level 0..1 that scales its glow, its pool of light and any real light.
  const lamps = [];
  const bulbs = desks.map((d) => d.clone().multiply(matrix(-0.55, 1.168, 0.06)));
  const bulbColor = new THREE.Color(0xffb866).multiplyScalar(5);
  const bulbMaterial = own(new THREE.MeshBasicMaterial({ fog: false }));
  const bulbMesh = instanced(new THREE.CircleGeometry(0.115, 24).rotateX(PI / 2), bulbMaterial, bulbs,
    bulbs.map(() => bulbColor), { cast: false, receive: false });
  const glowTop = instanced(new THREE.SphereGeometry(0.03, 10, 8), bulbMaterial,
    bulbs.map((b) => b.clone().multiply(matrix(0, -0.004, 0))), bulbs.map(() => bulbColor), { cast: false });

  const radial = own(radialTexture());
  const poolMaterial = own(new THREE.MeshBasicMaterial({
    alphaMap: radial, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
    polygonOffset: true, polygonOffsetFactor: -2,
  }));
  const poolColor = new THREE.Color(0xff9d48).multiplyScalar(0.2);
  const pools = instanced(new THREE.PlaneGeometry(0.9, 0.7).rotateX(-PI / 2), poolMaterial,
    at(-0.45, 0.7645, 0), desks.map(() => poolColor), { cast: false, receive: false });
  const wallPools = instanced(new THREE.PlaneGeometry(2.4, 2.2), poolMaterial,
    [-4.75, 0.55, 2.45, 4.35, 6.25].map((z) => matrix(halfX - 0.008, 3.9, z, -PI / 2)),
    Array(5).fill(poolColor), { cast: false, receive: false });
  for (const z of [-4.75, 0.55, 2.45, 4.35, 6.25]) {
    add(m.brass, box(0.12, 0.05, 0.9, 0.015, halfX - 0.1, 3.58, z));
  }
  const strips = instanced(new THREE.BoxGeometry(0.03, 0.016, 0.82), bulbMaterial,
    [-4.75, 0.55, 2.45, 4.35, 6.25].map((z) => matrix(halfX - 0.11, 3.545, z)), Array(5).fill(bulbColor),
    { cast: false });
  const tint = new THREE.Color();
  const paint = (mesh, i, base, level) => {
    mesh.setColorAt(i, tint.copy(base).multiplyScalar(0.02 + level * 0.98));
    mesh.instanceColor.needsUpdate = true;
  };
  desks.forEach((_, i) => lamps.push((v) => {
    paint(bulbMesh, i, bulbColor, v);
    paint(glowTop, i, bulbColor, v);
    paint(pools, i, poolColor, v);
  }));
  for (let i = 0; i < 5; i++) lamps.push((v) => { paint(wallPools, i, poolColor, v); paint(strips, i, bulbColor, v); });

  // The suspended ring over the table.
  const lampY = 3.3;
  const hoop = (r, tube, y, material) => {
    const mesh = new THREE.Mesh(own(new THREE.TorusGeometry(r, tube, 10, 128).rotateX(PI / 2)), material);
    mesh.position.y = y;
    group.add(mesh);
    return mesh;
  };
  add(m.brass, cylinder(1.36, 1.36, 0.09, 0, lampY, 0, 96, true));
  add(m.brass, cylinder(1.29, 1.29, 0.09, 0, lampY, 0, 96, true).scale(-1, 1, 1));
  hoop(1.36, 0.014, lampY + 0.045, m.brass);
  hoop(1.36, 0.014, lampY - 0.045, m.brass);
  const ringGlow = own(new THREE.MeshBasicMaterial({ fog: false }));
  const ringColor = new THREE.Color(0xffc68a).multiplyScalar(3.4);
  hoop(1.325, 0.022, lampY - 0.038, ringGlow);
  for (let i = 0; i < 3; i++) {
    const a = (i / 3) * PI * 2 + 0.6;
    add(m.dark, cylinder(0.005, 0.005, height - lampY, Math.sin(a) * 1.32, (height + lampY) / 2, Math.cos(a) * 1.32, 6));
  }

  // ---- contact shadows ------------------------------------------------------
  const shadowMaterial = own(new THREE.MeshBasicMaterial({
    color: 0x000000, alphaMap: radial, transparent: true, opacity: 0.72, depthWrite: false,
    polygonOffset: true, polygonOffsetFactor: -1,
  }));
  const shade = (x, z, sx, sz, yaw = 0) => matrix(x, 0.004, z, yaw, 0, 0, sx, 1, sz);
  const spot = (object, sx, sz, offset = 0) => {
    const p = new THREE.Vector3(0, 0, offset).applyMatrix4(object.matrixWorld);
    return shade(p.x, p.z, sx, sz, object.rotation.y);
  };
  instanced(new THREE.PlaneGeometry(1, 1).rotateX(-PI / 2), shadowMaterial, [
    shade(0, 0, 3.8, 3.8),
    ...anchors.seats.map((a) => spot(a, 1.0, 1.0)),
    ...anchors.desks.map((a) => spot(a, 2.4, 1.6, 0.45)),
    ...[anchors.auditBooth, anchors.blindBooth].map((a) => spot(a, 3.6, 3.2)),
    spot(anchors.vault, 3.4, 2.8), spot(anchors.lectern, 1, 1, 0.45),
  ], null, { cast: false, receive: false });

  // ---- light ------------------------------------------------------------------
  const hemisphere = new THREE.HemisphereLight(0x6f8cb0, 0x2a1c12, 0.75);
  const dusk = new THREE.DirectionalLight(0x86afe0, 1.15);
  dusk.position.set(-9, 8.5, -11);
  dusk.target.position.set(0, 0, 0);
  dusk.castShadow = quality !== "low";
  dusk.shadow.mapSize.setScalar(quality === "high" ? 2048 : 1024);
  Object.assign(dusk.shadow.camera, { left: -13, right: 13, top: 13, bottom: -13, near: 1, far: 36 });
  dusk.shadow.bias = -0.0004;
  dusk.shadow.normalBias = 0.03;
  dusk.shadow.radius = 7;
  dusk.shadow.autoUpdate = false;
  dusk.shadow.needsUpdate = true;
  // The room's own walls must not shut the dusk out: only furniture casts.
  const key = new THREE.SpotLight(0xffc488, 52, 9, 1.12, 0.75, 1.7);
  key.position.set(0, lampY - 0.08, 0);
  key.target.position.set(0, 0, 0);
  key.castShadow = quality !== "low";
  key.shadow.mapSize.setScalar(1024);
  key.shadow.bias = -0.0003;
  key.shadow.normalBias = 0.02;
  key.shadow.radius = 5;
  group.add(hemisphere, dusk, dusk.target, key, key.target);
  lamps.unshift((v) => { key.intensity = 52 * v; ringGlow.color.copy(ringColor).multiplyScalar(0.02 + v * 0.98); });
  for (const [x, z] of [[-6.6, -5.8], [6.6, -5.8], [-7, 3], [7.2, 3.2]]) {
    const light = new THREE.PointLight(0xffaa5c, 5, 7, 1.8);
    light.position.set(x, 2.25, z);
    group.add(light);
    lamps.push((v) => { light.intensity = 5 * v; });
  }

  // Emergency strips: dark until the alarm.
  const emergency = own(new THREE.MeshBasicMaterial({ color: 0x000000, fog: false }));
  const emergencyColor = new THREE.Color(0xd9603b).multiplyScalar(3);
  for (const [w, d, x, z] of [[0.02, 13, halfX - 0.06, midZ], [11, 0.02, 0, back + 0.22], [0.02, 13, -halfX + 0.22, midZ]]) {
    const strip = new THREE.Mesh(own(new THREE.BoxGeometry(w, 0.025, d)), emergency);
    strip.position.set(x, 0.17, z);
    group.add(strip);
  }

  for (const [material, parts] of batches) {
    const mesh = new THREE.Mesh(own(merge(parts)), material);
    mesh.castShadow = material !== m.plaster;
    mesh.receiveShadow = true;
    group.add(mesh);
    parts.forEach((p) => p.dispose());
  }

  const levels = lamps.map(() => 1);
  let alarm = false, since = 10, glow = 0;
  lamps.forEach((set) => set(1));

  return {
    floor, ring,
    refreshShadows() {
      dusk.shadow.needsUpdate = true;
    },
    setAlarm(active) {
      if (Boolean(active) === alarm) return;
      alarm = Boolean(active);
      since = 0;
    },
    update(dt) {
      since += dt;
      ring.update(dt);
      lamps.forEach((set, i) => {
        const to = alarm ? 0 : 1;
        // Lamps drop together over 600 ms and return one after another.
        if (levels[i] === to || (!alarm && since < i * 0.09)) return;
        levels[i] = alarm ? Math.max(0, levels[i] - dt / 0.6) : Math.min(1, levels[i] + dt / 0.35);
        set(levels[i]);
      });
      const goal = alarm ? 1 : 0;
      if (glow !== goal) {
        glow = alarm ? Math.min(1, glow + dt / 0.6) : Math.max(0, glow - dt / 0.6);
        emergency.color.copy(emergencyColor).multiplyScalar(glow);
      }
    },
    dispose() {
      ring.dispose();
      owned.forEach((thing) => thing.dispose?.());
      group.traverse((node) => node.isInstancedMesh && node.dispose());
      dusk.dispose();
      key.dispose();
      scene.remove(group);
    },
  };
}

function radialTexture(size = 64) {
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const d = Math.hypot((x + 0.5) / size - 0.5, (y + 0.5) / size - 0.5) * 2;
      const v = Math.round(255 * Math.max(0, 1 - d) ** 1.6);
      data.set([v, v, v, 255], (y * size + x) * 4);
    }
  }
  const texture = new THREE.DataTexture(data, size, size);
  texture.magFilter = texture.minFilter = THREE.LinearFilter;
  texture.needsUpdate = true;
  return texture;
}

// The ledger: 96 brass inlays. Filled slots stand for entries; pulses light them.
function createRing(group, brass, radius, tableHeight, own) {
  const SLOTS = 96;
  const geometry = own(new RoundedBoxGeometry(0.062, 0.012, 0.1, 2, 0.004));
  const metal = own(brass.clone());
  metal.map = metal.normalMap = metal.roughnessMap = null;
  metal.color.set(0xffffff);
  metal.roughness = 0.3;
  const segments = new THREE.InstancedMesh(geometry, metal, SLOTS);
  const light = own(new THREE.MeshBasicMaterial({
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, fog: false,
  }));
  const glow = new THREE.InstancedMesh(own(new THREE.BoxGeometry(0.066, 0.004, 0.106)), light, SLOTS);
  const filled = new THREE.Color(0xd2a24c), empty = new THREE.Color(0x7a6238), rust = new THREE.Color(0xd9603b);
  const pulses = new Map();
  let count = 0, broken = null;
  const tint = new THREE.Color(), black = new THREE.Color(0);
  const slot = (index) => ((index % SLOTS) + SLOTS) % SLOTS;

  function place(i) {
    const a = (i / SLOTS) * PI * 2;
    const cut = i === broken;
    const at = matrix(Math.sin(a) * radius, tableHeight + (cut ? 0.02 : 0.006), Math.cos(a) * radius,
      a + (cut ? 0.4 : 0), cut ? 0.12 : 0);
    segments.setMatrixAt(i, at);
    glow.setMatrixAt(i, at.multiply(matrix(0, 0.008, 0)));
    segments.setColorAt(i, cut ? rust : i < count ? filled : empty);
    segments.instanceMatrix.needsUpdate = glow.instanceMatrix.needsUpdate = true;
    segments.instanceColor.needsUpdate = true;
  }
  for (let i = 0; i < SLOTS; i++) {
    place(i);
    glow.setColorAt(i, black);
  }
  segments.receiveShadow = true;
  group.add(segments, glow);

  return {
    setCount(n) {
      count = Math.max(0, Math.min(SLOTS, Math.floor(n)));
      for (let i = 0; i < SLOTS; i++) place(i);
    },
    pulse(index, color = "#d2a24c") {
      pulses.set(slot(index), { t: 0, color: new THREE.Color(color) });
    },
    setBroken(index) {
      broken = index === null || index === undefined ? null : slot(index);
      for (let i = 0; i < SLOTS; i++) place(i);
    },
    update(dt) {
      if (!pulses.size) return;
      for (const [i, p] of pulses) {
        p.t += dt;
        const level = p.t < 0.15 ? p.t / 0.15 : Math.max(0, 1 - (p.t - 0.15) / 1.1) ** 2;
        glow.setColorAt(i, tint.copy(p.color).multiplyScalar(level * 4));
        if (p.t > 1.25) pulses.delete(i);
      }
      glow.instanceColor.needsUpdate = true;
    },
    dispose() {
      segments.dispose();
      glow.dispose();
    },
  };
}
