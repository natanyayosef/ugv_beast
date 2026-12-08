/**
 * Map & 3D views. Every picture here is rendered ON THE ROBOT (ugv_autonomy_node) and arrives as a
 * PNG/JPEG - no point clouds travel over Wi-Fi. Only the lidar radar draws ~360 small 2D points.
 */
import React, { useEffect, useRef, useState } from 'react';
import type { Map2dMeta } from '../../types/robot';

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

const Placeholder: React.FC<{ text: string }> = ({ text }) => (
  <div
    style={{
      position: 'absolute',
      inset: 0,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      padding: '24px',
      textAlign: 'center',
      color: 'var(--sys-text-secondary)',
    }}
  >
    <span className="type-body">{text}</span>
  </div>
);

// ------------------------------------------------------------------------------------------------
// 2D occupancy map with pan / zoom and click-to-pick (world coordinates)
// ------------------------------------------------------------------------------------------------
interface Map2DViewProps {
  enabled: boolean;
  zoom: number;
  panX: number;
  panY: number;
  onPan: (x: number, y: number) => void;
  onPick: (p: { x: number; y: number }) => void;
  draftWaypoints: Array<{ x: number; y: number }>;
  previewGoal: { x: number; y: number } | null;
  pendingPose: { x: number; y: number } | null;
}

export const Map2DView: React.FC<Map2DViewProps> = ({
  enabled,
  zoom,
  panX,
  panY,
  onPan,
  onPick,
  draftWaypoints,
  previewGoal,
  pendingPose,
}) => {
  const { src, meta, error } = usePolledImage(enabled ? '/api/autonomy/map2d.png?w=900' : null, 1000);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const drag = useRef<{ x: number; y: number; px: number; py: number; moved: boolean } | null>(null);
  const [box, setBox] = useState({ w: 600, h: 400 });

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  let m: Map2dMeta | null = null;
  try {
    m = meta ? (JSON.parse(meta) as Map2dMeta) : null;
  } catch {
    m = null;
  }

  // Fit the image into the stage, then apply user zoom / pan
  const fit = m ? Math.min(box.w / m.img_w, box.h / m.img_h) : 1;
  const s = fit * zoom;
  const offX = m ? (box.w - m.img_w * s) / 2 + panX : 0;
  const offY = m ? (box.h - m.img_h * s) / 2 + panY : 0;

  const worldToScreen = (x: number, y: number) => {
    if (!m) return { u: 0, v: 0 };
    const iu = ((x - m.origin_x) / m.resolution) * m.scale;
    const iv = (m.height - (y - m.origin_y) / m.resolution) * m.scale;
    return { u: offX + iu * s, v: offY + iv * s };
  };

  const screenToWorld = (u: number, v: number) => {
    if (!m) return null;
    const iu = (u - offX) / s;
    const iv = (v - offY) / s;
    return {
      x: Number((m.origin_x + (iu / m.scale) * m.resolution).toFixed(2)),
      y: Number((m.origin_y + (m.height - iv / m.scale) * m.resolution).toFixed(2)),
    };
  };

  const onDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { x: e.clientX, y: e.clientY, px: panX, py: panY, moved: false };
  };
  const onMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (Math.hypot(dx, dy) > 6) {
      d.moved = true;
      onPan(d.px + dx, d.py + dy);
    }
  };
  const onUp = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    drag.current = null;
    if (!d || d.moved || !boxRef.current) return;
    const r = boxRef.current.getBoundingClientRect();
    const p = screenToWorld(e.clientX - r.left, e.clientY - r.top);
    if (p) onPick(p);
  };

  return (
    <div
      ref={boxRef}
      style={{ position: 'absolute', inset: 0, overflow: 'hidden', cursor: 'crosshair', touchAction: 'none' }}
      onPointerDown={onDown}
      onPointerMove={onMove}
      onPointerUp={onUp}
      onPointerCancel={() => (drag.current = null)}
      role="application"
      aria-label="מפה דו-ממדית. גרירה להזזה, לחיצה לבחירת נקודה."
    >
      {src && m ? (
        <>
          <img
            src={src}
            alt="מפת תפוסה דו-ממדית"
            draggable={false}
            style={{
              position: 'absolute',
              left: offX,
              top: offY,
              width: m.img_w * s,
              height: m.img_h * s,
              imageRendering: 'pixelated',
              userSelect: 'none',
              pointerEvents: 'none',
            }}
          />
          <svg style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none' }}>
            {draftWaypoints.length > 1 && (
              <polyline
                points={draftWaypoints
                  .map((p) => worldToScreen(p.x, p.y))
                  .map((q) => `${q.u},${q.v}`)
                  .join(' ')}
                fill="none"
                stroke="#FACC15"
                strokeWidth={2}
                strokeDasharray="6 4"
              />
            )}
            {draftWaypoints.map((p, i) => {
              const q = worldToScreen(p.x, p.y);
              return (
                <g key={i}>
                  <circle cx={q.u} cy={q.v} r={11} fill="rgba(250,204,21,0.25)" stroke="#FACC15" strokeWidth={2} />
                  <text x={q.u} y={q.v + 4} textAnchor="middle" fontSize={12} fontWeight={700} fill="#FACC15">
                    {i + 1}
                  </text>
                </g>
              );
            })}
            {previewGoal &&
              (() => {
                const q = worldToScreen(previewGoal.x, previewGoal.y);
                return (
                  <g>
                    <circle cx={q.u} cy={q.v} r={13} fill="none" stroke="#38BDF8" strokeWidth={3} />
                    <circle cx={q.u} cy={q.v} r={4} fill="#38BDF8" />
                  </g>
                );
              })()}
            {pendingPose &&
              (() => {
                const q = worldToScreen(pendingPose.x, pendingPose.y);
                return <circle cx={q.u} cy={q.v} r={12} fill="rgba(52,211,153,0.3)" stroke="#34D399" strokeWidth={3} />;
              })()}
          </svg>
        </>
      ) : (
        <Placeholder
          text={
            enabled
              ? error
                ? 'המפה הדו-ממדית עדיין לא זמינה (SLAM מאתחל או שהרובוט עוד לא זז).'
                : 'טוען מפה...'
              : 'מערכת ה-ROS לא פעילה'
          }
        />
      )}
    </div>
  );
};

// ------------------------------------------------------------------------------------------------
// Live 3D chase view (robot + model around it), refreshed ~1/s
// ------------------------------------------------------------------------------------------------
export const Live3DView: React.FC<{ enabled: boolean }> = ({ enabled }) => {
  const { src, error } = usePolledImage(
    enabled ? '/api/autonomy/view3d.jpg?view=chase&w=800&h=450&zmax=2.2' : null,
    900
  );
  return src ? (
    <img
      src={src}
      alt="מבט תלת-ממדי חי מאחורי הרובוט"
      style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }}
    />
  ) : (
    <Placeholder text={enabled ? (error ? `תצוגה לא זמינה: ${error}` : 'מרנדר...') : 'מערכת ה-ROS לא פעילה'} />
  );
};

// ------------------------------------------------------------------------------------------------
// Full 3D model, rendered on request (view / rotation / ceiling removal)
// ------------------------------------------------------------------------------------------------
export const Full3DView: React.FC<{
  enabled: boolean;
  view: 'iso' | 'top';
  az: number;
  removeCeiling: boolean;
  mapId: string | null;
  nonce: number;
}> = ({ enabled, view, az, removeCeiling, mapId, nonce }) => {
  const params = new URLSearchParams({ view, az: String(az), w: '1280', h: '720' });
  if (removeCeiling) params.set('zmax', '1.6');
  if (mapId) params.set('map', mapId);
  const { src, error, loading } = usePolledImage(enabled ? `/api/autonomy/view3d.jpg?${params}` : null, null, nonce);
  return (
    <>
      {src ? (
        <img
          src={src}
          alt="מודל תלת-ממדי מלא של המפה"
          style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }}
        />
      ) : (
        <Placeholder text={enabled ? (error ? `תצוגה לא זמינה: ${error}` : 'מרנדר את המודל...') : 'מערכת ה-ROS לא פעילה'} />
      )}
      {loading && src && (
        <span className="badge badge--neutral" style={{ position: 'absolute', insetBlockEnd: 12, insetInlineEnd: 12 }}>
          מרנדר...
        </span>
      )}
    </>
  );
};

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
