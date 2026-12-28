import * as THREE from "../vendor/three/three.module.js";
import { OrbitControls } from "../vendor/three/addons/controls/OrbitControls.js";
import { RoomEnvironment } from "../vendor/three/addons/environments/RoomEnvironment.js";
import { CSS2DRenderer } from "../vendor/three/addons/renderers/CSS2DRenderer.js";
import { createMaterials } from "./materials.js";
import { buildOffice } from "./office.js";
import { createFloorReflection } from "./reflections.js";
import { createPost } from "./post.js";

export const palette = {
  ink: "#0d1114", slate: "#171d21", line: "#2b3439", bone: "#ece6d8", ash: "#9aa5a6",
  brass: "#d2a24c", dusk: "#6f9fc0", moss: "#7fae7a", rust: "#d9603b",
};

// Metres. Floor is y = 0, the table stands at the origin.
export const LAYOUT = {
  room: { halfX: 9, back: -8.4, front: 10, height: 6.4 },
  table: { radius: 2.4, height: 0.76 },
  seatRadius: 2.82,
  seatHeight: 0.47,
  ringRadius: 1.5,
  // [x, z, yaw]: the desk anchor is where its worker sits, +Z pointing over the desk into the room.
  desks: [
    ...[-4.1, -2.05, 0, 2.05, 4.1].map((x) => [x, -7.45, 0]),
    ...[-2.6, 0.1, 2.8, 5.5].map((z) => [-8.1, z, Math.PI / 2]),
    ...[0.9, 3.4, 5.9].map((z) => [8.1, z, -Math.PI / 2]),
  ],
  auditBooth: [-6.7, -6.1, Math.PI / 4.5],
  blindBooth: [6.7, -6.1, -Math.PI / 4.5],
  vault: [7.75, -2.3, -Math.PI / 2],
  door: [8.85, 8.2, -Math.PI / 2],
  lectern: [0, -4.6, 0],
};

const VIEWS = {
  office: { position: [3.1, 4.3, 9.7], target: [0.15, 0.95, -1.0], fov: 43 },
  table: { position: [1.9, 5.7, 10.1], target: [0, 0.82, 0], fov: 38 },
};

// Anchors: origin on the floor, +Z faces "forward". userData.seatHeight gives the chair's sitting surface.
// ledgerRing is the exception: its origin is the centre of the ring on the table top.
function createAnchors(scene) {
  const anchor = (name, [x, z, yaw], y = 0) => {
    const node = new THREE.Object3D();
    node.name = name;
    node.position.set(x, y, z);
    node.rotation.y = yaw;
    node.userData.seatHeight = LAYOUT.seatHeight;
    scene.add(node);
    node.updateMatrixWorld(true);
    return node;
  };
  const r = LAYOUT.seatRadius;
  const seats = Array.from({ length: 12 }, (_, i) => {
    const a = (i / 12) * Math.PI * 2; // seat 0 is at +Z, nearest the camera; indices run towards +X
    return anchor(`seat-${i}`, [Math.sin(a) * r, Math.cos(a) * r, a + Math.PI]);
  });
  return {
    seats,
    desks: LAYOUT.desks.map((d, i) => anchor(`desk-${i}`, d)),
    auditBooth: anchor("audit-booth", LAYOUT.auditBooth),
    blindBooth: anchor("blind-booth", LAYOUT.blindBooth),
    vault: anchor("vault", LAYOUT.vault),
    door: anchor("door", LAYOUT.door),
    lectern: anchor("lectern", LAYOUT.lectern),
    ledgerRing: anchor("ledger-ring", [0, 0, 0], LAYOUT.table.height),
  };
}

function pickQuality(renderer) {
  const forced = new URLSearchParams(location.search).get("quality");
  if (["high", "medium", "low"].includes(forced)) return forced;
  const gl = renderer.getContext();
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  const name = info ? String(gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) : "";
  if (/swiftshader|llvmpipe|software/i.test(name)) return "low";
  return (navigator.hardwareConcurrency || 8) <= 4 ? "medium" : "high";
}

export function createStage(host) {
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("webgl2", { antialias: false, powerPreference: "high-performance" });
  if (!context) throw new Error("WebGL2 is not available");
  const renderer = new THREE.WebGLRenderer({ canvas, context });
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.12;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.shadowMap.autoUpdate = false;
  renderer.info.autoReset = false;
  canvas.style.display = "block";
  canvas.style.touchAction = "none";
  host.append(canvas);

  const labelRenderer = new CSS2DRenderer();
  const labelLayer = labelRenderer.domElement;
  Object.assign(labelLayer.style, { position: "absolute", left: "0", top: "0", pointerEvents: "none" });
  if (getComputedStyle(host).position === "static") host.style.position = "relative";
  host.append(labelLayer);

  const quality = pickQuality(renderer);
  const motionQuery = matchMedia("(prefers-reduced-motion: reduce)");

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(palette.ink);
  scene.fog = new THREE.FogExp2(0x131c26, 0.012);
  const camera = new THREE.PerspectiveCamera(40, 1, 0.3, 160);
  camera.layers.enable(1); // layer 1: small things the floor reflection can do without

  const pmrem = new THREE.PMREMGenerator(renderer);
  const room = new RoomEnvironment();
  const environment = pmrem.fromScene(room, 0.04);
  scene.environment = environment.texture;
  scene.environmentIntensity = 0.22;
  room.dispose();
  pmrem.dispose();

  const anchors = createAnchors(scene);
  const materials = createMaterials(renderer);
  const office = buildOffice({ scene, materials, layout: LAYOUT, anchors, palette, quality });
  const reflection = createFloorReflection({ renderer, scene, camera, office, quality });
  const post = createPost(renderer, scene, camera, quality);

  const controls = new OrbitControls(camera, canvas);
  Object.assign(controls, {
    enableDamping: true, dampingFactor: 0.08, enablePan: false, rotateSpeed: 0.45, zoomSpeed: 0.6,
    minDistance: 3.2, maxDistance: 13.5, minPolarAngle: 0.75, maxPolarAngle: 1.45,
    minAzimuthAngle: -0.85, maxAzimuthAngle: 0.95,
  });

  const frames = [];
  let tween = null;
  let idle = 0;
  let pixelRatio = Math.min(devicePixelRatio || 1, quality === "high" ? 2 : quality === "medium" ? 1.5 : 1);

  function pose(viewName) {
    if (viewName?.isObject3D) {
      const target = viewName.getWorldPosition(new THREE.Vector3());
      target.y += 0.9;
      const out = camera.position.clone().sub(target).setY(0).normalize();
      // Stand on the room side of the object, so walls never come between.
      if (target.length() > 4) out.set(-target.x, 0, -target.z).normalize();
      const position = target.clone().addScaledVector(out, 3.8);
      position.y = 2.6;
      return { position, target, fov: 38 };
    }
    const view = VIEWS[viewName] ?? VIEWS.office;
    const position = new THREE.Vector3(...view.position);
    const target = new THREE.Vector3(...view.target);
    // Narrow windows widen the lens: moving back would put the camera behind the front shelves.
    const width = host.clientWidth || 1440, height = host.clientHeight || 900;
    // The seated table spans about 690 px at 900 px tall; keep it inside the gap between the docks.
    const free = width >= 1000 ? width - (width >= 1280 ? 660 : 560) : width;
    const crowding = width >= 1000 ? (720 * height) / 900 / free : (1.4 * height) / width;
    const widen = Math.min(1.55, Math.max(1, crowding));
    const fov = 2 * THREE.MathUtils.radToDeg(Math.atan(Math.tan(THREE.MathUtils.degToRad(view.fov) / 2) * widen));
    return { position, target, fov };
  }

  let currentView = "office";
  function flyTo(viewName, instant = false) {
    if (typeof viewName === "string") currentView = viewName;
    const to = pose(viewName);
    const duration = instant ? 0 : motionQuery.matches ? 0.15 : 0.9;
    controls.maxDistance = Math.max(13.5, to.position.distanceTo(to.target));
    tween = {
      t: 0, duration, to,
      from: { position: camera.position.clone(), target: controls.target.clone(), fov: camera.fov },
    };
    if (instant) step(1);
  }

  function step(dt) {
    if (!tween) return;
    tween.t += dt;
    const k = tween.duration ? Math.min(1, tween.t / tween.duration) : 1;
    const e = 1 - (1 - k) ** 3;
    camera.position.lerpVectors(tween.from.position, tween.to.position, e);
    controls.target.lerpVectors(tween.from.target, tween.to.target, e);
    camera.fov = THREE.MathUtils.lerp(tween.from.fov, tween.to.fov, e);
    camera.updateProjectionMatrix();
    camera.lookAt(controls.target);
    if (k === 1) tween = null;
  }

  function resize() {
    const width = Math.max(1, host.clientWidth), height = Math.max(1, host.clientHeight);
    renderer.setPixelRatio(pixelRatio);
    renderer.setSize(width, height, false);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    labelRenderer.setSize(width, height);
    camera.aspect = width / height;
    // Docked panels: centre the subject in the free area (left 280, right 380, bottom 90 px).
    if (width >= 1000) camera.setViewOffset(width, height, width >= 1280 ? 60 : 48, 20, width, height);
    else camera.clearViewOffset();
    camera.updateProjectionMatrix();
    post.setSize(width, height, pixelRatio);
    reflection.setSize(width * pixelRatio, height * pixelRatio);
  }

  const clock = new THREE.Timer();
  let time = 0, slow = 0, count = 0, frameIndex = 0;

  function frame() {
    clock.update();
    const raw = clock.getDelta();
    const dt = Math.min(raw, 0.05);
    time += dt;
    idle += dt;
    step(dt);
    const drifting = !tween && !motionQuery.matches && idle > 4;
    if (!tween) controls.update();
    // Drift is added around the orbit pose and removed again, so it never accumulates.
    const drift = drifting ? Math.sin((idle - 4) * 0.11) * Math.min(1, (idle - 4) / 6) * 0.11 : 0;
    camera.position.x += drift;
    camera.lookAt(controls.target);
    office.update(dt, time);
    post.update(dt, time);
    for (const fn of frames) fn(dt, time);
    renderer.info.reset();
    // Figures move slowly: the lamp's shadow at half rate is indistinguishable. The dusk shadow is
    // mostly furniture, so it is redrawn only now and then.
    if (frameIndex % 2 === 0) renderer.shadowMap.needsUpdate = true;
    if (frameIndex % 30 === 0) office.refreshShadows();
    frameIndex++;
    reflection.render();
    post.render(dt);
    labelRenderer.render(scene, camera);
    camera.position.x -= drift;

    // Lower the resolution if frames stay slow.
    slow += raw;
    if (++count === 90) {
      if (slow / count > 1 / 52 && pixelRatio > 1) {
        pixelRatio = Math.max(1, pixelRatio - 0.25);
        resize();
      }
      slow = count = 0;
    }
  }

  const stopDrift = () => { idle = 0; tween = null; };
  canvas.addEventListener("pointerdown", stopDrift);
  canvas.addEventListener("wheel", stopDrift, { passive: true });
  const onVisibility = () => {
    clock.reset();
    renderer.setAnimationLoop(document.hidden ? null : frame);
  };
  document.addEventListener("visibilitychange", onVisibility);
  const onLost = (event) => { event.preventDefault(); renderer.setAnimationLoop(null); };
  const onRestored = () => { renderer.setAnimationLoop(frame); };
  canvas.addEventListener("webglcontextlost", onLost);
  canvas.addEventListener("webglcontextrestored", onRestored);

  resize();
  flyTo("office", true);
  renderer.setAnimationLoop(frame);

  return {
    scene, camera, renderer, quality, anchors, materials, palette,
    labels: labelRenderer,
    get reducedMotion() { return motionQuery.matches; },
    table: {
      radius: LAYOUT.table.radius, height: LAYOUT.table.height,
      centre: new THREE.Vector3(0, LAYOUT.table.height, 0),
    },
    ring: office.ring ?? { setCount() {}, pulse() {}, setBroken() {} },
    onFrame(fn) {
      frames.push(fn);
      return () => frames.splice(frames.indexOf(fn) >>> 0, 1);
    },
    setAlarm(active) {
      office.setAlarm(active);
      post.setAlarm(active);
    },
    flyTo,
    resize() { resize(); flyTo(currentView, true); },
    dispose() {
      renderer.setAnimationLoop(null);
      document.removeEventListener("visibilitychange", onVisibility);
      canvas.removeEventListener("webglcontextlost", onLost);
      canvas.removeEventListener("webglcontextrestored", onRestored);
      controls.dispose();
      office.dispose();
      reflection.dispose();
      post.dispose();
      materials.dispose();
      environment.dispose();
      renderer.dispose();
      canvas.remove();
      labelLayer.remove();
    },
  };
}
