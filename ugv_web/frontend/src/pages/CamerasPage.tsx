import React from 'react';
import { Cpu, Eye, Grid2x2, Lock, Sparkles, Unlock } from 'lucide-react';
import { CameraViewport } from '../components/cameras/CameraViewport';
import { CV_MODES, DETECTION_REACTIONS, HEAD_LIGHT_MODES } from '../components/ui/CvConstants';
import { wsClient } from '../services/wsClient';
import { cameraStore, useCameraStore } from '../stores/cameraStore';
import { useTelemetryStore } from '../stores/telemetryStore';
import type {
  AiCameraSource,
  CameraId,
  CvMode,
  DetectionReaction,
  HeadLightMode,
} from '../types/robot';

const AI_SOURCES: Array<{ id: AiCameraSource; label: string; hint: string }> = [
  { id: 'off', label: 'כבוי', hint: 'ללא עיבוד AI במחשב האישי (אפס עומס רשת)' },
  {
    id: 'top',
    label: 'עליונה (Fusion)',
    hint: 'YOLO11s (אדם/חתול/כלב) על הגימבל + הצלבת טמפ׳ עם המצלמה הטרמית כשתחובר',
  },
  {
    id: 'bottom',
    label: 'תחתונה (OAK)',
    hint: 'YOLO11s על מצלמת השלדה התחתונה + איתור כתמי חום עצמאי בטרמית',
  },
];

export const CamerasPage: React.FC = () => {
  const { primaryCamera, camerasLayout, status, aiStatus, aiDetections } = useCameraStore();
  const { wsConnected } = useTelemetryStore();

  const thermalConnected = status.cameras.thermal.connected;

  const handleAiCamera = (source: AiCameraSource) => {
    cameraStore.setOptimisticAiCamera(source);
    wsClient.setAiCamera(source);
  };

  const handleCvMode = (mode: CvMode) => {
    wsClient.setCameraSettings({ cv_mode: mode });
    cameraStore.updateStatus({ ...status, cv_mode: mode });
  };

  const handleReaction = (reaction: DetectionReaction) => {
    wsClient.setCameraSettings({ detection_reaction: reaction });
    cameraStore.updateStatus({ ...status, detection_reaction: reaction });
  };

  const handleMotionLock = () => {
    const next = !status.motion_lock;
    wsClient.setCameraSettings({ motion_lock: next });
    cameraStore.updateStatus({ ...status, motion_lock: next });
  };

  const handleHeadLight = (mode: HeadLightMode) => {
    wsClient.setCameraSettings({ head_light: mode });
    cameraStore.updateStatus({ ...status, head_light: mode });
  };

  const activeAiHint =
    AI_SOURCES.find((s) => s.id === aiStatus.ai_camera)?.hint || AI_SOURCES[0].hint;
  const activeDetCount =
    aiStatus.ai_camera !== 'off' && aiDetections ? aiDetections.detections.length : 0;

  return (
    <>
      <div className="section-header">
        <div>
          <h1 className="type-title">מצלמות, טרמי וזיהוי AI</h1>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
            תצוגת 3 המצלמות (עליונה, תחתונה וטרמית), זיהוי AI חיצוני (YOLO11s + Sensor Fusion) ו-CV מקומי
          </p>
        </div>

        <div className="segmented" role="group" aria-label="פריסת תצוגת מצלמות">
          <button
            type="button"
            className={`segmented__btn ${
              camerasLayout === 'parallel' ? 'segmented__btn--active' : ''
            }`}
            onClick={() => cameraStore.setCamerasLayout('parallel')}
          >
            <Grid2x2 size={15} strokeWidth={1.75} />
            <span>3 מצלמות במקביל</span>
          </button>
          <button
            type="button"
            className={`segmented__btn ${
              camerasLayout === 'single' ? 'segmented__btn--active' : ''
            }`}
            onClick={() => cameraStore.setCamerasLayout('single')}
          >
            <Eye size={15} strokeWidth={1.75} />
            <span>מצלמה מוגדלת</span>
          </button>
        </div>
      </div>

      <div className="control-grid">
        {/* Bento Multi-Camera Viewport Stage */}
        <div className="control-stage">
          {camerasLayout === 'single' ? (
            <div className="camera-card">
              <div className="segmented segmented--full" style={{ marginBlockEnd: '4px' }}>
                {(
                  [
                    { id: 'top', label: 'מצלמה עליונה' },
                    { id: 'bottom', label: 'מצלמה תחתונה' },
                    {
                      id: 'thermal',
                      label: thermalConnected ? 'מצלמה טרמית' : 'מצלמה טרמית (מוכן)',
                    },
                  ] as Array<{ id: CameraId; label: string }>
                ).map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    className={`segmented__btn ${
                      primaryCamera === c.id ? 'segmented__btn--active' : ''
                    }`}
                    onClick={() => cameraStore.setPrimaryCamera(c.id)}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
              <CameraViewport cameraId={primaryCamera} />
            </div>
          ) : (
            <>
              {/* Hero Top Camera */}
              <div className="camera-card">
                <CameraViewport cameraId="top" shortcutHint="עליונה" />
              </div>

              {/* Parallel Bottom + Thermal Bento Pair */}
              <div className="two-col-grid">
                <div className="camera-card">
                  <CameraViewport cameraId="bottom" shortcutHint="תחתונה" />
                </div>
                <div className="camera-card">
                  <CameraViewport cameraId="thermal" shortcutHint="טרמית" />
                </div>
              </div>
            </>
          )}
        </div>

        {/* Offboard AI (YOLO11s) + Local CV Side Panel */}
        <aside className="control-panel-stack" aria-label="הגדרות AI וראייה ממוחשבת">
          {/* 1. Offboard PC AI Worker Selector Card */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Cpu size={20} strokeWidth={1.75} color="var(--sys-action)" />
                <span>זיהוי AI (YOLO11s)</span>
              </h2>
              <span
                className={`badge ${
                  !aiStatus.worker_connected
                    ? 'badge--neutral'
                    : aiStatus.worker_state === 'loading'
                    ? 'badge--warning'
                    : 'badge--success'
                }`}
              >
                {!aiStatus.worker_connected
                  ? 'מחפש שירות רקע במחשב...'
                  : aiStatus.worker_state === 'loading'
                  ? 'טוען מודל ל-GPU...'
                  : aiStatus.ai_camera === 'off'
                  ? 'מוכן במחשב (בהמתנה • 0% GPU)'
                  : `פעיל${aiStatus.worker_fps > 0 ? ` • ${Math.round(aiStatus.worker_fps)} FPS` : ''}`}
              </span>
            </div>

            {aiStatus.worker_connected && aiStatus.worker_device && (
              <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                מאיץ פעיל: <bdi style={{ color: 'var(--sys-text-primary)', fontWeight: 600 }}>{aiStatus.worker_device}</bdi>
                {activeDetCount > 0 ? ` • זוהו כעת: ${activeDetCount}` : ''}
              </p>
            )}

            <div className="field">
              <span className="type-caption" style={{ fontWeight: 600, color: 'var(--sys-text-secondary)' }}>
                מקור מצלמה לזיהוי אדם / חתול / כלב
              </span>
              <div className="segmented segmented--full" role="group" aria-label="בורר מקור מצלמת AI">
                {AI_SOURCES.map((src) => (
                  <button
                    key={src.id}
                    type="button"
                    disabled={!wsConnected}
                    className={`segmented__btn ${
                      aiStatus.ai_camera === src.id ? 'segmented__btn--active' : ''
                    }`}
                    onClick={() => handleAiCamera(src.id)}
                  >
                    {src.label}
                  </button>
                ))}
              </div>
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                {activeAiHint}
              </span>
            </div>
          </section>

          {/* 2. Local Raspberry Pi Computer Vision (9 Modes) */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Sparkles size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>מצבי CV מקומיים ב-Pi</span>
            </h2>

            <div
              role="radiogroup"
              aria-label="בחירת מצב ראייה ממוחשבת"
              style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
            >
              {CV_MODES.map((m) => {
                const selected = status.cv_mode === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    disabled={!wsConnected}
                    onClick={() => handleCvMode(m.id)}
                    style={{
                      textAlign: 'start',
                      padding: '10px 12px',
                      borderRadius: 'var(--ref-radius-sm)',
                      border: `1.5px solid ${
                        selected ? 'var(--sys-action)' : 'var(--sys-border-subtle)'
                      }`,
                      background: selected ? 'var(--sys-action-subtle)' : 'var(--sys-surface-elevated)',
                      color: 'var(--sys-text-primary)',
                      fontFamily: 'inherit',
                      cursor: wsConnected ? 'pointer' : 'not-allowed',
                      display: 'flex',
                      flexDirection: 'column',
                      gap: '2px',
                    }}
                  >
                    <span className="type-body" style={{ fontWeight: 600 }}>
                      {m.label}
                    </span>
                    <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                      {m.description}
                    </span>
                  </button>
                );
              })}
            </div>
          </section>

          {/* Secondary Layer: Detection Reaction, Motion Lock & Head Light */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <h2 className="type-subtitle">תגובת זיהוי ומעקב</h2>

            <div className="field">
              <span className="type-caption" style={{ fontWeight: 600, color: 'var(--sys-text-secondary)' }}>
                פעולה אוטומטית בעת זיהוי
              </span>
              <div className="segmented segmented--full">
                {DETECTION_REACTIONS.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    disabled={!wsConnected}
                    className={`segmented__btn ${
                      status.detection_reaction === r.id ? 'segmented__btn--active' : ''
                    }`}
                    onClick={() => handleReaction(r.id)}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <p className="type-body" style={{ fontWeight: 600 }}>
                  נעילת מעקב גימבל
                </p>
                <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                  {status.motion_lock ? 'הגימבל נעול ידנית' : 'הגימבל עוקב אוטומטית אחר מטרה'}
                </p>
              </div>
              <button
                type="button"
                className={`btn ${!status.motion_lock ? 'btn--primary' : 'btn--secondary'}`}
                disabled={!wsConnected}
                onClick={handleMotionLock}
              >
                {status.motion_lock ? <Lock size={16} /> : <Unlock size={16} />}
                <span>{status.motion_lock ? 'נעול' : 'עוקב'}</span>
              </button>
            </div>

            <div className="field">
              <span className="type-caption" style={{ fontWeight: 600, color: 'var(--sys-text-secondary)' }}>
                תאורת ראש / מצלמה
              </span>
              <div className="segmented segmented--full">
                {HEAD_LIGHT_MODES.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    disabled={!wsConnected}
                    className={`segmented__btn ${
                      status.head_light === m.id ? 'segmented__btn--active' : ''
                    }`}
                    onClick={() => handleHeadLight(m.id)}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>
          </section>
        </aside>
      </div>
    </>
  );
};
