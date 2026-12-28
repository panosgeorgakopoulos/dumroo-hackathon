// Planar floor reflection: the room is rendered again from a mirrored camera and mixed into the
// stone's own shading, blurred by the stone's roughness and weighted by Fresnel.
import * as THREE from "../vendor/three/three.module.js";

export function createFloorReflection({ renderer, scene, camera, office, quality }) {
  const floor = office.floor;
  if (quality === "low" || !floor) return { render() {}, setSize() {}, dispose() {} };
  const target = new THREE.WebGLRenderTarget(1, 1, {
    type: THREE.HalfFloatType, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter,
    samples: 0,
  });
  const uniforms = {
    reflectionMap: { value: target.texture },
    reflectionMatrix: { value: new THREE.Matrix4() },
  };
  floor.material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms);
    shader.vertexShader = shader.vertexShader
      .replace("#include <common>", "#include <common>\nuniform mat4 reflectionMatrix;\nvarying vec4 vReflect;\nvarying vec2 vFloor;")
      .replace("#include <project_vertex>", `#include <project_vertex>
        vec4 floorWorld = modelMatrix * vec4(transformed, 1.0);
        vReflect = reflectionMatrix * floorWorld;
        vFloor = floorWorld.xz;`);
    shader.fragmentShader = shader.fragmentShader
      .replace("#include <common>", "#include <common>\nuniform sampler2D reflectionMap;\nvarying vec4 vReflect;\nvarying vec2 vFloor;")
      .replace("#include <opaque_fragment>", `
        {
          // The normal map's slope bends the mirror image, as a honed surface does.
          vec3 flatNormal = normalize((viewMatrix * vec4(0.0, 1.0, 0.0, 0.0)).xyz);
          vec2 uvR = vReflect.xy / vReflect.w + (normal.xy - flatNormal.xy) * 0.018;
          float lod = clamp(roughnessFactor * 11.0 - 0.2, 1.1, 6.0);
          vec2 texel = exp2(lod) / vec2(textureSize(reflectionMap, 0));
          vec3 mirror = textureLod(reflectionMap, uvR, lod).rgb * 2.0;
          mirror += textureLod(reflectionMap, uvR + texel * vec2(0.9, 0.4), lod).rgb;
          mirror += textureLod(reflectionMap, uvR + texel * vec2(-0.4, 0.9), lod).rgb;
          mirror += textureLod(reflectionMap, uvR + texel * vec2(-0.9, -0.4), lod).rgb;
          mirror += textureLod(reflectionMap, uvR + texel * vec2(0.4, -0.9), lod).rgb;
          mirror /= 6.0;
          float facing = saturate(dot(normalize(vViewPosition), flatNormal));
          float fresnel = 0.09 + 0.91 * pow(1.0 - facing, 4.0);
          float gloss = 1.0 - smoothstep(0.15, 0.75, roughnessFactor);
          // Broad tonal drift hides the six metre texture repeat.
          outgoingLight *= 0.9 + 0.1 * sin(vFloor.x * 0.47 + 1.3) * sin(vFloor.y * 0.39);
          // Roll off the brightest reflections, and keep lamp and window glints from blowing out.
          mirror /= 1.0 + mirror * 0.55;
          outgoingLight -= reflectedLight.directSpecular * 0.82;
          outgoingLight += mirror * fresnel * (0.35 + 0.65 * gloss) * 1.15;
        }
        #include <opaque_fragment>`);
  };
  floor.material.needsUpdate = true;

  const mirrored = new THREE.PerspectiveCamera();
  const bias = new THREE.Matrix4().set(0.5, 0, 0, 0.5, 0, 0.5, 0, 0.5, 0, 0, 0.5, 0.5, 0, 0, 0, 1);
  const eye = new THREE.Vector3(), look = new THREE.Vector3(), up = new THREE.Vector3();
  const scale = quality === "high" ? 0.6 : 0.5;

  return {
    setSize(width, height) {
      target.setSize(Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale)));
    },
    render() {
      camera.updateMatrixWorld();
      eye.setFromMatrixPosition(camera.matrixWorld);
      look.set(0, 0, -1).transformDirection(camera.matrixWorld).add(eye);
      up.set(0, 1, 0).transformDirection(camera.matrixWorld);
      mirrored.position.set(eye.x, -eye.y, eye.z);
      mirrored.up.set(up.x, -up.y, up.z);
      mirrored.lookAt(look.x, -look.y, look.z);
      mirrored.updateMatrixWorld();
      mirrored.projectionMatrix.copy(camera.projectionMatrix);
      uniforms.reflectionMatrix.value.copy(bias)
        .multiply(mirrored.projectionMatrix).multiply(mirrored.matrixWorldInverse);
      floor.visible = false;
      const previous = renderer.getRenderTarget();
      renderer.setRenderTarget(target);
      renderer.render(scene, mirrored);
      renderer.setRenderTarget(previous);
      floor.visible = true;
    },
    dispose() {
      target.dispose();
    },
  };
}
