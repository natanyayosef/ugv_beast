import React, { useState } from 'react';
import { CameraOff, Cpu, Flame, RefreshCw, Sparkles, Video } from 'lucide-react';
import { apiClient } from '../../services/apiClient';
import { cameraStore, useCameraStore } from '../../stores/cameraStore';
import { useTelemetryStore } from '../../stores/telemetryStore';
import { uiStore } from '../../stores/uiStore';
import type { CameraId } from '../../types/robot';
import { CV_MODES, formatDurationMmSs } from '../ui/CvConstants';
import { AiDetectionOverlay } from './AiDetectionOverlay';

interface CameraViewportProps {
  cameraId: CameraId;
  showHud?: boolean;
  lowQuality?: boolean;
  shortcutHint?: string;
  compact?: boolean;
}

export const CameraViewport: React.FC<CameraViewportProps> = ({
  cameraId,
  showHud = true,
  lowQuality = false,
  shortcutHint,
  compact = false,
}) => {
  const { status, streamNonce, aiStatus } = useCameraStore();
  const { telemetry, wsConnected } = useTelemetryStore();
  const [imgError, setImgError] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);

  const cam = status.cameras[cameraId];
  const weakWifi = telemetry.network.rssi < -75;
  const useLow = lowQuality || weakWifi;

  const cvLabel =
    status.cv_mode !== 'none'
      ? CV_MODES.find((m) => m.id === status.cv_mode)?.shortLabel || status.cv_mode
      : null;

  const isAiTarget = aiStatus.ai_camera === cameraId;

  const handleReconnect = async (e: React.MouseEvent) => {
    e.stopPropagation();
    setReconnecting(true);
    try {
      const res = await apiClient.reconnectCamera(cameraId);
      setImgError(!res.connected);
      cameraStore.bumpStreamNonce();
      uiStore.addToast({
        kind: res.connected ? 'success' : 'warning',
        message: res.message,
      });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'ניסיון החיבור למצלמה נכשל.',
      });
    } finally {
      setReconnecting(false);
    }
  };

  // 1. Unconnected Thermal Camera Slot (Graceful placeholder until ESP32-S3 connects on TCP :3333)
  if ((cameraId === 'thermal' && !cam.connected) || cam.future_placeholder) {
    return (
      <div className="camera-viewport" style={{ flexDirection: 'column', padding: '16px', gap: '12px' }}>
        {showHud && (
          <div className="hud-overlay-pill hud-overlay-pill--top-start">
            <Flame size={15} strokeWidth={1.75} color="#FCA50A" />
            <span>
              מצלמה טרמית {shortcutHint ? `(${shortcutHint})` : ''}
            </span>
          </div>
        )}
        <Flame size={compact ? 28 : 40} strokeWidth={1.75} color="#FCA50A" />
        <div style={{ textAlign: 'center', maxInlineSize: '36ch' }}>
          <p className={compact ? 'type-caption' : 'type-subtitle'} style={{ color: '#EEF2F7', fontWeight: 600 }}>
            מצלמה טרמית — מוכנה לחיבור (TCP :3333)
          </p>
          {!compact && (
            <p className="type-caption" style={{ color: '#A7B8CF', marginBlockStart: '4px' }}>
              חיישן החום אינו מחובר כרגע. עם חיבור ה-ESP32-S3 ב-Wi-Fi יוצגו כאן זרם Inferno חי וקריאות טמפרטורה.
            </p>
          )}
        </div>
        <div style={{ inlineSize: compact ? '85%' : '68%', display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <div className="inferno-bar" aria-label="סקאלת חום Inferno" />
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: '12px',
              color: '#A7B8CF',
            }}
          >
            <bdi>Min: --°C</bdi>
            {!compact && <bdi>Center: --°C</bdi>}
            <bdi>Max: --°C</bdi>
          </div>
        </div>
      </div>
    );
  }

  // 2. Live / Disconnected Camera State (Top, Bottom, or Connected Thermal)
  const isAvailable = wsConnected && cam.connected && !imgError && Boolean(cam.stream_url);
  const streamSrc = isAvailable
    ? `${cam.stream_url}?quality=${useLow ? 'low' : 'normal'}&n=${streamNonce}`
    : '';

  const temps = cam.temps;
  const fmtTemp = (v: number | null | undefined) =>
    v === null || v === undefined ? '--' : v.toFixed(1);

  return (
    <div className="camera-viewport">
      {isAvailable ? (
        <>
          <img
            src={streamSrc}
            alt={`זרם וידאו חי – ${cam.name}`}
            className="camera-viewport__img"
            onError={() => setImgError(true)}
          />
          <AiDetectionOverlay cameraId={cameraId} compact={compact} />
        </>
      ) : (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: '10px',
            padding: '16px',
            textAlign: 'center',
            color: '#A7B8CF',
          }}
        >
          <CameraOff size={compact ? 26 : 38} strokeWidth={1.75} color="#F87171" />
          <p className={compact ? 'type-caption' : 'type-body'} style={{ color: '#EEF2F7', fontWeight: 600 }}>
            {!wsConnected
              ? 'ממתין לחיבור לרובוט...'
              : `${cam.name} אינה זמינה כרגע`}
          </p>
          {!compact && wsConnected && (
            <p className="type-caption" style={{ maxInlineSize: '36ch' }}>
              בדוק את החיבור הפיזי של המצלמה לרובוט. שאר המצלמות והנהיגה ממשיכות לפעול כרגיל.
            </p>
          )}
          {wsConnected && (
            <button
              type="button"
              className="btn btn--secondary"
              style={{ minHeight: '38px', padding: '6px 14px', fontSize: 'var(--ref-type-caption)' }}
              disabled={reconnecting}
              onClick={handleReconnect}
            >
              <RefreshCw size={15} strokeWidth={1.75} />
              <span>{reconnecting ? 'בודק חיבור...' : 'נסה לחבר'}</span>
            </button>
          )}
        </div>
      )}

      {/* Top-Start Scrim Pill (Right in RTL): Camera Name + FPS + Zoom + AI / CV / REC */}
      {showHud && (
        <div className="hud-overlay-pill hud-overlay-pill--top-start">
          {cameraId === 'thermal' ? (
            <Flame size={15} strokeWidth={1.75} color="#FCA50A" />
          ) : (
            <Video size={15} strokeWidth={1.75} color="#38BDF8" />
          )}
          <span>
            {cam.name}
            {shortcutHint ? ` (${shortcutHint})` : ''}
          </span>
          {isAvailable && (
            <>
              <span aria-hidden="true">•</span>
              <bdi>{Math.round(cam.fps || 0)} FPS</bdi>
              {cameraId !== 'thermal' && (
                <>
                  <span aria-hidden="true">•</span>
                  <bdi>x{status.zoom}</bdi>
                </>
              )}
            </>
          )}
          {isAiTarget && (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                color:
                  !aiStatus.worker_connected || aiStatus.worker_state === 'loading'
                    ? '#FBBF24'
                    : '#34D399',
                marginInlineStart: '4px',
              }}
            >
              <Cpu size={13} strokeWidth={1.75} />
              <span>
                {!aiStatus.worker_connected
                  ? 'AI: מתחבר לשירות הרקע...'
                  : aiStatus.worker_state === 'loading'
                  ? 'AI: טוען ל-GPU...'
                  : `AI${aiStatus.worker_fps > 0 ? ` ${Math.round(aiStatus.worker_fps)}fps` : ' פעיל'}`}
              </span>
            </span>
          )}
          {cvLabel && cameraId === 'top' && (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                color: '#38BDF8',
                marginInlineStart: '4px',
              }}
            >
              <Sparkles size={13} strokeWidth={1.75} />
              <span>CV: {cvLabel}</span>
            </span>
          )}
          {status.recording.active && cameraId === 'top' && (
            <span style={{ color: '#F87171', fontWeight: 700, marginInlineStart: '4px' }}>
              ● REC <bdi>{formatDurationMmSs(status.recording.duration_sec)}</bdi>
            </span>
          )}
        </div>
      )}

      {/* Live Thermal Temperature Readout Pill (Min / Center / Max °C + Inferno bar) */}
      {showHud && cameraId === 'thermal' && isAvailable && (
        <div
          className="hud-overlay-pill"
          style={{
            insetBlockEnd: 'var(--ref-space-3)',
            insetInlineStart: 'var(--ref-space-3)',
            flexDirection: 'column',
            alignItems: 'stretch',
            gap: '4px',
            minInlineSize: compact ? '150px' : '220px',
          }}
        >
          <div className="inferno-bar" aria-hidden="true" />
          <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px', fontSize: '12px' }}>
            <bdi>Min: {fmtTemp(temps?.min)}°C</bdi>
            {!compact && <bdi>Center: {fmtTemp(temps?.center)}°C</bdi>}
            <bdi style={{ color: '#FCA50A' }}>Max: {fmtTemp(temps?.max)}°C</bdi>
          </div>
        </div>
      )}

      {/* Bottom-End (Left in RTL): always-available camera restart */}
      {showHud && !compact && isAvailable && (
        <button
          type="button"
          className="camera-restart-btn"
          title={`הפעל מחדש את ${cam.name}`}
          aria-label={`הפעל מחדש את ${cam.name}`}
          disabled={reconnecting}
          onClick={handleReconnect}
        >
          <RefreshCw
            size={15}
            strokeWidth={1.75}
            className={reconnecting ? 'camera-restart-btn__icon--spin' : undefined}
          />
          <span>{reconnecting ? 'מפעיל מחדש...' : 'הפעל מחדש'}</span>
        </button>
      )}

      {/* Top-End Scrim Pill (Left in RTL): Gimbal Pan/Tilt Readout */}
      {showHud && !compact && cameraId === 'top' && (
        <div className="hud-overlay-pill hud-overlay-pill--top-end">
          <bdi>
            Pan {telemetry.gimbal.pan.toFixed(0)}° | Tilt {telemetry.gimbal.tilt.toFixed(0)}°
          </bdi>
        </div>
      )}
    </div>
  );
};
