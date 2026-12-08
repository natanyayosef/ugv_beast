/**
 * 2D SLAM & LiDAR Canvas (UI §6.3):
 * Renders tactical grid, live robot orientation chevron (driven by real IMU Yaw!),
 * optional preview goal pin & dashed path, and clean future-standby autonomy notice.
 * Preserves real-world geometry (East = +X right, North = +Y up) regardless of RTL UI.
 */
import React, { useEffect, useRef } from 'react';
import { autonomyStore, useAutonomyStore } from '../../stores/autonomyStore';
import { useTelemetryStore } from '../../stores/telemetryStore';
import { useUiStore } from '../../stores/uiStore';

interface SlamMapCanvasProps {
  mini?: boolean;
  interactiveGoal?: boolean;
}

export const SlamMapCanvas: React.FC<SlamMapCanvasProps> = ({
  mini = false,
  interactiveGoal = false,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragStart = useRef<{ x: number; y: number; panX: number; panY: number; moved: boolean } | null>(
    null
  );

  const { telemetry } = useTelemetryStore();
  const { mapZoom, panX, panY, layers, previewGoal, status } = useAutonomyStore();
  const scanXy = status.scan_xy;
  const { theme } = useUiStore();

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(120, Math.floor(rect.width));
    const h = Math.max(90, Math.floor(rect.height));

    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const styles = getComputedStyle(document.documentElement);
    const colUnknown = styles.getPropertyValue('--map-unknown').trim() || '#161D2B';
    const colFree = styles.getPropertyValue('--map-free').trim() || '#243046';
    const colGrid = styles.getPropertyValue('--map-grid').trim() || 'rgba(148,163,184,0.14)';
    const colAction = styles.getPropertyValue('--sys-action').trim() || '#38BDF8';
    const colLidar = styles.getPropertyValue('--map-lidar').trim() || '#22D3EE';

    // Background (Unknown area)
    ctx.fillStyle = colUnknown;
    ctx.fillRect(0, 0, w, h);

    const zoom = mini ? 1 : mapZoom;
    const cx = w / 2 + (mini ? 0 : panX);
    const cy = h / 2 + (mini ? 0 : panY);
    const meterPx = (mini ? 28 : 48) * zoom;

    // Local reference arena around robot origin (0,0)
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, meterPx * 2.4, 0, Math.PI * 2);
    ctx.fillStyle = colFree;
    ctx.globalAlpha = 0.55;
    ctx.fill();
    ctx.restore();

    // Metric grid (1 meter cells)
    if (layers.grid || mini) {
      ctx.strokeStyle = colGrid;
      ctx.lineWidth = 1;
      const step = Math.max(16, meterPx);
      for (let x = cx % step; x < w; x += step) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, h);
        ctx.stroke();
      }
      for (let y = cy % step; y < h; y += step) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
      }

      // Origin axes
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.28)';
      ctx.beginPath();
      ctx.moveTo(cx - 18, cy);
      ctx.lineTo(cx + 18, cy);
      ctx.moveTo(cx, cy - 18);
      ctx.lineTo(cx, cy + 18);
      ctx.stroke();
    }

    // Standby LiDAR range rings (1m, 2m)
    if (layers.lidar || mini) {
      ctx.save();
      ctx.strokeStyle = colLidar;
      ctx.globalAlpha = 0.22;
      ctx.setLineDash([4, 4]);
      for (const rMeters of [1, 2]) {
        ctx.beginPath();
        ctx.arc(cx, cy, rMeters * meterPx, 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.restore();
    }

    // Optional preview Goal Pin & Planned Path (for future autonomy preview)
    if (!mini && layers.path && previewGoal) {
      const gx = cx + previewGoal.x * meterPx;
      const gy = cy - previewGoal.y * meterPx;

      ctx.save();
      ctx.strokeStyle = colAction;
      ctx.lineWidth = 2.5;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(gx, gy);
      ctx.stroke();
      ctx.setLineDash([]);

      // Target pin with inner cross
      ctx.fillStyle = colAction;
      ctx.beginPath();
      ctx.arc(gx, gy, 8, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = '#06131F';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(gx - 4, gy);
      ctx.lineTo(gx + 4, gy);
      ctx.moveTo(gx, gy - 4);
      ctx.lineTo(gx, gy + 4);
      ctx.stroke();
      ctx.restore();
    }

    // Robot Position & Live Heading Chevron (IMU Yaw)
    const yawRad = ((telemetry.imu.yaw || 0) * Math.PI) / 180;

    // Live lidar points (robot frame: x forward, y left), drawn around the robot with its heading
    if ((layers.lidar || mini) && scanXy && scanXy.length) {
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(yawRad);
      for (const [x, y] of scanXy) {
        const d = Math.hypot(x, y);
        ctx.fillStyle = d < 0.5 ? '#F87171' : colLidar;
        ctx.fillRect(-y * meterPx - 1.5, -x * meterPx - 1.5, 3, 3);
      }
      ctx.restore();
    }
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(yawRad);

    // Direction halo
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.arc(0, 0, mini ? 22 : 34, -Math.PI / 2 - 0.45, -Math.PI / 2 + 0.45);
    ctx.closePath();
    ctx.fillStyle = 'rgba(56, 189, 248, 0.18)';
    ctx.fill();

    // Chevron triangle pointing up (0 deg = forward)
    const sz = mini ? 10 : 14;
    ctx.beginPath();
    ctx.moveTo(0, -sz * 1.25);
    ctx.lineTo(sz * 0.9, sz);
    ctx.lineTo(0, sz * 0.55);
    ctx.lineTo(-sz * 0.9, sz);
    ctx.closePath();
    ctx.fillStyle = colAction;
    ctx.fill();
    ctx.lineWidth = 2;
    ctx.strokeStyle = '#06131F';
    ctx.stroke();
    ctx.restore();
  }, [telemetry.imu.yaw, mapZoom, panX, panY, layers, previewGoal, mini, theme, scanXy]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (mini) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStart.current = { x: e.clientX, y: e.clientY, panX, panY, moved: false };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (mini || !dragStart.current) return;
    const dx = e.clientX - dragStart.current.x;
    const dy = e.clientY - dragStart.current.y;
    if (Math.hypot(dx, dy) > 5) {
      dragStart.current.moved = true;
      autonomyStore.setPan(dragStart.current.panX + dx, dragStart.current.panY + dy);
    }
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (mini || !dragStart.current) return;
    const wasClick = !dragStart.current.moved;
    dragStart.current = null;
    if (wasClick && interactiveGoal && canvasRef.current) {
      const rect = canvasRef.current.getBoundingClientRect();
      const cx = rect.width / 2 + panX;
      const cy = rect.height / 2 + panY;
      const meterPx = 48 * mapZoom;
      const gx = Number(((e.clientX - rect.left - cx) / meterPx).toFixed(2));
      const gy = Number((-(e.clientY - rect.top - cy) / meterPx).toFixed(2));
      autonomyStore.setPreviewGoal({ x: gx, y: gy });
    }
  };

  return (
    <canvas
      ref={canvasRef}
      style={{ inlineSize: '100%', blockSize: '100%', display: 'block' }}
      role="img"
      aria-label={`מפת ניווט דו-ממדית. כיוון רובוט נוכחי ${Math.round(telemetry.imu.yaw)} מעלות. נקודות לידר מוצגות סביב הרובוט.`}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
    />
  );
};
