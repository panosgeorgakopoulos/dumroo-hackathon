// Stylised people, like architectural scale figures: one skinned mesh each (one draw call),
// driven by a small procedural rig. Feet and hands are placed with two-bone IK, so nothing floats.
import * as THREE from "../vendor/three/three.module.js";
import { mergeGeometries } from "../vendor/three/addons/utils/BufferGeometryUtils.js";

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const UPPER = 0.29, FORE = 0.27, THIGH = 0.43, SHIN = 0.42, ANKLE = 0.065;
export const HIP_STAND = 0.925;

// Bind pose: standing, arms down, every rotation identity. [name, parent, x, y, z] relative to parent.
const BONES = [
  ["hips", null, 0, 0.93, 0], ["spine", "hips", 0, 0.08, 0], ["chest", "spine", 0, 0.2, 0],
  ["neck", "chest", 0, 0.27, 0], ["head", "neck", 0, 0.07, 0],
  ["uaL", "chest", 0.19, 0.18, 0], ["faL", "uaL", 0, -UPPER, 0], ["hL", "faL", 0, -FORE, 0],
  ["uaR", "chest", -0.19, 0.18, 0], ["faR", "uaR", 0, -UPPER, 0], ["hR", "faR", 0, -FORE, 0],
  ["thL", "hips", 0.095, -0.02, 0], ["snL", "thL", 0, -THIGH, 0], ["ftL", "snL", 0, -SHIN, 0],
  ["thR", "hips", -0.095, -0.02, 0], ["snR", "thR", 0, -THIGH, 0], ["ftR", "snR", 0, -SHIN, 0],
];
const INDEX = Object.fromEntries(BONES.map(([name], i) => [name, i]));
const BIND = {};
for (const [name, parent, x, y, z] of BONES) {
  BIND[name] = V(x, y, z).add(parent ? BIND[parent] : V());
}

let shared = null;
function bodyMaterial() {
  shared ??= makeBodyMaterial();
  return shared;
}
export function makeBodyMaterial() {
  const material = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 1, metalness: 0 });
  material.onBeforeCompile = (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace("#include <common>", "#include <common>\nattribute float aRough;\nvarying float vRough;\nvarying vec3 vCloth;")
      .replace("#include <begin_vertex>", "#include <begin_vertex>\nvRough = aRough;\nvCloth = position;");
    shader.fragmentShader = shader.fragmentShader
      .replace("#include <common>", "#include <common>\nvarying float vRough;\nvarying vec3 vCloth;")
      .replace("#include <color_fragment>", `#include <color_fragment>
        // A fine weave on matte cloth; glazed skin (low roughness) stays smooth.
        float weave = sin(vCloth.x * 520.0) * sin(vCloth.y * 520.0) * sin(vCloth.z * 520.0 + 1.3);
        diffuseColor.rgb *= 1.0 + 0.11 * weave * step(0.8, vRough);`)
      .replace("#include <roughnessmap_fragment>", "float roughnessFactor = vRough;")
      // A thin cool edge from the windows keeps silhouettes readable against dark walls.
      .replace("#include <emissivemap_fragment>", `#include <emissivemap_fragment>
        float rim = pow(1.0 - saturate(dot(normalize(vViewPosition), normal)), 3.0);
        totalEmissiveRadiance += vec3(0.10, 0.14, 0.19) * rim * (0.35 + diffuseColor.rgb);`);
  };
  return material;
}

// --- geometry ----------------------------------------------------------------

function paint(geometry, color, rough, weights) {
  geometry.deleteAttribute("uv");
  const position = geometry.attributes.position;
  const n = position.count;
  const c = new THREE.Color(color);
  const colors = new Float32Array(n * 3), roughs = new Float32Array(n).fill(rough);
  const skin = new Uint16Array(n * 4), weight = new Float32Array(n * 4);
  for (let i = 0; i < n; i++) {
    colors.set([c.r, c.g, c.b], i * 3);
    const [a, b = a, mix = 0] = typeof weights === "string" ? [weights] : weights(position.getY(i));
    skin.set([INDEX[a], INDEX[b], 0, 0], i * 4);
    weight.set([1 - mix, mix, 0, 0], i * 4);
  }
  geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  geometry.setAttribute("aRough", new THREE.BufferAttribute(roughs, 1));
  geometry.setAttribute("skinIndex", new THREE.BufferAttribute(skin, 4));
  geometry.setAttribute("skinWeight", new THREE.BufferAttribute(weight, 4));
  return geometry;
}

const lathe = (profile, segments = 20) =>
  new THREE.LatheGeometry(profile.map(([r, y]) => new THREE.Vector2(Math.max(r, 0.0005), y)), segments);

/** A tapered limb with rounded ends, hanging from the origin down to -length. */
function limb(top, bottom, length) {
  const profile = [];
  for (let i = 0; i <= 4; i++) {
    const a = -Math.PI / 2 + (i / 4) * (Math.PI / 2);
    profile.push([Math.cos(a) * bottom, -length + Math.sin(a) * bottom]);
  }
  profile.push([(top + bottom) / 2 * 1.04, -length / 2]);
  for (let i = 0; i <= 4; i++) {
    const a = (i / 4) * (Math.PI / 2);
    profile.push([Math.cos(a) * top, Math.sin(a) * top]);
  }
  return lathe(profile, 14);
}

const ball = (rx, ry, rz, segments = 18) =>
  new THREE.SphereGeometry(1, segments, Math.round(segments * 0.7)).scale(rx, ry, rz);
const at = (geometry, bone, x = 0, y = 0, z = 0) =>
  geometry.translate(BIND[bone].x + x, BIND[bone].y + y, BIND[bone].z + z);

/** Widen the upper chest into a sloped shoulder line that swallows the top of each sleeve. */
function yoke(geometry, amount) {
  const p = geometry.attributes.position;
  for (let i = 0; i < p.count; i++) {
    const y = p.getY(i);
    const k = THREE.MathUtils.smoothstep(y, 1.2, 1.38) * (1 - THREE.MathUtils.smoothstep(y, 1.42, 1.485));
    p.setX(i, p.getX(i) * (1 + amount * k));
  }
  geometry.computeVertexNormals();
  return geometry;
}

const HAIRLINES = [
  // thickness, then how low the hair reaches (on a unit head) in front, at the side and behind
  { thick: 0.009, front: 0.5, side: 0.02, back: -0.48 },
  { thick: 0.018, front: 0.48, side: -0.66, back: -0.74, flare: 0.16 },
  { thick: 0.011, front: 0.52, side: -0.05, back: -0.55 },
  { thick: 0.019, front: 0.5, side: -0.55, back: -0.92, flare: 0.08 },
  { thick: 0.014, front: 0.54, side: 0.04, back: -0.46, quiff: 0.016 },
  { thick: 0.022, front: 0.52, side: -0.12, back: -0.55, curl: 0.006 },
];

/** A shell with real thickness around the head; below the hairline it sinks inside the skull. */
function hairShell(form) {
  const h = HAIRLINES[form];
  const geometry = new THREE.SphereGeometry(1, 72, 52);
  const p = geometry.attributes.position;
  const step = THREE.MathUtils.smoothstep;
  for (let i = 0; i < p.count; i++) {
    const x = p.getX(i), y = p.getY(i), z = p.getZ(i);
    const line = z > 0 ? THREE.MathUtils.lerp(h.side, h.front, step(z, 0.3, 0.72))
      : THREE.MathUtils.lerp(h.side, h.back, step(-z, 0.1, 0.8));
    const cover = step(y, line - 0.1, line + 0.08);
    let extra = h.thick * (0.7 + 0.5 * Math.max(0, y));
    extra += (h.quiff ?? 0) * Math.max(0, y) * Math.max(0, z + 0.3 + x * 0.5);
    extra += (h.curl ?? 0) * Math.sin(x * 19) * Math.sin(y * 17 + 1) * Math.sin(z * 21 + 2);
    extra += (h.flare ?? 0) * 0.09 * Math.max(0, -y) * (1 - Math.max(0, z));
    const grow = (r, add) => THREE.MathUtils.lerp(r * 0.82, r + add, cover);
    p.setXYZ(i, x * grow(0.089, extra), y * grow(0.113, extra), z * grow(0.097, extra));
  }
  geometry.computeVertexNormals();
  return geometry.translate(0, 0.092, 0.004);
}

function buildGeometry(look) {
  const parts = [];
  const add = (geometry, color, rough, weights) => parts.push(paint(geometry, color, rough, weights));
  const { outfit, trousers, skin, hair, shoe, width: w } = look;
  const { kind, top, accent } = outfit;
  const sleeve = kind === "waistcoat" ? accent : top;
  const torsoWeights = (y) => {
    if (y < 1.0) return ["hips"];
    if (y < 1.1) return ["hips", "spine", (y - 1.0) / 0.1];
    if (y < 1.16) return ["spine"];
    if (y < 1.28) return ["spine", "chest", (y - 1.16) / 0.12];
    return ["chest"];
  };
  add(lathe([[0.02, 0.83], [0.1, 0.85], [0.138, 0.93], [0.128, 1.02], [0.1, 1.05]]).scale(w, 1, 0.7),
    trousers, 0.92, torsoWeights);
  add(yoke(lathe([[0.13, 0.93], [0.148, 0.95], [0.134, 1.08], [0.142, 1.18], [0.166, 1.29],
    [0.182, 1.37], [0.176, 1.42], [0.14, 1.455], [0.085, 1.485], [0.05, 1.5]], 32).scale(w, 1, 0.68), 0.26),
  kind === "waistcoat" ? accent : top, 0.9, torsoWeights);
  const vee = (color, width, height, y) => add(new THREE.ConeGeometry(width, height, 3, 1).rotateX(Math.PI)
    .scale(1, 1, 0.22).translate(0, y, 0.117), color, 0.85, "chest");
  const collar = (color, radius, tube) => add(new THREE.TorusGeometry(radius, tube, 10, 24)
    .rotateX(Math.PI / 2).translate(0, 1.492, 0.004), color, 0.95, "chest");
  const button = (y) => add(ball(0.009, 0.009, 0.005, 8).translate(0, y, 0.117 - (1.3 - y) * 0.1), "#17181a", 0.35, torsoWeights);
  if (kind === "knit") {
    collar(accent, 0.053, 0.019);
    add(lathe([[0.151, 0.945], [0.156, 0.96], [0.148, 1.01]], 32).scale(w, 1, 0.7), accent, 0.95, torsoWeights);
  } else if (kind === "jacket") {
    vee(accent, 0.066, 0.21, 1.372);
    collar(accent, 0.046, 0.009);
    for (const side of [1, -1]) {
      add(new THREE.BoxGeometry(0.036, 0.22, 0.012).rotateZ(side * -0.27).translate(side * 0.052, 1.37, 0.12),
        outfit.lapel, 0.85, "chest");
    }
    button(1.22);
    button(1.13);
  } else {
    // Waistcoat over a shirt: an outer shell, cut to a V in front and below the shoulders.
    const vest = [];
    for (let i = 0; i <= 20; i++) {
      const y = 0.955 + i * 0.02;
      const r = y < 1.08 ? THREE.MathUtils.lerp(0.154, 0.141, (y - 0.955) / 0.125)
        : y < 1.29 ? THREE.MathUtils.lerp(0.141, 0.172, (y - 1.08) / 0.21)
          : THREE.MathUtils.lerp(0.172, 0.187, (y - 1.29) / 0.065);
      vest.push([r, y]);
    }
    const shell = yoke(lathe(vest, 48).scale(w * 1.01, 1, 0.7), 0.2);
    const v = shell.attributes.position;
    for (let i = 0; i < v.count; i++) {
      if (v.getZ(i) > 0) v.setY(i, Math.min(v.getY(i), 1.15 + Math.abs(v.getX(i)) * 1.7));
    }
    shell.computeVertexNormals();
    add(shell, top, 0.82, torsoWeights);
    collar(accent, 0.047, 0.01);
    for (const y of [1.13, 1.075, 1.02]) button(y);
  }
  add(at(lathe([[0.048, -0.03], [0.04, 0.04], [0.042, 0.1]], 14), "neck"), skin, 0.55, "neck");

  const head = (geometry, color, rough) => add(at(geometry, "head", 0, 0, 0), color, rough, "head");
  head(ball(0.089, 0.113, 0.097, 28).translate(0, 0.092, 0.004), skin, 0.55);
  head(ball(0.014, 0.024, 0.018, 10).translate(0, 0.08, 0.101), skin, 0.55);
  for (const side of [1, -1]) {
    head(ball(0.012, 0.024, 0.016, 8).translate(side * 0.089, 0.083, -0.004), skin, 0.6);
    head(ball(0.02, 0.006, 0.008, 8).rotateZ(side * -0.08).translate(side * 0.034, 0.112, 0.092), hair, 0.7);
    head(ball(0.008, 0.005, 0.004, 8).translate(side * 0.033, 0.094, 0.096), "#2a1f1a", 0.3);
  }
  head(hairShell(look.hair_form), hair, 0.66);
  if (look.hair_form === 2) head(ball(0.05, 0.047, 0.048).translate(0, 0.165, -0.096), hair, 0.66);
  if (look.hair_form === 3) head(limb(0.08, 0.055, 0.15).scale(1.2, 1, 0.55).translate(0, 0.09, -0.07), hair, 0.66);

  for (const s of ["L", "R"]) {
    const side = s === "L" ? 1 : -1;
    // The sleeve head follows the chest a little, so no ball joint ever shows.
    const shoulderY = BIND[`ua${s}`].y;
    add(at(limb(0.048 * w, 0.038 * w, UPPER), `ua${s}`), sleeve, 0.9,
      (y) => [`ua${s}`, "chest", 0.7 * THREE.MathUtils.smoothstep(y, shoulderY - 0.07, shoulderY + 0.04)]);
    add(at(limb(0.041 * w, 0.029, FORE - 0.03), `fa${s}`), sleeve, 0.9, `fa${s}`);
    add(at(limb(0.026, 0.024, 0.04), `fa${s}`, 0, -FORE + 0.04), skin, 0.55, `fa${s}`);
    add(at(ball(0.022, 0.05, 0.034).translate(0, -0.047, 0), `h${s}`), skin, 0.55, `h${s}`);
    add(at(new THREE.CapsuleGeometry(0.011, 0.032, 3, 8).rotateX(-0.5).translate(-side * 0.008, -0.036, 0.032), `h${s}`),
      skin, 0.55, `h${s}`);
    add(at(limb(0.082 * w, 0.056 * w, THIGH), `th${s}`), trousers, 0.92, `th${s}`);
    add(at(limb(0.057 * w, 0.04, SHIN - 0.02), `sn${s}`), trousers, 0.92, `sn${s}`);
    add(at(new THREE.CapsuleGeometry(0.048, 0.13, 4, 12).rotateX(Math.PI / 2).scale(1, 0.72, 1).translate(0, -0.031, 0.052), `ft${s}`),
      shoe, 0.45, `ft${s}`);
  }

  // Role props live in the hands; a hand's -Y continues the forearm.
  if (look.role === "architect") {
    add(at(new THREE.BoxGeometry(0.006, 0.34, 0.036).translate(-0.02, -0.14, 0.012), "hR"), "#c49a4e", 0.3, "hR");
  }
  if (look.role === "author") {
    add(at(new THREE.CylinderGeometry(0.006, 0.004, 0.14, 8).rotateX(0.7).translate(0.012, -0.085, 0.02), "hR"), "#14181b", 0.3, "hR");
    add(at(new THREE.BoxGeometry(0.008, 0.22, 0.16).translate(0.02, -0.09, 0.03), "hL"), "#e4ddcc", 0.85, "hL");
  }
  if (look.role === "auditor") {
    add(at(new THREE.TorusGeometry(0.043, 0.007, 8, 24).rotateY(Math.PI / 2).translate(0, -0.135, 0.02), "hL"), "#c49a4e", 0.28, "hL");
    add(at(new THREE.CylinderGeometry(0.006, 0.008, 0.07, 8).translate(0, -0.07, 0.02), "hL"), "#3a2418", 0.5, "hL");
    add(at(new THREE.CylinderGeometry(0.024, 0.03, 0.03, 14).translate(0, -0.125, 0), "hR"), "#3a2418", 0.45, "hR");
    add(at(ball(0.022, 0.028, 0.022, 10).translate(0, -0.092, 0), "hR"), "#c49a4e", 0.3, "hR");
  }
  if (look.role === "member") {
    add(at(new THREE.BoxGeometry(0.014, 0.24, 0.19).translate(0.026, -0.1, 0.02), "hL"), "#8a7a5c", 0.8, "hL");
  }
  const merged = mergeGeometries(parts);
  parts.forEach((part) => part.dispose());
  return merged;
}

// --- looks -------------------------------------------------------------------

// Garments that read differently at a glance, from the room's muted palette.
export const OUTFITS = [
  { kind: "jacket", top: "#2f4466", lapel: "#24354f", accent: "#d9d2c2" },
  { kind: "knit", top: "#5c6e4e", accent: "#4a5a3f" },
  { kind: "waistcoat", top: "#343b42", accent: "#8fadc4" },
  { kind: "jacket", top: "#8a6a45", lapel: "#705537", accent: "#e3dccb" },
  { kind: "knit", top: "#c4b89c", accent: "#ab9f85" },
  { kind: "waistcoat", top: "#54664a", accent: "#d9d2c2" },
  { kind: "knit", top: "#3f6463", accent: "#345352" },
  { kind: "jacket", top: "#4a5258", lapel: "#3a4147", accent: "#7f9db5" },
  { kind: "knit", top: "#8c7440", accent: "#766235" },
];
const TROUSERS = ["#2a3036", "#3c3a35", "#4b463d", "#232c3c"];
const SKIN = ["#d8b697", "#b58664", "#8a6046", "#e0c2a6", "#9f7254", "#c49a78"];
const HAIR = ["#241b16", "#46301f", "#736250", "#131316", "#aaa296", "#5a3b26"];

function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

export function roleOf(card) {
  const text = `${(card.capabilities ?? []).join(" ")} ${card.agent_id}`.toLowerCase();
  if (/audit|verif|\bqa\b|-qa|grade/.test(text)) return "auditor";
  if (/architect|curriculum|orchestrat/.test(text)) return "architect";
  if (/author|pedagog|write|lesson/.test(text)) return "author";
  return "member";
}

/** `worn` holds the outfits already in the room, so neighbours do not dress alike. */
export function lookFor(card, worn = new Set()) {
  const h = hash(card.agent_id);
  let outfit = h % OUTFITS.length;
  for (let i = 0; i < OUTFITS.length && worn.has(outfit); i++) outfit = (outfit + 1) % OUTFITS.length;
  const pick = (list, shift) => list[(h >>> shift) % list.length];
  return {
    role: roleOf(card), outfitIndex: outfit, outfit: OUTFITS[outfit], top: OUTFITS[outfit].top, trousers: pick(TROUSERS, 4), skin: pick(SKIN, 7),
    hair: pick(HAIR, 11), hair_form: (h >>> 15) % 6, shoe: (h >>> 19) % 2 ? "#17181a" : "#3b2a20",
    width: 0.93 + ((h >>> 20) % 9) * 0.02, scale: 0.97 + ((h >>> 24) % 7) * 0.012,
    seed: (h % 1000) / 1000,
  };
}

// --- rig ---------------------------------------------------------------------

export function createBody(look) {
  const bones = BONES.map(([name, , x, y, z]) => {
    const bone = new THREE.Bone();
    bone.name = name;
    bone.position.set(x, y, z);
    return bone;
  });
  BONES.forEach(([, parent], i) => parent && bones[INDEX[parent]].add(bones[i]));
  const mesh = new THREE.SkinnedMesh(buildGeometry(look), bodyMaterial());
  mesh.add(bones[0]);
  mesh.updateMatrixWorld(true);
  mesh.bind(new THREE.Skeleton(bones));
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  // Fixed generous bounds: recomputing them for a skinned mesh every frame is wasteful.
  mesh.boundingSphere = new THREE.Sphere(V(0, 0.9, 0), 1.5);
  const bone = Object.fromEntries(bones.map((b) => [b.name, b]));
  return { mesh, pose: (p) => applyPose(bone, p), dispose: () => mesh.geometry.dispose() };
}

const scratch = {
  dir: V(), bend: V(), mid: V(), x: V(), y: V(), z: V(), m: new THREE.Matrix4(), e: new THREE.Euler(),
  qSpine: new THREE.Quaternion(), qChest: new THREE.Quaternion(), qa: new THREE.Quaternion(),
  qb: new THREE.Quaternion(), inv: new THREE.Quaternion(), hips: V(), spine: V(), chest: V(),
  root: V(), end: V(),
};

/** World (figure space) orientation of a bone whose -Y points from `from` to `to`. */
function aim(out, from, to, forward) {
  const s = scratch;
  s.y.subVectors(from, to).normalize();
  s.z.copy(forward).addScaledVector(s.y, -forward.dot(s.y)).normalize();
  s.x.crossVectors(s.y, s.z);
  return out.setFromRotationMatrix(s.m.makeBasis(s.x, s.y, s.z));
}

/** Two-bone IK: `side` is +1 when the joint points forward (knee), -1 when backward (elbow). */
function reach(upper, lower, parentQ, root, target, a, b, pole, side) {
  const s = scratch;
  s.dir.subVectors(target, root);
  const d = THREE.MathUtils.clamp(s.dir.length(), Math.abs(a - b) + 0.02, a + b - 0.002);
  s.dir.normalize();
  const cos = THREE.MathUtils.clamp((a * a + d * d - b * b) / (2 * a * d), -1, 1);
  s.bend.copy(pole).addScaledVector(s.dir, -pole.dot(s.dir)).normalize();
  s.mid.copy(root).addScaledVector(s.dir, a * cos).addScaledVector(s.bend, a * Math.sqrt(1 - cos * cos));
  s.end.copy(root).addScaledVector(s.dir, d);
  s.bend.multiplyScalar(side);
  aim(s.qa, root, s.mid, s.bend);
  aim(s.qb, s.mid, s.end, s.bend);
  upper.quaternion.copy(s.inv.copy(parentQ).invert()).multiply(s.qa);
  lower.quaternion.copy(s.inv.copy(s.qa).invert()).multiply(s.qb);
}

const POLE = { armL: V(0.7, -0.25, -0.7), armR: V(-0.7, -0.25, -0.7), leg: V(0, 0.1, 1) };
const IDENTITY = new THREE.Quaternion();
const target = V();

// p: {hipY, hipZ, lean, twist, roll, headYaw, headPitch, breath, lx,ly,lz, rx,ry,rz, flx,fly,flz, frx,fry,frz}
function applyPose(bone, p) {
  const s = scratch;
  bone.hips.position.set(0, p.hipY, p.hipZ);
  bone.spine.quaternion.setFromEuler(s.e.set(p.lean * 0.6, p.twist * 0.5, p.roll));
  bone.chest.quaternion.setFromEuler(s.e.set(p.lean * 0.4 - p.breath * 0.012, p.twist * 0.5, 0));
  bone.chest.scale.setScalar(1 + p.breath * 0.012);
  bone.neck.quaternion.setFromEuler(s.e.set(p.headPitch * 0.4 - p.lean * 0.4, p.headYaw * 0.4, -p.roll * 0.5));
  bone.head.quaternion.setFromEuler(s.e.set(p.headPitch * 0.6 - p.lean * 0.3, p.headYaw * 0.6, 0));
  s.hips.set(0, p.hipY, p.hipZ);
  s.qSpine.copy(bone.spine.quaternion);
  s.qChest.copy(s.qSpine).multiply(bone.chest.quaternion);
  s.spine.set(0, 0.08, 0).add(s.hips);
  s.chest.set(0, 0.2, 0).applyQuaternion(s.qSpine).add(s.spine);
  for (const [side, prefix] of [[1, "l"], [-1, "r"]]) {
    const S = side > 0 ? "L" : "R";
    s.root.set(side * 0.19, 0.18, 0).applyQuaternion(s.qChest).add(s.chest);
    target.set(p[`${prefix}x`], p[`${prefix}y`], p[`${prefix}z`]);
    reach(bone[`ua${S}`], bone[`fa${S}`], s.qChest, s.root, target, UPPER, FORE,
      side > 0 ? POLE.armL : POLE.armR, -1);
    s.root.set(side * 0.095, -0.02, 0).add(s.hips);
    target.set(p[`f${prefix}x`], p[`f${prefix}y`], p[`f${prefix}z`]);
    reach(bone[`th${S}`], bone[`sn${S}`], IDENTITY, s.root, target, THIGH, SHIN, POLE.leg, 1);
    // Keep the sole flat on the floor whatever the shin does.
    s.qa.copy(bone[`th${S}`].quaternion).multiply(bone[`sn${S}`].quaternion);
    bone[`ft${S}`].quaternion.copy(s.qa.invert());
  }
}

export { ANKLE };
