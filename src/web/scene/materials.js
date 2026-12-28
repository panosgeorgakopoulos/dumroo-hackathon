// Procedural PBR: each surface is one height field from which colour, normal and roughness derive.
// Every field is periodic, so textures wrap without a seam. UVs elsewhere are in metres.
import * as THREE from "../vendor/three/three.module.js";

function hash(x, y) {
  let h = Math.imul(x | 0, 374761393) + Math.imul(y | 0, 668265263);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

function noise(u, v, fu, fv) {
  const x = u * fu, y = v * fv;
  const ix = Math.floor(x), iy = Math.floor(y);
  let tx = x - ix, ty = y - iy;
  tx *= tx * (3 - 2 * tx);
  ty *= ty * (3 - 2 * ty);
  const x0 = ((ix % fu) + fu) % fu, x1 = (x0 + 1) % fu;
  const y0 = ((iy % fv) + fv) % fv, y1 = (y0 + 1) % fv;
  const a = hash(x0, y0), b = hash(x1, y0), c = hash(x0, y1), d = hash(x1, y1);
  return a + (b - a) * tx + (c - a) * ty + (a - b - c + d) * tx * ty;
}

const fbm = (u, v, fu, fv, octaves = 4) => {
  let sum = 0, amp = 0.5;
  for (let i = 0; i < octaves; i++) {
    sum += amp * noise(u, v, fu << i, fv << i);
    amp *= 0.5;
  }
  return sum / (1 - 0.5 ** octaves);
};

const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
const smooth = (a, b, x) => {
  const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

function dataTexture(data, size, colorSpace, anisotropy) {
  const texture = new THREE.DataTexture(data, size, size, THREE.RGBAFormat);
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.anisotropy = anisotropy;
  texture.colorSpace = colorSpace;
  texture.needsUpdate = true;
  return texture;
}

// sample(u, v) -> { h, color: [r, g, b] in sRGB bytes, rough }
function surface(size, metres, bump, anisotropy, sample) {
  const height = new Float32Array(size * size);
  const color = new Uint8Array(size * size * 4);
  const rough = new Uint8Array(size * size * 4);
  const normal = new Uint8Array(size * size * 4);
  for (let y = 0, i = 0; y < size; y++) {
    for (let x = 0; x < size; x++, i++) {
      const s = sample(x / size, y / size);
      height[i] = s.h;
      color.set([s.color[0], s.color[1], s.color[2], 255], i * 4);
      const r = s.rough * 255;
      rough.set([r, r, r, 255], i * 4);
    }
  }
  const scale = (bump * size) / (2 * metres); // bump is the height field's depth in metres
  for (let y = 0, i = 0; y < size; y++) {
    for (let x = 0; x < size; x++, i++) {
      const dx = (height[y * size + ((x + 1) % size)] - height[y * size + ((x + size - 1) % size)]) * scale;
      const dy = (height[((y + 1) % size) * size + x] - height[((y + size - 1) % size) * size + x]) * scale;
      const l = Math.hypot(dx, dy, 1);
      normal.set([127.5 - (dx / l) * 127.5, 127.5 - (dy / l) * 127.5, 127.5 + 127.5 / l, 255], i * 4);
    }
  }
  const maps = {
    map: dataTexture(color, size, THREE.SRGBColorSpace, anisotropy),
    normalMap: dataTexture(normal, size, THREE.NoColorSpace, anisotropy),
    roughnessMap: dataTexture(rough, size, THREE.NoColorSpace, anisotropy),
  };
  for (const texture of Object.values(maps)) texture.repeat.set(1 / metres, 1 / metres);
  return maps;
}

export function createMaterials(renderer) {
  const aniso = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  const textures = [];
  const make = (maps, options = {}, Type = THREE.MeshStandardMaterial) => {
    textures.push(...Object.values(maps));
    return new Type({ ...maps, roughness: 1, metalness: 0, ...options });
  };

  const walnutMaps = (size, metres) => surface(size, metres, 0.0008, aniso, (u, v) => {
    const warp = fbm(u, v, 3, 5) * 3.2 + fbm(u, v, 1, 2, 2) * 5;
    const t = v * 22 + warp;
    const ring = smooth(0.45, 0.95, t - Math.floor(t)) * (0.5 + noise(u, v, 4, 40));
    const streak = fbm(u, v, 6, 180, 3);
    const pore = smooth(0.62, 0.9, noise(u, v, 240, 480));
    const figure = fbm(u, v, 3, 3);
    let color = mix([104, 66, 41], [58, 35, 22], Math.min(1, ring * 0.75 + (streak - 0.45) * 0.9));
    color = mix(color, [128, 84, 50], smooth(0.5, 0.75, figure) * 0.45);
    color = mix(color, [34, 20, 13], pore * 0.1);
    return { h: 0.5 - pore * 0.04 - ring * 0.08, color, rough: 0.34 + ring * 0.08 + pore * 0.04 };
  });

  const stoneMaps = surface(1024, 6, 0.004, aniso, (u, v) => {
    // Five 1.2 m slabs a side; each samples its own part of the field so the joints are believable.
    const sx = Math.floor(u * 5), sy = Math.floor(v * 5);
    const ou = u + hash(sx, sy), ov = v + hash(sy + 7, sx);
    const wu = ou + fbm(ou, ov, 4, 4) * 0.35, wv = ov + fbm(ov, ou, 4, 4) * 0.35;
    const vein = 1 - smooth(0, 0.035, Math.abs(fbm(wu, wv, 3, 3, 5) - 0.47));
    const fine = 1 - smooth(0, 0.014, Math.abs(fbm(wu, wv, 9, 9, 4) - 0.5));
    const cloud = fbm(ou, ov, 6, 6, 5);
    const speck = noise(u, v, 512, 512);
    const joint = Math.min(
      Math.min((u * 5) % 1, 1 - ((u * 5) % 1)), Math.min((v * 5) % 1, 1 - ((v * 5) % 1)));
    const gap = 1 - smooth(0.001, 0.006, joint);
    let color = mix([30, 35, 39], [52, 59, 63], smooth(0.3, 0.72, cloud) + (speck - 0.5) * 0.35);
    color = mix(color, [126, 128, 122], vein * 0.55 * smooth(0.35, 0.65, noise(ou, ov, 5, 5)));
    color = mix(color, [96, 100, 100], fine * 0.3);
    color = mix(color, [9, 11, 12], gap);
    return { h: 0.5 - gap * 0.6 + (cloud - 0.5) * 0.08, color,
      rough: gap ? 0.8 : 0.13 + cloud * 0.22 + vein * 0.05 + (speck - 0.5) * 0.025 };
  });

  const brassMaps = surface(256, 0.5, 0.00025, aniso, (u, v) => {
    const brush = fbm(u, v, 3, 128, 2) * 0.7 + noise(u, v, 8, 256) * 0.3;
    const tarnish = fbm(u, v, 3, 3);
    return { h: brush, color: mix([214, 168, 92], [176, 134, 70], tarnish * 0.8 + (brush - 0.5) * 0.4),
      rough: 0.24 + brush * 0.14 + tarnish * 0.1 };
  });

  const linenMaps = surface(256, 0.4, 0.001, aniso, (u, v) => {
    const warp = Math.sin(u * Math.PI * 2 * 64) * (0.6 + noise(u, v, 64, 6));
    const weft = Math.sin(v * Math.PI * 2 * 64) * (0.6 + noise(u, v, 6, 64));
    const h = 0.5 + (warp + weft) * 0.17;
    return { h, color: mix([136, 126, 108], [186, 176, 156], h), rough: 0.92 };
  });

  const leatherMaps = surface(256, 0.35, 0.0012, aniso, (u, v) => {
    const cell = Math.abs(fbm(u, v, 28, 28, 3) - 0.5) * 2;
    const wear = fbm(u, v, 3, 3);
    return { h: smooth(0, 0.35, cell), color: mix([54, 38, 30], [84, 58, 42], wear * cell + 0.15),
      rough: 0.46 + (1 - cell) * 0.18 };
  });

  const plasterMaps = surface(512, 2.5, 0.006, aniso, (u, v) => {
    const h = fbm(u, v, 10, 10, 5), cloud = fbm(u, v, 3, 3, 3);
    return { h, color: mix([58, 66, 70], [82, 88, 88], cloud + (h - 0.5) * 0.3), rough: 0.86 };
  });

  const flutedMaps = surface(256, 0.5, 0.012, aniso, (u, v) => {
    const h = Math.abs(Math.sin(u * Math.PI * 12));
    return { h, color: [176, 196, 206], rough: 0.3 + noise(u, v, 96, 96) * 0.15 };
  });

  const materials = {
    walnut: make(walnutMaps(512, 1.1), { envMapIntensity: 0.9 }),
    tableTop: make(walnutMaps(1024, 2.4),
      { clearcoat: 0.55, clearcoatRoughness: 0.18 }, THREE.MeshPhysicalMaterial),
    stone: make(stoneMaps, { metalness: 0.05, envMapIntensity: 0.5 }),
    brass: make(brassMaps, { metalness: 1, envMapIntensity: 1.6 }),
    steel: make(brassMaps, { metalness: 0.75, color: 0x9aa6b4, envMapIntensity: 1.8 }),
    linen: make(linenMaps),
    leather: make(leatherMaps),
    plaster: make(plasterMaps),
    fluted: make(flutedMaps, {
      transparent: true, opacity: 0.62, depthWrite: false, side: THREE.DoubleSide, metalness: 0.1,
      envMapIntensity: 1.8,
    }),
    glass: new THREE.MeshStandardMaterial({
      color: 0x8fb4c4, roughness: 0.04, metalness: 0.2, transparent: true, opacity: 0.11,
      depthWrite: false, side: THREE.DoubleSide, envMapIntensity: 2.5,
    }),
    dark: new THREE.MeshStandardMaterial({ color: 0x14181b, roughness: 0.48, metalness: 0.55 }),
    // White, tinted per instance.
    cloth: new THREE.MeshStandardMaterial({ roughness: 0.78 }),
  };
  materials.dispose = () => {
    for (const material of Object.values(materials)) if (material.isMaterial) material.dispose();
    textures.forEach((texture) => texture.dispose());
  };
  return materials;
}
