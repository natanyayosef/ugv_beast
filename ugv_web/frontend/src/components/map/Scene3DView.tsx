/**
 * 3D model rendered in the browser (three.js, z up, meters, map frame).
 *
 * Layered like the robot builds it:
 *   walls     - extruded from the 2D map's vector polygons (always straight, agree with the lidar)
 *   floor     - plane with the cleaned map + the floor colours seen by the depth camera
 *   furniture - footprints of low lidar obstacles
 *   objects   - surface meshes from the TSDF, streamed per voxel block (only changed blocks travel)
 *   live      - robot, lidar scan, Nav2 plan and goal (live source only)
 */
import React, { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { autonomyStore } from '../../stores/autonomyStore';
import { useUiStore } from '../../stores/uiStore';
import { sceneSource, type BlockUpdate, type MeshBlock, type Polygon, type SceneLayers } from '../../services/sceneData';
import { stepPose, useSceneSnapshot } from './MapCanvas';

export type CameraMode = 'chase' | 'orbit' | 'top';
export type ColorMode = 'rgb' | 'height' | 'clay';

export interface Scene3DViewProps {
  enabled: boolean;
  mapId?: string | null;
  camera: CameraMode;
  colorMode: ColorMode;
  /** Cut everything above this height (m) - a dollhouse view into the rooms */
  cut: number | null;
  /** Orbit azimuth in degrees: changing it turns the camera around the model */
  az?: number;
}

const SRGB_TO_LINEAR = (() => {
  const t = new Float32Array(256);
  for (let i = 0; i < 256; i++) {
    const c = i / 255;
    t[i] = c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  }
  return t;
})();

function heightColors(pos: Float32Array): Float32Array {
  // blue (floor) -> teal -> yellow -> red (1.8 m+)
  const stops: Array<[number, number, number]> = [
    [0.12, 0.35, 0.85],
    [0.1, 0.75, 0.7],
    [0.95, 0.85, 0.2],
    [0.9, 0.25, 0.2],
  ];
  const out = new Float32Array(pos.length);
  for (let i = 0; i < pos.length; i += 3) {
    const t = Math.max(0, Math.min(0.999, pos[i + 2] / 1.8)) * (stops.length - 1);
    const k = Math.floor(t);
    const f = t - k;
    for (let j = 0; j < 3; j++) {
      const c = stops[k][j] * (1 - f) + stops[k + 1][j] * f;
      out[i + j] = c * c; // to linear (approx.)
    }
  }
  return out;
}

function cssColor(name: string, fallback: string): THREE.Color {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  try {
    return new THREE.Color(v);
  } catch {
    return new THREE.Color(fallback);
  }
}

function toShape(p: Polygon): THREE.Shape | null {
  if (p.outer.length < 3) return null;
  const s = new THREE.Shape(p.outer.map(([x, y]) => new THREE.Vector2(x, y)));
  for (const h of p.holes) if (h.length >= 3) s.holes.push(new THREE.Path(h.map(([x, y]) => new THREE.Vector2(x, y))));
  return s;
}

function imageToCanvas(img: CanvasImageSource & { width: number; height: number }): HTMLCanvasElement {
  const c = document.createElement('canvas');
  c.width = img.width;
  c.height = img.height;
  c.getContext('2d')!.drawImage(img, 0, 0);
  return c;
}

function rasterTexture(img: CanvasImageSource & { width: number; height: number }, unknown: THREE.Color, free: THREE.Color) {
  const c = imageToCanvas(img);
  const x = c.getContext('2d', { willReadFrequently: true })!;
  const id = x.getImageData(0, 0, c.width, c.height);
  const d = id.data;
  const u = [unknown.r, unknown.g, unknown.b].map((v) => Math.round(v * 255));
  const f = [free.r, free.g, free.b].map((v) => Math.round(v * 255));
  for (let i = 0; i < d.length; i += 4) {
    const unk = d[i] < 64; // unknown cells stay transparent (the scene background shows through)
    const col = unk ? u : f;
    d[i] = col[0];
    d[i + 1] = col[1];
    d[i + 2] = col[2];
    d[i + 3] = unk ? 0 : 255;
  }
  x.putImageData(id, 0, 0);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}

function disposeGroup(g: THREE.Object3D) {
  g.traverse((o) => {
    const m = o as THREE.Mesh;
    if (m.geometry) m.geometry.dispose();
    const mat = m.material as THREE.Material | THREE.Material[] | undefined;
    if (mat) {
      for (const x of Array.isArray(mat) ? mat : [mat]) {
        const tex = (x as THREE.MeshLambertMaterial).map;
        if (tex) tex.dispose();
        x.dispose();
      }
    }
  });
  g.clear();
}

interface Ctx {
  renderer: THREE.WebGLRenderer;
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  walls: THREE.Group;
  floor: THREE.Group;
  blocks: THREE.Group;
  meshes: Map<string, THREE.Mesh>;
  mats: Record<ColorMode, THREE.MeshLambertMaterial>;
  clip: THREE.Plane;
  robot: THREE.Group;
  scan: THREE.Points;
  plan: THREE.Line;
  goal: THREE.Mesh;
  wallHeight: number;
  fitted: boolean;
}

export const Scene3DView: React.FC<Scene3DViewProps> = ({ enabled, mapId = null, camera, colorMode, cut, az = 0 }) => {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const ctxRef = useRef<Ctx | null>(null);
  const snap = useSceneSnapshot(mapId, enabled);
  const { theme } = useUiStore();
  const [webglError, setWebglError] = useState<string | null>(null);
  const [triangles, setTriangles] = useState(0);
  const propsRef = useRef({ camera, colorMode, cut, mapId });
  propsRef.current = { camera, colorMode, cut, mapId };

  // ---------------------------------------------------------------- setup / teardown
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    } catch (e) {
      setWebglError(e instanceof Error ? e.message : String(e));
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.localClippingEnabled = true;
    renderer.domElement.style.display = 'block';
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    box.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    const cam = new THREE.PerspectiveCamera(50, 1, 0.05, 200);
    cam.up.set(0, 0, 1);
    cam.position.set(-4, -6, 6);
    const controls = new OrbitControls(cam, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.12;
    controls.maxPolarAngle = Math.PI * 0.47;
    controls.minDistance = 0.6;
    controls.maxDistance = 60;
    controls.screenSpacePanning = true;

    scene.add(new THREE.HemisphereLight(0xe8eef8, 0x3a4250, 2.2));
    const sun = new THREE.DirectionalLight(0xffffff, 1.7);
    sun.position.set(3, -4, 8);
    scene.add(sun);

    const walls = new THREE.Group();
    const floor = new THREE.Group();
    const blocks = new THREE.Group();
    scene.add(floor, walls, blocks);

    const clip = new THREE.Plane(new THREE.Vector3(0, 0, -1), 100);
    const mats: Record<ColorMode, THREE.MeshLambertMaterial> = {
      rgb: new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, clippingPlanes: [clip] }),
      height: new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, clippingPlanes: [clip] }),
      clay: new THREE.MeshLambertMaterial({ color: 0xd9dee7, side: THREE.DoubleSide, clippingPlanes: [clip] }),
    };

    // live overlays
    const robot = new THREE.Group();
    const body = new THREE.Mesh(new THREE.BoxGeometry(0.3, 0.26, 0.12), new THREE.MeshLambertMaterial({ color: 0x38bdf8 }));
    body.position.z = 0.1;
    const nose = new THREE.Mesh(new THREE.ConeGeometry(0.07, 0.16, 16), new THREE.MeshLambertMaterial({ color: 0xffffff }));
    nose.rotation.z = -Math.PI / 2;
    nose.position.set(0.22, 0, 0.1);
    const halo = new THREE.Mesh(
      new THREE.CircleGeometry(0.34, 40),
      new THREE.MeshBasicMaterial({ color: 0x38bdf8, transparent: true, opacity: 0.18, depthWrite: false })
    );
    halo.position.z = 0.006;
    robot.add(body, nose, halo);
    robot.visible = false;
    const scan = new THREE.Points(
      new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(new Float32Array(720 * 3), 3)),
      new THREE.PointsMaterial({ color: 0x22d3ee, size: 3, sizeAttenuation: false })
    );
    scan.frustumCulled = false;
    const plan = new THREE.Line(
      new THREE.BufferGeometry().setAttribute('position', new THREE.BufferAttribute(new Float32Array(300 * 3), 3)),
      new THREE.LineDashedMaterial({ color: 0x38bdf8, dashSize: 0.12, gapSize: 0.08 })
    );
    plan.frustumCulled = false;
    const goal = new THREE.Mesh(
      new THREE.RingGeometry(0.14, 0.2, 40),
      new THREE.MeshBasicMaterial({ color: 0x38bdf8, side: THREE.DoubleSide })
    );
    goal.position.z = 0.01;
    goal.visible = false;
    scene.add(robot, scan, plan, goal);

    const ctx: Ctx = {
      renderer, scene, camera: cam, controls, walls, floor, blocks, meshes: new Map(), mats, clip, robot, scan, plan, goal,
      wallHeight: 2.4, fitted: false,
    };
    ctxRef.current = ctx;

    const resize = () => {
      const w = Math.max(50, box.clientWidth);
      const h = Math.max(50, box.clientHeight);
      renderer.setSize(w, h, false);
      cam.aspect = w / h;
      cam.updateProjectionMatrix();
    };
    const ro = new ResizeObserver(resize);
    ro.observe(box);
    resize();

    // ---- frame loop
    let raf = 0;
    let last = performance.now();
    let pose: { x: number; y: number; yaw: number } | null = null;
    let planKey = '';
    const chasePos = new THREE.Vector3();
    const chaseTgt = new THREE.Vector3();
    let chaseInit = false;
    const loop = (now: number) => {
      raf = requestAnimationFrame(loop);
      const dt = Math.min(0.2, (now - last) / 1000);
      last = now;
      const { camera: mode, mapId: mid } = propsRef.current;
      const st = autonomyStore.getState().status;
      const live = !mid;
      if (live && st.pose?.valid) {
        pose = stepPose(pose, { x: st.pose.x, y: st.pose.y, yaw: (st.pose.yaw_deg * Math.PI) / 180 }, dt);
      } else pose = null;

      robot.visible = !!pose;
      if (pose) {
        robot.position.set(pose.x, pose.y, 0);
        robot.rotation.z = pose.yaw;
      }
      // lidar in the map frame (robot frame -> smoothed pose)
      const sp = scan.geometry.getAttribute('position') as THREE.BufferAttribute;
      const pts = pose ? st.scan_xy || [] : [];
      const n = Math.min(pts.length, 720);
      if (pose) {
        const c = Math.cos(pose.yaw);
        const s = Math.sin(pose.yaw);
        for (let i = 0; i < n; i++) {
          const [bx, by] = pts[i];
          sp.setXYZ(i, pose.x + c * bx - s * by, pose.y + s * bx + c * by, 0.18);
        }
      }
      sp.needsUpdate = true;
      scan.geometry.setDrawRange(0, n);
      // plan
      const pl = live ? st.plan_xy || [] : [];
      const key = pl.length ? `${pl.length}:${pl[0]}:${pl[pl.length - 1]}` : '';
      if (key !== planKey) {
        planKey = key;
        const pp = plan.geometry.getAttribute('position') as THREE.BufferAttribute;
        const m = Math.min(pl.length, 300);
        for (let i = 0; i < m; i++) pp.setXYZ(i, pl[i][0], pl[i][1], 0.03);
        pp.needsUpdate = true;
        plan.geometry.setDrawRange(0, m);
        plan.computeLineDistances();
      }
      const g = live && st.nav && (st.nav.state === 'starting' || st.nav.state === 'navigating') ? st.nav.goal : null;
      goal.visible = !!g;
      if (g) goal.position.set(g[0], g[1], 0.01);

      // camera
      if (mode === 'chase' && pose) {
        controls.enabled = false;
        const fx = Math.cos(pose.yaw);
        const fy = Math.sin(pose.yaw);
        const wantPos = new THREE.Vector3(pose.x - 1.7 * fx, pose.y - 1.7 * fy, 1.25);
        const wantTgt = new THREE.Vector3(pose.x + 1.1 * fx, pose.y + 1.1 * fy, 0.25);
        if (!chaseInit) {
          chasePos.copy(wantPos);
          chaseTgt.copy(wantTgt);
          chaseInit = true;
        }
        const k = Math.min(1, dt * 5);
        chasePos.lerp(wantPos, k);
        chaseTgt.lerp(wantTgt, k);
        cam.position.copy(chasePos);
        cam.lookAt(chaseTgt);
      } else {
        if (!controls.enabled && chaseInit) {
          // leaving the chase camera: orbit around what it was looking at
          controls.target.copy(chaseTgt);
        }
        chaseInit = false;
        controls.enabled = true;
        controls.update();
      }
      renderer.render(scene, cam);
    };
    raf = requestAnimationFrame(loop);

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      disposeGroup(scene);
      Object.values(mats).forEach((m) => m.dispose());
      renderer.dispose();
      renderer.domElement.remove();
      ctxRef.current = null;
    };
  }, []);

  // ---------------------------------------------------------------- camera mode
  useEffect(() => {
    const c = ctxRef.current;
    if (!c) return;
    const { controls, camera: cam } = c;
    if (camera === 'top') {
      const t = controls.target;
      const d = Math.max(4, cam.position.distanceTo(t));
      cam.position.set(t.x, t.y - 0.001, t.z + d);
      controls.minPolarAngle = 0;
      controls.maxPolarAngle = 0;
    } else {
      controls.minPolarAngle = 0;
      controls.maxPolarAngle = Math.PI * 0.47;
      if (camera === 'orbit') {
        const t = controls.target;
        const off = cam.position.clone().sub(t);
        if (off.z / Math.max(off.length(), 1e-6) > 0.98) {
          // coming from the top view: tilt back to an oblique angle
          const d = off.length();
          cam.position.set(t.x - d * 0.45, t.y - d * 0.6, t.z + d * 0.65);
        }
      }
    }
  }, [camera]);

  // rotate buttons: turn the orbit camera by the azimuth change
  const lastAz = useRef(az);
  useEffect(() => {
    const c = ctxRef.current;
    const delta = ((az - lastAz.current) * Math.PI) / 180;
    lastAz.current = az;
    if (!c || !delta) return;
    const t = c.controls.target;
    const off = c.camera.position.clone().sub(t);
    off.applyAxisAngle(new THREE.Vector3(0, 0, 1), delta);
    c.camera.position.copy(t).add(off);
  }, [az]);

  // ---------------------------------------------------------------- theme + cut
  useEffect(() => {
    const c = ctxRef.current;
    if (!c) return;
    const id = requestAnimationFrame(() => {
      c.scene.background = cssColor('--sys-surface-base', '#0B0F17');
    });
    return () => cancelAnimationFrame(id);
  }, [theme]);

  useEffect(() => {
    const c = ctxRef.current;
    if (!c) return;
    c.clip.constant = cut ?? 100;
    const h = c.wallHeight;
    c.walls.scale.z = cut ? Math.min(h, cut) / h : 1;
  }, [cut, snap.layers]);

  // ---------------------------------------------------------------- walls + floor from the layers
  useEffect(() => {
    const c = ctxRef.current;
    if (!c) return;
    disposeGroup(c.walls);
    disposeGroup(c.floor);
    const L: SceneLayers | null = snap.layers;
    if (!L) return;
    const h = L.wall_height || 2.4;
    c.wallHeight = h;
    const wallShapes = L.walls.map(toShape).filter((s): s is THREE.Shape => !!s);
    if (wallShapes.length) {
      const geo = new THREE.ExtrudeGeometry(wallShapes, { depth: h, bevelEnabled: false, curveSegments: 1 });
      const cap = new THREE.MeshLambertMaterial({ color: cssColor('--map-occupied', '#E2E8F0') });
      const side = new THREE.MeshLambertMaterial({ color: 0xc3cbd8 });
      c.walls.add(new THREE.Mesh(geo, [cap, side]));
    }
    c.walls.scale.z = cut ? Math.min(h, cut) / h : 1;

    const furn = L.furniture.map(toShape).filter((s): s is THREE.Shape => !!s);
    if (furn.length) {
      const m = new THREE.Mesh(
        new THREE.ShapeGeometry(furn),
        new THREE.MeshBasicMaterial({ color: cssColor('--map-furniture', '#687892'), transparent: true, opacity: 0.55, depthWrite: false })
      );
      m.position.z = 0.004;
      c.floor.add(m);
    }
    const mapW = L.width * L.resolution;
    const mapH = L.height * L.resolution;
    if (snap.raster) {
      // the 2D "free" token is dark in the dark theme; a lit 3D floor needs a lighter tone
      const freeCol = cssColor('--map-free', '#243046').lerp(new THREE.Color(0xc8d0dc), 0.55);
      const tex = rasterTexture(snap.raster, cssColor('--map-unknown', '#161D2B'), freeCol);
      const plane = new THREE.Mesh(
        new THREE.PlaneGeometry(mapW, mapH),
        new THREE.MeshLambertMaterial({ map: tex, transparent: true })
      );
      plane.position.set(L.origin_x + mapW / 2, L.origin_y + mapH / 2, 0);
      c.floor.add(plane);
    }
    if (snap.floor && snap.floorMeta) {
      const fm = snap.floorMeta;
      const tex = new THREE.CanvasTexture(imageToCanvas(snap.floor));
      tex.colorSpace = THREE.SRGBColorSpace;
      const w = fm.width * fm.cell;
      const hh = fm.height * fm.cell;
      const plane = new THREE.Mesh(
        new THREE.PlaneGeometry(w, hh),
        new THREE.MeshLambertMaterial({ map: tex, transparent: true, depthWrite: false })
      );
      plane.position.set(fm.origin_x + w / 2, fm.origin_y + hh / 2, 0.002);
      c.floor.add(plane);
    }
    if (!c.fitted) {
      // frame the whole map once
      c.fitted = true;
      const cx = L.origin_x + mapW / 2;
      const cy = L.origin_y + mapH / 2;
      const span = Math.max(mapW, mapH, 3);
      c.controls.target.set(cx, cy, 0);
      const d = span * 1.35;
      if (propsRef.current.camera === 'top') c.camera.position.set(cx, cy - 0.001, d * 1.1);
      else c.camera.position.set(cx - d * 0.4, cy - d * 0.65, d * 0.7);
    }
    // theme is a dependency so the colours follow it
  }, [snap.layers, snap.raster, snap.floor, snap.floorMeta, theme, mapId]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------------------------------------------------------------- mesh blocks
  useEffect(() => {
    const c = ctxRef.current;
    if (!c || !enabled) return;
    c.fitted = false;
    const clear = () => {
      c.meshes.forEach((m) => {
        m.geometry.dispose();
        c.blocks.remove(m);
      });
      c.meshes.clear();
    };
    clear();
    const add = (b: MeshBlock) => {
      const old = c.meshes.get(b.key);
      if (old) {
        old.geometry.dispose();
        c.blocks.remove(old);
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(b.positions, 3));
      g.setAttribute('normal', new THREE.BufferAttribute(b.normals, 3, true));
      const lin = new Float32Array(b.colors.length);
      for (let i = 0; i < lin.length; i++) lin[i] = SRGB_TO_LINEAR[b.colors[i]];
      g.userData.rgb = lin;
      const mode = propsRef.current.colorMode;
      g.setAttribute('color', new THREE.BufferAttribute(mode === 'height' ? heightColors(b.positions) : lin, 3));
      g.userData.mode = mode;
      g.setIndex(new THREE.BufferAttribute(b.indices, 1));
      const m = new THREE.Mesh(g, c.mats[mode]);
      c.blocks.add(m);
      c.meshes.set(b.key, m);
    };
    const onUpdate = (u: BlockUpdate) => {
      if (u.reset) clear();
      for (const k of u.removed) {
        const m = c.meshes.get(k);
        if (m) {
          m.geometry.dispose();
          c.blocks.remove(m);
          c.meshes.delete(k);
        }
      }
      u.changed.forEach(add);
      let t = 0;
      c.meshes.forEach((m) => (t += (m.geometry.index?.count ?? 0) / 3));
      setTriangles(t);
    };
    const unsub = sceneSource(mapId).subscribeBlocks(onUpdate);
    return () => {
      unsub();
      clear();
    };
  }, [mapId, enabled]);

  // colour mode switch
  useEffect(() => {
    const c = ctxRef.current;
    if (!c) return;
    c.meshes.forEach((m) => {
      const g = m.geometry;
      if (g.userData.mode !== colorMode && colorMode !== 'clay') {
        const pos = (g.getAttribute('position') as THREE.BufferAttribute).array as Float32Array;
        g.setAttribute('color', new THREE.BufferAttribute(colorMode === 'height' ? heightColors(pos) : (g.userData.rgb as Float32Array), 3));
        g.userData.mode = colorMode;
      }
      m.material = c.mats[colorMode];
    });
  }, [colorMode]);

  const empty = enabled && !snap.layers && triangles === 0;
  return (
    <div ref={boxRef} style={{ position: 'absolute', inset: 0, overflow: 'hidden', touchAction: 'none' }}>
      {(webglError || !enabled || empty) && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 24,
            textAlign: 'center',
            color: 'var(--sys-text-secondary)',
            pointerEvents: 'none',
          }}
        >
          <span className="type-body">
            {webglError
              ? `הדפדפן לא תומך ב-WebGL: ${webglError}`
              : !enabled
                ? 'מערכת ה-ROS לא פעילה'
                : snap.error
                  ? 'המודל עדיין לא זמין - הפעילו מיפוי וסעו מעט עם המצלמה פועלת.'
                  : 'טוען מודל...'}
          </span>
        </div>
      )}
      {enabled && triangles > 0 && (
        <span
          className="badge badge--neutral"
          style={{ position: 'absolute', insetBlockEnd: 12, insetInlineStart: '50%', transform: 'translateX(50%)', pointerEvents: 'none' }}
        >
          <bdi>{triangles.toLocaleString()}</bdi> משולשים{snap.refined ? ' • מחודד' : ''}
        </span>
      )}
    </div>
  );
};
