/**
 * Map & 3D views. The robot sends compact vector layers and per-block surface meshes
 * (services/sceneData.ts); the browser draws the 2D map (MapCanvas) and the 3D model (Scene3DView).
 */
import React, { Suspense, useEffect, useRef, useState } from 'react';
import { MapCanvas } from './MapCanvas';
import type { ColorMode, Scene3DViewProps } from './Scene3DView';

// three.js is loaded only when a 3D view is opened (keeps the drive screens light)
const LazyScene3D = React.lazy(() => import('./Scene3DView').then((m) => ({ default: m.Scene3DView })));
const Scene3DView: React.FC<Scene3DViewProps> = (props) => (
  <Suspense
    fallback={
      <div className="type-body" style={{ position: 'absolute', inset: 0, display: 'grid', placeItems: 'center', color: 'var(--sys-text-secondary)' }}>
        טוען מנוע תלת-ממד...
      </div>
    }
  >
    <LazyScene3D {...props} />
  </Suspense>
);

// ------------------------------------------------------------------------------------------------
// Polled image hook: sequential fetches (never overlapping), object-URL lifecycle, header access
// ------------------------------------------------------------------------------------------------
export function usePolledImage(url: string | null, intervalMs: number | null, nonce = 0) {
  const [src, setSrc] = useState<string | null>(null);
  const [meta, setMeta] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const lastUrl = useRef<string | null>(null);

  useEffect(() => {
    if (!url) return;
    let cancelled = false;
    let timer: number | undefined;

    const tick = async () => {
      if (cancelled) return;
      if (document.visibilityState === 'hidden') {
        timer = window.setTimeout(tick, 1000);
        return;
      }
      setLoading(true);
      try {
        const res = await fetch(url, { cache: 'no-store' });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body?.message || `HTTP ${res.status}`);
        }
        const blob = await res.blob();
        if (cancelled) return;
        const objUrl = URL.createObjectURL(blob);
        if (lastUrl.current) URL.revokeObjectURL(lastUrl.current);
        lastUrl.current = objUrl;
        setSrc(objUrl);
        setMeta(res.headers.get('X-Map-Meta'));
        setError(null);
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
      if (!cancelled && intervalMs) timer = window.setTimeout(tick, intervalMs);
    };
    tick();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [url, intervalMs, nonce]);

  useEffect(
    () => () => {
      if (lastUrl.current) URL.revokeObjectURL(lastUrl.current);
    },
    []
  );

  return { src, meta, error, loading };
}

// ------------------------------------------------------------------------------------------------
// 2D map (drawn in the browser from vector layers) with pan / zoom / follow and click-to-pick
// ------------------------------------------------------------------------------------------------
interface Map2DViewProps {
  enabled: boolean;
  zoom: number;
  panX: number;
  panY: number;
  follow: boolean;
  onPan: (x: number, y: number) => void;
  onZoom: (z: number) => void;
  onFollowChange: (f: boolean) => void;
  onPick: (p: { x: number; y: number }) => void;
  draftWaypoints: Array<{ x: number; y: number }>;
  previewGoal: { x: number; y: number } | null;
  pendingPose: { x: number; y: number } | null;
  showGrid?: boolean;
  showLidar?: boolean;
  showPath?: boolean;
}

export const Map2DView: React.FC<Map2DViewProps> = (props) => <MapCanvas {...props} mapId={null} />;

// ------------------------------------------------------------------------------------------------
// Live 3D: chase camera behind the robot (three.js in the browser)
// ------------------------------------------------------------------------------------------------
export const Live3DView: React.FC<{ enabled: boolean; colorMode?: ColorMode }> = ({ enabled, colorMode = 'rgb' }) => (
  <Scene3DView enabled={enabled} camera="chase" colorMode={colorMode} cut={null} />
);

// ------------------------------------------------------------------------------------------------
// Full 3D model: orbit / top camera, colour modes, height cut; live model or a saved map
// ------------------------------------------------------------------------------------------------
export const CUT_HEIGHT = 1.2;

export const Full3DView: React.FC<{
  enabled: boolean;
  view: 'iso' | 'top';
  az: number;
  removeCeiling: boolean;
  mapId: string | null;
  colorMode: ColorMode;
}> = ({ enabled, view, az, removeCeiling, mapId, colorMode }) => (
  <Scene3DView
    enabled={enabled}
    mapId={mapId}
    camera={view === 'top' ? 'top' : 'orbit'}
    colorMode={colorMode}
    cut={removeCeiling ? CUT_HEIGHT : null}
    az={az}
  />
);

// ------------------------------------------------------------------------------------------------
// Lidar radar (robot-centric, forward = up)
// ------------------------------------------------------------------------------------------------
export const LidarRadar: React.FC<{ points: Array<[number, number]>; rangeM?: number; compact?: boolean }> = ({
  points,
  rangeM = 4,
  compact = false,
}) => {
  const ref = useRef<HTMLCanvasElement | null>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const ctx = c.getContext('2d');
    if (!ctx) return;
    const dpr = window.devicePixelRatio || 1;
    const r = c.getBoundingClientRect();
    const w = Math.max(100, r.width);
    const h = Math.max(100, r.height);
    c.width = w * dpr;
    c.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = '#0B0F17';
    ctx.fillRect(0, 0, w, h);
    const cx = w / 2;
    const cy = h / 2;
    const px = (Math.min(w, h) / 2 - 10) / rangeM;

    ctx.strokeStyle = 'rgba(148,163,184,0.25)';
    ctx.fillStyle = 'rgba(148,163,184,0.7)';
    ctx.font = '11px sans-serif';
    for (let m = 1; m <= rangeM; m += rangeM > 6 ? 2 : 1) {
      ctx.beginPath();
      ctx.arc(cx, cy, m * px, 0, Math.PI * 2);
      ctx.stroke();
      if (!compact) ctx.fillText(`${m}m`, cx + 3, cy - m * px - 3);
    }
    ctx.beginPath();
    ctx.moveTo(cx, 0);
    ctx.lineTo(cx, h);
    ctx.moveTo(0, cy);
    ctx.lineTo(w, cy);
    ctx.stroke();

    // Points: x forward -> up, y left -> left
    for (const [x, y] of points) {
      const d = Math.hypot(x, y);
      if (d > rangeM) continue;
      const near = d < 0.5;
      ctx.fillStyle = near ? '#F87171' : d < 1.0 ? '#FBBF24' : '#22D3EE';
      ctx.fillRect(cx - y * px - 1.5, cy - x * px - 1.5, 3, 3);
    }
    // Robot (0.3 x 0.26 m)
    ctx.fillStyle = '#38BDF8';
    ctx.fillRect(cx - 0.13 * px, cy - 0.15 * px, 0.26 * px, 0.3 * px);
    ctx.beginPath();
    ctx.moveTo(cx, cy - 0.15 * px - 8);
    ctx.lineTo(cx - 6, cy - 0.15 * px);
    ctx.lineTo(cx + 6, cy - 0.15 * px);
    ctx.closePath();
    ctx.fill();
  }, [points, rangeM, compact]);

  return (
    <canvas
      ref={ref}
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}
      role="img"
      aria-label={`מכ"ם לידר: ${points.length} נקודות. קדימה למעלה.`}
    />
  );
};
