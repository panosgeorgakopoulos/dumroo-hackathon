// HDR in, one tone map, then a display-space grade. Bloom only catches values above 1,
// which in this scene are lamp bulbs, lit city windows and ledger pulses.
import * as THREE from "../vendor/three/three.module.js";
import { EffectComposer } from "../vendor/three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "../vendor/three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "../vendor/three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "../vendor/three/addons/postprocessing/OutputPass.js";
import { ShaderPass } from "../vendor/three/addons/postprocessing/ShaderPass.js";
import { FXAAPass } from "../vendor/three/addons/postprocessing/FXAAPass.js";

const grade = {
  uniforms: { tDiffuse: { value: null }, time: { value: 0 }, alarm: { value: 0 } },
  vertexShader: /* glsl */ `
    varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
  fragmentShader: /* glsl */ `
    uniform sampler2D tDiffuse;
    uniform float time, alarm;
    varying vec2 vUv;
    void main() {
      vec3 c = texture2D(tDiffuse, vUv).rgb;
      // lift, gamma, gain
      c = c * vec3(1.035, 1.015, 0.99) + vec3(0.004, 0.008, 0.014) * (1.0 - c);
      c = pow(max(c, 0.0), vec3(0.97));
      // split toning: cool shadows, warm highlights
      float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
      c += vec3(-0.012, 0.002, 0.022) * (1.0 - smoothstep(0.0, 0.45, l));
      c += vec3(0.022, 0.008, -0.018) * smoothstep(0.45, 1.0, l);
      c = mix(c, c * c * (3.0 - 2.0 * c), 0.14);
      c = mix(c, vec3(l) * vec3(0.72, 0.88, 1.12), alarm * 0.55);
      vec2 d = vUv - vec2(0.47, 0.52);
      c *= 1.0 - 0.34 * smoothstep(0.28, 0.82, length(d));
      float grain = fract(sin(dot(gl_FragCoord.xy + fract(time) * 71.7, vec2(12.9898, 78.233))) * 43758.5453);
      c += (grain - 0.5) * 0.016;
      gl_FragColor = vec4(c, 1.0);
    }`,
};

export function createPost(renderer, scene, camera, quality) {
  const target = new THREE.WebGLRenderTarget(1, 1, {
    type: THREE.HalfFloatType, samples: quality === "low" ? 0 : 2,
  });
  const composer = new EffectComposer(renderer, target);
  const passes = [new RenderPass(scene, camera)];
  const bloom = new UnrealBloomPass(new THREE.Vector2(256, 256), 0.42, 0.5, 1.15);
  // Bloom is soft by nature: half the resolution costs a quarter and looks the same.
  const sizeBloom = bloom.setSize.bind(bloom);
  bloom.setSize = (width, height) => sizeBloom(width / 2, height / 2);
  if (quality !== "low") passes.push(bloom);
  passes.push(new OutputPass());
  const colour = new ShaderPass(grade);
  passes.push(colour);
  if (quality === "low") passes.push(new FXAAPass());
  passes.forEach((pass) => composer.addPass(pass));
  let alarm = 0;

  return {
    setSize(width, height, pixelRatio) {
      composer.setPixelRatio(pixelRatio);
      composer.setSize(width, height);
    },
    setAlarm(active) {
      alarm = active ? 1 : 0;
    },
    update(dt, time) {
      const uniforms = colour.uniforms;
      uniforms.time.value = time;
      uniforms.alarm.value += Math.max(-dt / 0.6, Math.min(dt / 0.6, alarm - uniforms.alarm.value));
    },
    render: (dt) => composer.render(dt),
    dispose() {
      passes.forEach((pass) => pass.dispose?.());
      bloom.dispose();
      composer.dispose();
    },
  };
}
