import React, { useEffect, useRef, useState } from 'react';
import { useCameraStore } from '../../stores/cameraStore';
import type { CameraId } from '../../types/robot';

interface AiDetectionOverlayProps {
  cameraId: CameraId;
  compact?: boolean;
}

const STALE_TIMEOUT_MS = 2200;

interface DrawItem {
  bbox: [number, number, number, number];
  label: string;
  stroke: string;
  fill: string;
  dashed?: boolean;
}

function getClassPalette(cls: string, source: string): { stroke: string; fill: string; dashed: boolean } {
  if (cls === 'fire') {
    return { stroke: '#F87171', fill: 'rgba(248, 113, 113, 0.16)', dashed: false };
  }
  if (cls === 'hotspot' || source === 'thermal_only') {
    return { stroke: '#FCA50A', fill: 'rgba(252, 165, 10, 0.14)', dashed: true };
  }
  if (cls === 'cat' || cls === 'dog') {
    return { stroke: '#34D399', fill: 'rgba(52, 211, 153, 0.12)', dashed: false };
  }
  // person (default)
  return { stroke: '#38BDF8', fill: 'rgba(56, 189, 248, 0.12)', dashed: false };
}

export const AiDetectionOverlay: React.FC<AiDetectionOverlayProps> = ({
  cameraId,
  compact = false,
}) => {
  const { aiStatus, aiDetections, aiDetectionsReceivedAt } = useCameraStore();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [sizeTick, setSizeTick] = useState(0);
  const [expireTick, setExpireTick] = useState(0);

  // Re-measure whenever the camera viewport resizes (desktop <-> mobile / HUD fullscreen)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setSizeTick((t) => t + 1));
    ro.observe(canvas);
    return () => ro.disconnect();
  }, []);

  // Auto-clear stale overlay if no new packet arrives within STALE_TIMEOUT_MS
  useEffect(() => {
    if (!aiDetections || !aiDetectionsReceivedAt) return;
    const timer = window.setTimeout(() => {
      setExpireTick((t) => t + 1);
    }, STALE_TIMEOUT_MS + 60);
    return () => window.clearTimeout(timer);
  }, [aiDetections, aiDetectionsReceivedAt]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const rect = canvas.getBoundingClientRect();
    const viewW = Math.max(1, Math.round(rect.width));
    const viewH = Math.max(1, Math.round(rect.height));
    const dpr = typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1;

    if (canvas.width !== Math.round(viewW * dpr) || canvas.height !== Math.round(viewH * dpr)) {
      canvas.width = Math.round(viewW * dpr);
      canvas.height = Math.round(viewH * dpr);
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, viewW, viewH);

    if (!aiDetections || aiStatus.ai_camera === 'off') return;
    if (performance.now() - aiDetectionsReceivedAt > STALE_TIMEOUT_MS) return;

    const items: DrawItem[] = [];
    let srcW = aiDetections.frame_w || 640;
    let srcH = aiDetections.frame_h || 480;

    if (cameraId === 'thermal') {
      // On thermal viewport, draw detected thermal hotspots (living 28-42°C & fire >=100°C)
      srcW = 640;
      srcH = 496;
      for (const hs of aiDetections.hotspots || []) {
        const isFire = hs.kind === 'fire';
        const tag = isFire
          ? `מוקד אש • ${hs.temp_max_c.toFixed(1)}°C`
          : `חום חי • ${hs.temp_c.toFixed(1)}°C`;
        items.push({
          bbox: hs.bbox,
          label: tag,
          stroke: isFire ? '#F87171' : '#FCA50A',
          fill: isFire ? 'rgba(248, 113, 113, 0.16)' : 'rgba(252, 165, 10, 0.14)',
          dashed: !isFire,
        });
      }
    } else if (aiDetections.camera === cameraId && aiStatus.ai_camera === cameraId) {
      for (const det of aiDetections.detections || []) {
        const palette = getClassPalette(det.class, det.source);
        const parts: string[] = [det.label_he || det.class];
        if (det.conf !== null && det.conf !== undefined) {
          parts.push(`${Math.round(det.conf * 100)}%`);
        }
        if (det.temp_c !== null && det.temp_c !== undefined) {
          parts.push(`${det.temp_c.toFixed(1)}°C`);
        }
        items.push({
          bbox: det.bbox,
          label: parts.join(' • '),
          stroke: palette.stroke,
          fill: palette.fill,
          dashed: palette.dashed,
        });
      }
    }

    if (items.length === 0) return;

    // Exact object-fit: cover mapping from (srcW, srcH) to (viewW, viewH)
    const scale = Math.max(viewW / srcW, viewH / srcH);
    const renderedW = srcW * scale;
    const renderedH = srcH * scale;
    const offsetX = (viewW - renderedW) / 2;
    const offsetY = (viewH - renderedH) / 2;

    const fontSize = compact ? 11 : 13;
    ctx.font = `600 ${fontSize}px Heebo, system-ui, -apple-system, sans-serif`;
    ctx.textBaseline = 'middle';

    for (const item of items) {
      const [nx1, ny1, nx2, ny2] = item.bbox;
      const x1 = Math.max(2, offsetX + nx1 * renderedW);
      const y1 = Math.max(2, offsetY + ny1 * renderedH);
      const x2 = Math.min(viewW - 2, offsetX + nx2 * renderedW);
      const y2 = Math.min(viewH - 2, offsetY + ny2 * renderedH);
      const bw = x2 - x1;
      const bh = y2 - y1;
      if (bw < 6 || bh < 6) continue;

      // Subtle translucent tint inside box
      ctx.save();
      ctx.fillStyle = item.fill;
      ctx.fillRect(x1, y1, bw, bh);

      // Main bounding box outline
      ctx.strokeStyle = item.stroke;
      ctx.lineWidth = compact ? 1.75 : 2.25;
      if (item.dashed) {
        ctx.setLineDash([6, 4]);
      }
      ctx.strokeRect(x1, y1, bw, bh);
      ctx.setLineDash([]);

      // Tactical corner brackets for quick visual acquisition
      if (!compact && bw >= 28 && bh >= 28) {
        const cLen = Math.min(14, bw * 0.25, bh * 0.25);
        ctx.lineWidth = 3.25;
        ctx.beginPath();
        // Top-left
        ctx.moveTo(x1, y1 + cLen);
        ctx.lineTo(x1, y1);
        ctx.lineTo(x1 + cLen, y1);
        // Top-right
        ctx.moveTo(x2 - cLen, y1);
        ctx.lineTo(x2, y1);
        ctx.lineTo(x2, y1 + cLen);
        // Bottom-left
        ctx.moveTo(x1, y2 - cLen);
        ctx.lineTo(x1, y2);
        ctx.lineTo(x1 + cLen, y2);
        // Bottom-right
        ctx.moveTo(x2 - cLen, y2);
        ctx.lineTo(x2, y2);
        ctx.lineTo(x2, y2 - cLen);
        ctx.stroke();
      }

      // High-contrast label pill above (or inside top of) bounding box
      if (!compact || bw >= 36) {
        const padX = compact ? 6 : 8;
        const pillH = compact ? 20 : 24;
        const textW = ctx.measureText(item.label).width;
        const pillW = Math.min(viewW - 8, textW + padX * 2);
        const pillX = Math.max(4, Math.min(viewW - pillW - 4, x1));
        const pillY = y1 - pillH - 4 >= 4 ? y1 - pillH - 4 : y1 + 4;

        ctx.fillStyle = 'rgba(11, 15, 23, 0.88)';
        ctx.beginPath();
        if (typeof ctx.roundRect === 'function') {
          ctx.roundRect(pillX, pillY, pillW, pillH, 6);
        } else {
          ctx.rect(pillX, pillY, pillW, pillH);
        }
        ctx.fill();

        ctx.lineWidth = 1.25;
        ctx.strokeStyle = item.stroke;
        ctx.stroke();

        ctx.fillStyle = '#EEF2F7';
        ctx.direction = 'rtl';
        ctx.textAlign = 'right';
        ctx.fillText(item.label, pillX + pillW - padX, pillY + pillH / 2 + 0.5);
      }
      ctx.restore();
    }
  }, [cameraId, compact, aiStatus, aiDetections, aiDetectionsReceivedAt, sizeTick, expireTick]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{
        position: 'absolute',
        inset: 0,
        inlineSize: '100%',
        blockSize: '100%',
        pointerEvents: 'none',
        zIndex: 3,
      }}
    />
  );
};
