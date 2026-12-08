import React from 'react';
import {
  Compass,
  Crosshair,
  Eye,
  Info,
  Layers,
  Minimize2,
  Minus,
  Play,
  Plus,
} from 'lucide-react';
import { CameraViewport } from '../components/cameras/CameraViewport';
import { SlamMapCanvas } from '../components/map/SlamMapCanvas';
import { autonomyStore, useAutonomyStore } from '../stores/autonomyStore';
import { useTelemetryStore } from '../stores/telemetryStore';
import { uiStore } from '../stores/uiStore';

export const MapAutonomyPage: React.FC = () => {
  const {
    status,
    mapZoom,
    layers,
    selectedMapMode,
    selectedMissionId,
    durationMin,
    previewGoal,
    pipMinimized,
  } = useAutonomyStore();
  const { telemetry } = useTelemetryStore();

  const selectedMission =
    status.available_missions.find((m) => m.id === selectedMissionId) ||
    status.available_missions[0];

  return (
    <>
      <div className="section-header">
        <div>
          <h1 className="type-title">מפה ואוטונומיה</h1>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
            תצוגת 2D SLAM, סריקת LiDAR וניהול משימות ניווט אוטונומיות
          </p>
        </div>
        <span className="badge badge--neutral">
          <Compass size={15} strokeWidth={1.75} />
          <span>{status.status_label}</span>
        </span>
      </div>

      {/* Calm Informational Standby Banner (Unconnected per user scope) */}
      <div className="alert-banner alert-banner--info" style={{ borderRadius: 'var(--ref-radius-md)' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <Info size={20} strokeWidth={1.75} />
          <span>{status.notice}</span>
        </div>
        <button
          type="button"
          className="btn btn--secondary"
          style={{ minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' }}
          onClick={() => uiStore.navigate('control')}
        >
          חזרה לנהיגה ידנית
        </button>
      </div>

      <div className="map-layout">
        {/* 70% 2D SLAM + LiDAR Canvas Stage */}
        <div className="map-canvas-stage">
          <SlamMapCanvas interactiveGoal={selectedMissionId === 'goto_goal'} />

          {/* Top-Right Readout Pill */}
          <div className="hud-overlay-pill hud-overlay-pill--top-start">
            <Compass size={15} strokeWidth={1.75} color="#38BDF8" />
            <bdi>
              X: {status.pose.x.toFixed(2)}m | Y: {status.pose.y.toFixed(2)}m | Yaw:{' '}
              {Math.round(telemetry.imu.yaw)}°
            </bdi>
            {previewGoal && (
              <span style={{ color: '#38BDF8' }}>
                • יעד: <bdi>({previewGoal.x}m, {previewGoal.y}m)</bdi>
              </span>
            )}
          </div>

          {/* Accessible Floating Map Tools (+ / - / Center / Layers — WCAG 2.5.7) */}
          <div className="map-floating-tools" role="toolbar" aria-label="כלי שליטה במפה">
            <button
              type="button"
              className="btn btn--secondary btn--icon"
              aria-label="הגדל מפה"
              title="זום פנימה"
              onClick={() => autonomyStore.setZoom(mapZoom + 0.25)}
            >
              <Plus size={18} strokeWidth={1.75} />
            </button>
            <button
              type="button"
              className="btn btn--secondary btn--icon"
              aria-label="הקטן מפה"
              title="זום החוצה"
              onClick={() => autonomyStore.setZoom(mapZoom - 0.25)}
            >
              <Minus size={18} strokeWidth={1.75} />
            </button>
            <button
              type="button"
              className="btn btn--secondary btn--icon"
              aria-label="מרכז על הרובוט"
              title="מרכז על הרובוט"
              onClick={() => autonomyStore.centerOnRobot()}
            >
              <Crosshair size={18} strokeWidth={1.75} />
            </button>
            <button
              type="button"
              className={`btn ${layers.grid ? 'btn--primary' : 'btn--secondary'} btn--icon`}
              aria-label="הצג/הסתר רשת קואורדינטות"
              title="שכבת רשת"
              onClick={() => autonomyStore.toggleLayer('grid')}
            >
              <Layers size={18} strokeWidth={1.75} />
            </button>
          </div>

          {/* Floating Live Camera PiP (240x135px — UI §4.3) */}
          {pipMinimized ? (
            <button
              type="button"
              className="btn btn--secondary"
              style={{
                position: 'absolute',
                insetBlockEnd: '12px',
                insetInlineStart: '12px',
                zIndex: 10,
                fontSize: 'var(--ref-type-caption)',
              }}
              onClick={() => autonomyStore.setPipMinimized(false)}
            >
              <Eye size={16} strokeWidth={1.75} />
              <span>הצג מצלמה חיה</span>
            </button>
          ) : (
            <div className="map-pip-box">
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  padding: '2px 6px 4px',
                }}
              >
                <span className="type-caption" style={{ fontWeight: 600 }}>
                  מצלמה עליונה (PiP)
                </span>
                <button
                  type="button"
                  className="btn btn--tertiary btn--icon"
                  aria-label="מזער חלון וידאו צף"
                  style={{ minInlineSize: '30px', minHeight: '30px', padding: '2px' }}
                  onClick={() => autonomyStore.setPipMinimized(true)}
                >
                  <Minimize2 size={15} strokeWidth={1.75} />
                </button>
              </div>
              <CameraViewport cameraId="top" showHud={false} lowQuality compact />
            </div>
          )}
        </div>

        {/* 30% Mission Management Panel (Single clean column — UI §4.3) */}
        <aside className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <h2 className="type-subtitle">הגדרת משימה אוטונומית</h2>

          {/* 1. Map Selector */}
          <div className="field">
            <span className="field__label">1. בחירת מפה</span>
            <div className="segmented segmented--full">
              <button
                type="button"
                className={`segmented__btn ${
                  selectedMapMode === 'new_slam' ? 'segmented__btn--active' : ''
                }`}
                onClick={() => autonomyStore.setSelectedMapMode('new_slam')}
              >
                מיפוי חדש (SLAM)
              </button>
              <button
                type="button"
                className={`segmented__btn ${
                  selectedMapMode === 'saved_map' ? 'segmented__btn--active' : ''
                }`}
                onClick={() => autonomyStore.setSelectedMapMode('saved_map')}
              >
                מפה שמורה
              </button>
            </div>
            {selectedMapMode === 'saved_map' && (
              <p className="field__hint">
                טרם נשמרו מפות במערכת. בעת חיבור מנוע ה-SLAM יופיעו כאן המפות השמורות לבחירה.
              </p>
            )}
          </div>

          {/* 2. Mission Type Selector */}
          <div className="field">
            <label htmlFor="mission-select" className="field__label">
              2. סוג משימה
            </label>
            <select
              id="mission-select"
              className="select"
              value={selectedMissionId}
              onChange={(e) => autonomyStore.setSelectedMissionId(e.target.value)}
            >
              {status.available_missions.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
            {selectedMission && <p className="field__hint">{selectedMission.description}</p>}
          </div>

          {/* 3. Mission Parameters */}
          <div className="field">
            <label htmlFor="mission-duration-input" className="field__label">
              3. משך סריקה מירבי (דקות)
            </label>
            <input
              id="mission-duration-input"
              type="text"
              inputMode="decimal"
              className="input"
              value={durationMin}
              onChange={(e) => autonomyStore.setDurationMin(e.target.value)}
            />
          </div>

          {/* Progressive Disclosure for Advanced Navigation Thresholds */}
          <details className="accordion" style={{ background: 'var(--sys-surface-elevated)' }}>
            <summary className="accordion__summary" style={{ fontSize: 'var(--ref-type-body)', minHeight: '46px' }}>
              <span>פרמטרים מתקדמים (NBV)</span>
            </summary>
            <div className="accordion__body">
              <div className="field">
                <span className="type-caption" style={{ fontWeight: 600 }}>
                  מהירות אוטונומית מירבית: <bdi>0.08 m/s</bdi>
                </span>
                <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                  מרחק בטיחות ממכשול: <bdi>0.35 m</bdi>
                </span>
              </div>
            </div>
          </details>

          {/* Service Readiness Summary */}
          <div
            className="card card--compact card--elevated"
            style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
          >
            <span className="type-caption" style={{ fontWeight: 600 }}>
              סטטוס שירותי אוטונומיה
            </span>
            {status.services.map((srv) => (
              <div
                key={srv.id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  fontSize: 'var(--ref-type-caption)',
                }}
              >
                <span>{srv.name}</span>
                <span className="badge badge--neutral">{srv.label}</span>
              </div>
            ))}
          </div>

          {/* 4. Single Primary Action Button (Disabled cleanly while unconnected) */}
          <button
            type="button"
            className="btn btn--primary btn--full"
            style={{ minHeight: '48px', marginBlockStart: 'auto' }}
            disabled
            title="מצב אוטונומי אינו מחובר בגרסה הנוכחית"
          >
            <Play size={18} strokeWidth={2} />
            <span>התחל משימה (מוכן לחיבור עתידי)</span>
          </button>
        </aside>
      </div>
    </>
  );
};
