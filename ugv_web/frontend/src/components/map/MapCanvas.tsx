/**
 * 2D map drawn in the browser from the robot's vector layers (no server-side picture):
 *   cleaned occupancy raster (coloured with the theme tokens) -> furniture and wall polygons
 *   -> frontiers -> Nav2 plan -> waypoints / goal -> live lidar -> robot (smoothly interpolated).
 * World coordinates: x east (right), y north (up), regardless of the RTL page.
 *
 * The animation loop reads the store directly, so 4 Hz status updates never re-render React.
 */
import React, { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import { autonomyStore } from '../../stores/autonomyStore';
import { useUiStore } from '../../stores/uiStore';
import { sceneSource, type Polygon, type SceneSnapshot } from '../../services/sceneData';

export function useSceneSnapshot(mapId: string | null, enabled: boolean): SceneSnapshot {
  const src = sceneSource(mapId);
  const subscribe = useCallback((cb: () => void) => (enabled ? src.subscribe(cb) : () => undefined), [src, enabled]);
  return useSyncExternalStore(subscribe, () => src.snap);
}

interface Pose {
  x: number;
  y: number;
  yaw: number;
}

/** Exponential smoothing toward the latest status pose (status arrives at ~4 Hz). */
export function stepPose(cur: Pose | null, target: Pose, dt: number): Pose {
  if (!cur || Math.hypot(target.x - cur.x, target.y - cur.y) > 1.5) return { ...target };
  const k = Math.min(1, dt * 7);
  let dyaw = target.yaw - cur.yaw;
  dyaw = Math.atan2(Math.sin(dyaw), Math.cos(dyaw));
  return { x: cur.x + (target.x - cur.x) * k, y: cur.y + (target.y - cur.y) * k, yaw: cur.yaw + dyaw * k };
}

interface Colors {
  unknown: string;
  free: string;
  occupied: string;
  furniture: string;
  grid: string;
  lidar: string;
  action: string;
  warning: string;
}

function readColors(): Colors {
  const st = getComputedStyle(document.documentElement);
  const v = (n: string, d: string) => st.getPropertyValue(n).trim() || d;
  return {
    unknown: v('--map-unknown', '#161D2B'),
    free: v('--map-free', '#243046'),
    occupied: v('--map-occupied', '#E2E8F0'),
    furniture: v('--map-furniture', '#687892'),
    grid: v('--map-grid', 'rgba(148,163,184,0.12)'),
    lidar: v('--map-lidar', '#22D3EE'),
    action: v('--sys-action', '#38BDF8'),
    warning: v('--sys-warning', '#FBBF24'),
  };
}

function parseColor(c: string): [number, number, number, number] {
  const cv = document.createElement('canvas');
  cv.width = cv.height = 1;
  const x = cv.getContext('2d')!;
  x.fillStyle = c;
  x.fillRect(0, 0, 1, 1);
  const d = x.getImageData(0, 0, 1, 1).data;
  return [d[0], d[1], d[2], d[3]];
}

/** Raster classes -> theme colours (walls and furniture are drawn as vectors on top) */
function colorizeRaster(img: CanvasImageSource & { width: number; height: number }, col: Colors): HTMLCanvasElement {
  const cv = document.createElement('canvas');
  cv.width = img.width;
  cv.height = img.height;
  const x = cv.getContext('2d', { willReadFrequently: true })!;
  x.drawImage(img, 0, 0);
  const id = x.getImageData(0, 0, cv.width, cv.height);
  const d = id.data;
  const unk = parseColor(col.unknown);
  const free = parseColor(col.free);
  for (let i = 0; i < d.length; i += 4) {
    const c = d[i] < 64 ? unk : free;
    d[i] = c[0];
    d[i + 1] = c[1];
    d[i + 2] = c[2];
    d[i + 3] = 255;
  }
  x.putImageData(id, 0, 0);
  return cv;
}

function tracePolys(ctx: CanvasRenderingContext2D, polys: Polygon[]) {
  ctx.beginPath();
  for (const p of polys) {
    for (const ring of [p.outer, ...p.holes]) {
      if (ring.length < 3) continue;
      ctx.moveTo(ring[0][0], ring[0][1]);
      for (let i = 1; i < ring.length; i++) ctx.lineTo(ring[i][0], ring[i][1]);
      ctx.closePath();
    }
  }
}

export interface MapCanvasProps {
  enabled: boolean;
  mapId?: string | null;
  /** mini: follows the robot, heading up, no interaction */
  mini?: boolean;
  zoom?: number;
  panX?: number;
  panY?: number;
  follow?: boolean;
  onPan?: (x: number, y: number) => void;
  onZoom?: (z: number) => void;
  onFollowChange?: (f: boolean) => void;
  onPick?: (p: { x: number; y: number }) => void;
  draftWaypoints?: Array<{ x: number; y: number }>;
  previewGoal?: { x: number; y: number } | null;
  pendingPose?: { x: number; y: number } | null;
  showGrid?: boolean;
  showLidar?: boolean;
  showPath?: boolean;
}

export const MapCanvas: React.FC<MapCanvasProps> = (props) => {
  const { enabled, mapId = null, mini = false } = props;
  const snap = useSceneSnapshot(mapId, enabled);
  const { theme } = useUiStore();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const propsRef = useRef(props);
  propsRef.current = props;
  const snapRef = useRef(snap);
  snapRef.current = snap;
  const colorsRef = useRef<Colors | null>(null);
  const rasterRef = useRef<{ src: unknown; theme: string; canvas: HTMLCanvasElement } | null>(null);
  const viewRef = useRef<DOMMatrix | null>(null);
  const poseRef = useRef<Pose | null>(null);
  const drag = useRef<{ x: number; y: number; px: number; py: number; moved: boolean } | null>(null);

  useEffect(() => {
    // theme tokens are applied to <html> in the same tick as the store update
    const id = window.requestAnimationFrame(() => {
      colorsRef.current = readColors();
      rasterRef.current = null;
    });
    return () => window.cancelAnimationFrame(id);
  }, [theme]);

  useEffect(() => {
    let raf = 0;
    let last = performance.now();
    let lastDraw = 0;
    const frame = (now: number) => {
      raf = window.requestAnimationFrame(frame);
      const minGap = propsRef.current.mini ? 66 : 33; // 15 / 30 fps
      if (now - lastDraw < minGap) return;
      const dt = Math.min(0.2, (now - last) / 1000);
      last = now;
      lastDraw = now;
      draw(dt);
    };
    raf = window.requestAnimationFrame(frame);
    return () => window.cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const draw = (dt: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const p = propsRef.current;
    const sn = snapRef.current;
    const st = autonomyStore.getState().status;
    const col = (colorsRef.current ??= readColors());
    const dpr = window.devicePixelRatio || 1;
    const W = Math.max(60, canvas.clientWidth);
    const H = Math.max(60, canvas.clientHeight);
    if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) {
      canvas.width = Math.round(W * dpr);
      canvas.height = Math.round(H * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = col.unknown;
    ctx.fillRect(0, 0, W, H);

    const L = sn.layers;
    const live = !p.mapId;
    const poseValid = live && !!st.pose?.valid;
    if (poseValid) {
      poseRef.current = stepPose(poseRef.current, { x: st.pose.x, y: st.pose.y, yaw: (st.pose.yaw_deg * Math.PI) / 180 }, dt);
    }
    const pose = poseValid ? poseRef.current : null;

    // ---- view transform (meters -> CSS pixels)
    let cx = 0;
    let cy = 0;
    let s = 40;
    let rot = 0;
    const mapW = L ? L.width * L.resolution : 8;
    const mapH = L ? L.height * L.resolution : 8;
    const fit = Math.max(8, Math.min(W / Math.max(mapW, 2), H / Math.max(mapH, 2)) * 0.94);
    if (p.mini) {
      s = 34;
      if (pose) {
        cx = pose.x;
        cy = pose.y;
        rot = Math.PI / 2 - pose.yaw;
      }
    } else {
      s = fit * (p.zoom ?? 1);
      if (p.follow && pose) {
        cx = pose.x;
        cy = pose.y;
      } else if (L) {
        cx = L.origin_x + mapW / 2;
        cy = L.origin_y + mapH / 2;
      }
    }
    const offX = p.mini || p.follow ? 0 : p.panX ?? 0;
    const offY = p.mini || p.follow ? 0 : p.panY ?? 0;
    ctx.translate(W / 2 + offX, H / 2 + offY);
    ctx.scale(s, -s);
    ctx.rotate(rot);
    ctx.translate(-cx, -cy);
    // view matrix without the device pixel ratio (for picking and screen-space labels)
    const m = ctx.getTransform();
    viewRef.current = new DOMMatrix([m.a / dpr, m.b / dpr, m.c / dpr, m.d / dpr, m.e / dpr, m.f / dpr]);
    const px = 1 / s; // one CSS pixel in meters

    // ---- raster
    if (L && sn.raster) {
      const key = `${theme}`;
      if (!rasterRef.current || rasterRef.current.src !== sn.raster || rasterRef.current.theme !== key) {
        rasterRef.current = { src: sn.raster, theme: key, canvas: colorizeRaster(sn.raster, col) };
      }
      ctx.save();
      ctx.translate(L.origin_x, L.origin_y + L.height * L.resolution);
      ctx.scale(L.resolution, -L.resolution);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = 'high';
      ctx.drawImage(rasterRef.current.canvas, 0, 0);
      ctx.restore();
    }

    // ---- 1 m grid
    if (p.showGrid !== false) {
      const inv = viewRef.current.inverse();
      const corners = [inv.transformPoint({ x: 0, y: 0 }), inv.transformPoint({ x: W, y: 0 }), inv.transformPoint({ x: 0, y: H }), inv.transformPoint({ x: W, y: H })];
      const xs = corners.map((c) => c.x);
      const ys = corners.map((c) => c.y);
      const step = s < 14 ? 5 : 1;
      ctx.strokeStyle = col.grid;
      ctx.lineWidth = px;
      ctx.beginPath();
      for (let x = Math.floor(Math.min(...xs) / step) * step; x <= Math.max(...xs); x += step) {
        ctx.moveTo(x, Math.min(...ys));
        ctx.lineTo(x, Math.max(...ys));
      }
      for (let y = Math.floor(Math.min(...ys) / step) * step; y <= Math.max(...ys); y += step) {
        ctx.moveTo(Math.min(...xs), y);
        ctx.lineTo(Math.max(...xs), y);
      }
      ctx.stroke();
    }

    // ---- furniture + walls (vector, anti-aliased)
    if (L) {
      if (L.furniture.length) {
        tracePolys(ctx, L.furniture);
        ctx.fillStyle = col.furniture;
        ctx.fill('evenodd');
      }
      if (L.walls.length) {
        if (!p.mini) {
          // soft shadow gives the walls some depth
          ctx.save();
          ctx.translate(1.5 * px, -1.5 * px);
          tracePolys(ctx, L.walls);
          ctx.fillStyle = 'rgba(0,0,0,0.28)';
          ctx.fill('evenodd');
          ctx.restore();
        }
        tracePolys(ctx, L.walls);
        ctx.fillStyle = col.occupied;
        ctx.fill('evenodd');
      }
      // frontiers (only while mapping, where exploring can go next)
      if (!p.mini && L.frontiers.length && st.map_mode === 'mapping') {
        ctx.fillStyle = col.action;
        ctx.globalAlpha = 0.45;
        const r = Math.max(0.025, 1.6 * px);
        for (const [x, y] of L.frontiers) ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
        ctx.globalAlpha = 1;
      }
    }

    // ---- Nav2 plan
    const plan = live && p.showPath !== false ? st.plan_xy || [] : [];
    if (plan.length > 1) {
      ctx.strokeStyle = col.action;
      ctx.lineWidth = 2.5 * px;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.setLineDash([7 * px, 5 * px]);
      ctx.beginPath();
      ctx.moveTo(plan[0][0], plan[0][1]);
      for (let i = 1; i < plan.length; i++) ctx.lineTo(plan[i][0], plan[i][1]);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // ---- waypoints / goals (positions in meters, sizes in pixels)
    const wps = p.draftWaypoints || [];
    if (wps.length > 1) {
      ctx.strokeStyle = '#FACC15';
      ctx.lineWidth = 2 * px;
      ctx.setLineDash([6 * px, 4 * px]);
      ctx.beginPath();
      ctx.moveTo(wps[0].x, wps[0].y);
      for (const w of wps.slice(1)) ctx.lineTo(w.x, w.y);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    const ring = (x: number, y: number, r: number, stroke: string, fill: string | null, lw = 2.5) => {
      ctx.beginPath();
      ctx.arc(x, y, r * px, 0, Math.PI * 2);
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      ctx.strokeStyle = stroke;
      ctx.lineWidth = lw * px;
      ctx.stroke();
    };
    const goal = live && st.nav && (st.nav.state === 'starting' || st.nav.state === 'navigating') ? st.nav.goal : null;
    if (goal) {
      ring(goal[0], goal[1], 12, col.action, null, 3);
      ring(goal[0], goal[1], 4, col.action, col.action, 1);
    }
    if (p.previewGoal) {
      ring(p.previewGoal.x, p.previewGoal.y, 13, col.action, 'rgba(56,189,248,0.18)', 3);
      ring(p.previewGoal.x, p.previewGoal.y, 4, col.action, col.action, 1);
    }
    if (p.pendingPose) ring(p.pendingPose.x, p.pendingPose.y, 12, '#34D399', 'rgba(52,211,153,0.3)', 3);
    for (const w of wps) ring(w.x, w.y, 10, '#FACC15', '#3A3112', 2);

    // ---- lidar (robot frame -> map with the pose of the SAME status message, not the smoothed one:
    // the scan is already in the new heading while the smoothed pose still lags, so during a turn the
    // smoothed pose drew the scan rotated against the map although the estimate was right)
    if (pose && p.showLidar !== false && st.scan_xy?.length) {
      const sx = st.pose.x;
      const sy = st.pose.y;
      const syaw = (st.pose.yaw_deg * Math.PI) / 180;
      const c = Math.cos(syaw);
      const sn_ = Math.sin(syaw);
      const r = Math.max(0.012, 1.4 * px);
      for (const [bx, by] of st.scan_xy) {
        const near = Math.hypot(bx, by) < 0.45;
        ctx.fillStyle = near ? col.warning : col.lidar;
        ctx.fillRect(sx + c * bx - sn_ * by - r, sy + sn_ * bx + c * by - r, 2 * r, 2 * r);
      }
    }

    // ---- robot (true size 0.30 x 0.26 m, never smaller than ~14 px)
    if (pose) {
      const k = Math.max(1, (14 * px) / 0.3);
      ctx.save();
      ctx.translate(pose.x, pose.y);
      ctx.rotate(pose.yaw);
      ctx.scale(k, k);
      ctx.beginPath();
      ctx.arc(0, 0, 0.32, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(56,189,248,0.16)';
      ctx.fill();
      ctx.beginPath();
      ctx.moveTo(0.2, 0);
      ctx.lineTo(-0.15, 0.14);
      ctx.lineTo(-0.08, 0);
      ctx.lineTo(-0.15, -0.14);
      ctx.closePath();
      ctx.fillStyle = col.action;
      ctx.fill();
      ctx.lineWidth = 1.5 * px / k;
      ctx.strokeStyle = 'rgba(255,255,255,0.85)';
      ctx.stroke();
      ctx.restore();
    }

    // ---- screen-space overlays: waypoint numbers, scale bar
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const vm = viewRef.current;
    if (wps.length) {
      ctx.font = '700 12px Heebo, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = '#FACC15';
      wps.forEach((w, i) => {
        const q = vm.transformPoint({ x: w.x, y: w.y });
        ctx.fillText(String(i + 1), q.x, q.y + 0.5);
      });
    }
    if (!p.mini && L) {
      const meters = s > 60 ? 1 : s > 25 ? 2 : 5;
      const len = meters * s;
      const x0 = 14;
      const y0 = H - 16;
      ctx.strokeStyle = col.occupied;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(x0, y0 - 5);
      ctx.lineTo(x0, y0);
      ctx.lineTo(x0 + len, y0);
      ctx.lineTo(x0 + len, y0 - 5);
      ctx.stroke();
      ctx.font = '11px Heebo, sans-serif';
      ctx.fillStyle = col.occupied;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'bottom';
      ctx.fillText(`${meters} m`, x0 + len / 2, y0 - 3);
    }
    if (!L && !p.mini) {
      ctx.font = '14px Heebo, sans-serif';
      ctx.fillStyle = 'rgba(148,163,184,0.9)';
      ctx.textAlign = 'center';
      ctx.direction = 'rtl';
      ctx.fillText(
        !p.enabled ? 'מערכת ה-ROS לא פעילה' : sn.error ? 'המפה הדו-ממדית עדיין לא זמינה (SLAM מאתחל או שהרובוט עוד לא זז).' : 'טוען מפה...',
        W / 2,
        H / 2
      );
    }
  };

  // ---- interaction (full mode only)
  const toWorld = (u: number, v: number) => {
    const vm = viewRef.current;
    if (!vm) return null;
    const q = vm.inverse().transformPoint({ x: u, y: v });
    return { x: Number(q.x.toFixed(2)), y: Number(q.y.toFixed(2)) };
  };
  const onDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (mini) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, px: props.panX ?? 0, py: props.panY ?? 0, moved: false };
  };
  const onMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (Math.hypot(dx, dy) > 6) {
      if (!d.moved && props.follow) {
        // leaving follow mode: keep the current view where it is
        const vm = viewRef.current;
        const L = snapRef.current.layers;
        const c = canvasRef.current;
        if (vm && L && c) {
          const mapCx = L.origin_x + (L.width * L.resolution) / 2;
          const mapCy = L.origin_y + (L.height * L.resolution) / 2;
          const q = vm.transformPoint({ x: mapCx, y: mapCy });
          d.px = q.x - c.clientWidth / 2;
          d.py = q.y - c.clientHeight / 2;
        }
        props.onFollowChange?.(false);
      }
      d.moved = true;
      props.onPan?.(d.px + dx, d.py + dy);
    }
  };
  const onUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.moved || mini) return;
    const r = e.currentTarget.getBoundingClientRect();
    const p = toWorld(e.clientX - r.left, e.clientY - r.top);
    if (p) props.onPick?.(p);
  };
  useEffect(() => {
    // wheel zoom around the cursor (non-passive listener so the page does not scroll)
    const c = canvasRef.current;
    if (!c || mini) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const pr = propsRef.current;
      const z0 = pr.zoom ?? 1;
      const z1 = Math.max(0.5, Math.min(6, z0 * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
      if (z1 === z0) return;
      if (!pr.follow) {
        const r = c.getBoundingClientRect();
        const u = e.clientX - r.left - c.clientWidth / 2;
        const v = e.clientY - r.top - c.clientHeight / 2;
        const k = z1 / z0;
        const px0 = pr.panX ?? 0;
        const py0 = pr.panY ?? 0;
        pr.onPan?.(u - (u - px0) * k, v - (v - py0) * k);
      }
      pr.onZoom?.(z1);
    };
    c.addEventListener('wheel', onWheel, { passive: false });
    return () => c.removeEventListener('wheel', onWheel);
  }, [mini]);

  return (
    <canvas
      ref={canvasRef}
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', cursor: mini ? 'default' : 'crosshair', touchAction: 'none' }}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={() => (drag.current = null)}
      role={mini ? 'img' : 'application'}
      aria-label={mini ? 'מפה מוקטנת סביב הרובוט' : 'מפה דו-ממדית. גרירה להזזה, גלגלת לזום, לחיצה לבחירת נקודה.'}
    />
  );
};
