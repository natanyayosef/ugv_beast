import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Camera,
  ChevronDown,
  ChevronUp,
  CircleDot,
  Compass,
  Crosshair,
  Gamepad2,
  Lightbulb,
  Maximize2,
  SlidersHorizontal,
  Smartphone,
  Square,
} from 'lucide-react';
import { CameraViewport } from '../components/cameras/CameraViewport';
import { DirectionalPad } from '../components/controls/DirectionalPad';
import { VirtualJoystick } from '../components/controls/VirtualJoystick';
import { SlamMapCanvas } from '../components/map/SlamMapCanvas';
import {
  CV_MODES,
  formatDurationMmSs,
  HEAD_LIGHT_MODES,
  SPEED_MODES,
} from '../components/ui/CvConstants';
import { DriveHudOverlay } from '../components/layout/DriveHudOverlay';
import { apiClient } from '../services/apiClient';
import { TOUCH_GIMBAL_STEP, wsClient } from '../services/wsClient';
import { TurnScaleSlider } from '../components/controls/TurnScaleSlider';
import { HornControls } from '../components/controls/HornControls';
import { cameraStore, useCameraStore } from '../stores/cameraStore';
import { useTelemetryStore } from '../stores/telemetryStore';
import { uiStore, useUiStore } from '../stores/uiStore';
import type { AiCameraSource, CameraId, CvMode, HeadLightMode, SpeedMode } from '../types/robot';

export const ControlPage: React.FC = () => {
  const { primaryCamera, mobileViewMode, status, aiStatus } = useCameraStore();
  const { wsConnected, telemetry, estop } = useTelemetryStore();
  const { controlInputMode, forceHudMode, pressedKeys } = useUiStore();

  const stageRef = useRef<HTMLDivElement | null>(null);
  const [isAutoLandscapeMobile, setIsAutoLandscapeMobile] = useState(false);
  const [dismissedAutoLandscape, setDismissedAutoLandscape] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);

  // Automatic transition to two-handed Drive HUD when phone rotates to landscape (UX §4)
  useEffect(() => {
    const checkOrientation = () => {
      const isMobileLandscape =
        window.innerWidth <= 960 &&
        window.innerHeight <= 520 &&
        window.innerWidth > window.innerHeight;
      setIsAutoLandscapeMobile(isMobileLandscape);
      if (!isMobileLandscape) {
        setDismissedAutoLandscape(false);
      }
    };
    checkOrientation();
    window.addEventListener('resize', checkOrientation);
    return () => window.removeEventListener('resize', checkOrientation);
  }, []);

  const showDriveHud = forceHudMode || (isAutoLandscapeMobile && !dismissedAutoLandscape);
  if (showDriveHud) {
    return (
      <DriveHudOverlay
        onExitHud={() => {
          uiStore.setForceHudMode(false);
          setDismissedAutoLandscape(true);
        }}
      />
    );
  }

  const driveDisabled = !wsConnected || estop.estop_active;

  // Determine which two camera tiles sit in the bottom row alongside the Mini-Map
  const allCams: Array<{ id: CameraId; keyHint: string }> = [
    { id: 'top', keyHint: 'מקש 1' },
    { id: 'bottom', keyHint: 'מקש 2' },
    { id: 'thermal', keyHint: 'מקש 3' },
  ];
  const secondaryCams = allCams.filter((c) => c.id !== primaryCamera);
  const primaryKeyHint = allCams.find((c) => c.id === primaryCamera)?.keyHint || 'מקש 1';

  const handleCapture = async () => {
    try {
      const targetCam: CameraId =
        primaryCamera === 'thermal' && status.cameras.thermal.connected
          ? 'thermal'
          : primaryCamera === 'bottom'
          ? 'bottom'
          : 'top';
      await apiClient.capturePhoto(targetCam);
      uiStore.addToast({
        kind: 'success',
        message: 'התמונה נשמרה בהצלחה',
        actionLabel: 'פתח בגלריה',
        actionRoute: 'media',
      });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בצילום תמונה',
      });
    }
  };

  const handleRecordToggle = async () => {
    try {
      const next = !status.recording.active;
      const res = await apiClient.toggleRecording(next);
      cameraStore.updateStatus(res.status);
      uiStore.addToast({
        kind: 'info',
        message: next ? 'הקלטת וידאו החלה' : 'ההקלטה הסתיימה ונשמרה בגלריה',
        actionLabel: next ? undefined : 'פתח בגלריה',
        actionRoute: next ? undefined : 'media',
      });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בהקלטת וידאו',
      });
    }
  };

  const handleAiCamera = (source: AiCameraSource) => {
    cameraStore.setOptimisticAiCamera(source);
    wsClient.setAiCamera(source);
  };

  const handleZoom = (z: 1 | 2 | 4) => {
    wsClient.setCameraSettings({ zoom: z });
    cameraStore.updateStatus({ ...status, zoom: z });
  };

  const handleHeadLight = (mode: HeadLightMode) => {
    wsClient.setCameraSettings({ head_light: mode });
    cameraStore.updateStatus({ ...status, head_light: mode });
  };

  const handleSpeedMode = (mode: SpeedMode) => {
    wsClient.setSpeedMode(mode);
  };


  const handleFullscreen = () => {
    if (!stageRef.current) return;
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => {});
    } else {
      stageRef.current.requestFullscreen?.().catch(() => {});
    }
  };

  return (
    <>
      <div className="section-header" style={{ marginBlockEnd: '4px' }}>
        <h1 className="type-title">שליטה ונהיגה</h1>
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <button
            type="button"
            className="btn btn--secondary"
            style={{ minHeight: '38px', padding: '6px 12px', fontSize: 'var(--ref-type-caption)' }}
            onClick={() => uiStore.setForceHudMode(true)}
          >
            <Smartphone size={16} strokeWidth={1.75} />
            <span>שלט מסך מלא (HUD)</span>
          </button>
        </div>
      </div>

      {/* Mobile Quick Camera View Switcher (UI §5.1) */}
      <div className="segmented segmented--full" aria-label="בחירת תצוגת מצלמה מהירה">
        {(
          [
            { id: 'top', label: 'עליונה (1)' },
            { id: 'bottom', label: 'תחתונה (2)' },
            { id: 'thermal', label: 'טרמית (3)' },
            { id: 'split', label: 'מפוצל' },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={`segmented__btn ${mobileViewMode === tab.id ? 'segmented__btn--active' : ''}`}
            onClick={() => cameraStore.setMobileViewMode(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      <div className="control-grid">
        {/* CENTER STAGE: Primary Video + Built-in Action Bar + 3 Secondary Tiles */}
        <div className="control-stage">
          {mobileViewMode === 'split' ? (
            <div className="two-col-grid">
              <div className="camera-card">
                <CameraViewport cameraId="top" shortcutHint="מקש 1" />
              </div>
              <div className="camera-card">
                <CameraViewport cameraId="bottom" shortcutHint="מקש 2" />
              </div>
            </div>
          ) : (
            <div className="camera-card" ref={stageRef}>
              <CameraViewport cameraId={primaryCamera} shortcutHint={primaryKeyHint} />

              {/* Built-in Bottom Action Bar (Never floating over video content — UI §4.2) */}
              <div className="camera-actions-bar">
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn btn--primary"
                    disabled={
                      !wsConnected ||
                      (primaryCamera === 'thermal' && !status.cameras.thermal.connected)
                    }
                    onClick={handleCapture}
                  >
                    <Camera size={18} strokeWidth={1.75} />
                    <span>צלם (C)</span>
                  </button>

                  <button
                    type="button"
                    className={`btn ${
                      status.recording.active ? 'btn--danger-outline' : 'btn--secondary'
                    }`}
                    disabled={!wsConnected}
                    onClick={handleRecordToggle}
                  >
                    {status.recording.active ? (
                      <>
                        <Square size={16} strokeWidth={2} />
                        <span>
                          עצור הקלטה (<bdi>{formatDurationMmSs(status.recording.duration_sec)}</bdi>)
                        </span>
                      </>
                    ) : (
                      <>
                        <CircleDot size={18} strokeWidth={1.75} />
                        <span>הקלט (R)</span>
                      </>
                    )}
                  </button>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <div className="segmented" role="group" aria-label="בורר מצלמת AI">
                    {(
                      [
                        { id: 'off', label: 'AI כבוי' },
                        { id: 'top', label: 'AI עליונה' },
                        { id: 'bottom', label: 'AI תחתונה' },
                      ] as Array<{ id: AiCameraSource; label: string }>
                    ).map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        disabled={!wsConnected}
                        className={`segmented__btn ${
                          aiStatus.ai_camera === opt.id ? 'segmented__btn--active' : ''
                        }`}
                        onClick={() => handleAiCamera(opt.id)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>

                  <div className="segmented" role="group" aria-label="זום דיגיטלי">
                    {([1, 2, 4] as const).map((z) => (
                      <button
                        key={z}
                        type="button"
                        className={`segmented__btn ${status.zoom === z ? 'segmented__btn--active' : ''}`}
                        onClick={() => handleZoom(z)}
                      >
                        <bdi>x{z}</bdi>
                      </button>
                    ))}
                  </div>

                  <div className="segmented hide-mobile" role="group" aria-label="תאורת ראש">
                    {HEAD_LIGHT_MODES.map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        className={`segmented__btn ${
                          status.head_light === m.id ? 'segmented__btn--active' : ''
                        }`}
                        onClick={() => handleHeadLight(m.id)}
                      >
                        {m.label}
                      </button>
                    ))}
                  </div>

                  <button
                    type="button"
                    className="btn btn--secondary btn--icon"
                    aria-label="מסך מלא"
                    title="מסך מלא"
                    onClick={handleFullscreen}
                  >
                    <Maximize2 size={18} strokeWidth={1.75} />
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Bottom Row: 2 Secondary Camera Tiles + Live Heading Mini-Map Tile */}
          <div className="secondary-tiles-grid">
            {secondaryCams.map((sc) => (
              <button
                key={sc.id}
                type="button"
                className="camera-tile-btn"
                aria-label={`החלף ל-${status.cameras[sc.id].name} בבמה המרכזית`}
                onClick={() => cameraStore.setPrimaryCamera(sc.id)}
              >
                <CameraViewport cameraId={sc.id} shortcutHint={sc.keyHint} lowQuality compact />
                <div
                  style={{
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    paddingInline: '4px',
                  }}
                >
                  <span className="type-caption" style={{ fontWeight: 600 }}>
                    {status.cameras[sc.id].name}
                  </span>
                  <span className="type-caption" style={{ color: 'var(--sys-action)' }}>
                    הצג בבמה
                  </span>
                </div>
              </button>
            ))}

            {/* 3rd Tile: SLAM + LiDAR Mini-Map Preview */}
            <button
              type="button"
              className="camera-tile-btn"
              aria-label="פתח מסך מפה ואוטונומיה"
              onClick={() => uiStore.navigate('map')}
            >
              <div className="camera-viewport">
                <SlamMapCanvas mini />
                <div className="hud-overlay-pill hud-overlay-pill--top-start">
                  <Compass size={14} strokeWidth={1.75} color="#38BDF8" />
                  <span>כיוון: <bdi>{Math.round(telemetry.imu.yaw)}°</bdi></span>
                </div>
              </div>
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  paddingInline: '4px',
                }}
              >
                <span className="type-caption" style={{ fontWeight: 600 }}>
                  מפת ניווט
                </span>
                <span className="type-caption" style={{ color: 'var(--sys-action)' }}>
                  למסך מפה ←
                </span>
              </div>
            </button>
          </div>
        </div>

        {/* LEFT CONTROL PANEL (320px Desktop / Collapsible Sheet on Mobile) */}
        <aside className="control-panel-stack" aria-label="לוח שליטה ונהיגה">
          {/* 1. Base Driving Card */}
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                <Gamepad2 size={20} strokeWidth={1.75} color="var(--sys-action)" />
                <span>נהיגת רובוט</span>
              </h2>

              <button
                type="button"
                className="btn btn--tertiary"
                style={{ minHeight: '34px', padding: '4px 10px', fontSize: 'var(--ref-type-caption)' }}
                onClick={() =>
                  uiStore.setControlInputMode(
                    controlInputMode === 'joystick' ? 'buttons' : 'joystick'
                  )
                }
              >
                <SlidersHorizontal size={14} strokeWidth={1.75} />
                <span>{controlInputMode === 'joystick' ? 'מצב חצים' : "ג'ויסטיק"}</span>
              </button>
            </div>

            {controlInputMode === 'joystick' ? (
              <VirtualJoystick
                label="ג'ויסטיק נהיגת בסיס הרובוט"
                variant="drive"
                disabled={driveDisabled}
                onMove={(nx, ny) => wsClient.setDriveVector(ny, nx)}
                onRelease={() => wsClient.sendImmediateStop()}
              />
            ) : (
              <DirectionalPad
                mode="drive"
                disabled={driveDisabled}
                onVector={(dx, dy) => wsClient.setDriveVector(dy, dx)}
                onCenterOrStop={() => wsClient.sendImmediateStop()}
              />
            )}

            {/* Live Keyboard WASD Visual Indicators */}
            <div className="keycap-row hide-mobile" aria-label="חיווי מקשי נהיגה WASD">
              <span className={`keycap ${pressedKeys.KeyA ? 'keycap--pressed' : ''}`}>A</span>
              <span className={`keycap ${pressedKeys.KeyW ? 'keycap--pressed' : ''}`}>W</span>
              <span className={`keycap ${pressedKeys.KeyS ? 'keycap--pressed' : ''}`}>S</span>
              <span className={`keycap ${pressedKeys.KeyD ? 'keycap--pressed' : ''}`}>D</span>
            </div>

            <div className="field">
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
                דרגת מהירות
              </span>
              <div className="segmented segmented--full" role="group" aria-label="בחירת מהירות נהיגה">
                {SPEED_MODES.map((sp) => (
                  <button
                    key={sp.id}
                    type="button"
                    className={`segmented__btn ${
                      telemetry.motion.speed_mode === sp.id ? 'segmented__btn--active' : ''
                    }`}
                    onClick={() => handleSpeedMode(sp.id)}
                  >
                    {sp.label}
                  </button>
                ))}
              </div>
            </div>

            <TurnScaleSlider id="turn-scale-range" />
          </section>

          {/* Mobile Progressive Disclosure Toggle / Bottom Sheet Header */}
          <div className="bottom-sheet" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div className="bottom-sheet__handle" aria-hidden="true" />
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h2 className="type-subtitle">גימבל, תאורה וראייה</h2>
              <button
                type="button"
                className="btn btn--tertiary btn--icon"
                aria-label={sheetOpen ? 'כווץ פאנל משני' : 'הרחב פאנל משני'}
                onClick={() => setSheetOpen((o) => !o)}
              >
                {sheetOpen ? <ChevronDown size={20} /> : <ChevronUp size={20} />}
              </button>
            </div>

            {/* Gimbal Controls (Always accessible on Desktop; collapsible on small screens) */}
            <div
              style={{
                display: 'flex',
                flexDirection: 'column',
                gap: '14px',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
                  גימבל מצלמה (IJKL)
                </span>
                <bdi className="type-caption" style={{ fontWeight: 600 }}>
                  Pan: {telemetry.gimbal.pan.toFixed(0)}° | Tilt: {telemetry.gimbal.tilt.toFixed(0)}°
                </bdi>
              </div>

              <DirectionalPad
                mode="gimbal"
                disabled={!wsConnected}
                onVector={(dx, dy) => wsClient.nudgeGimbal(dx * TOUCH_GIMBAL_STEP.pan, dy * TOUCH_GIMBAL_STEP.tilt)}
                onCenterOrStop={() => wsClient.centerGimbal()}
              />

              <button
                type="button"
                className="btn btn--secondary btn--full"
                disabled={!wsConnected}
                onClick={() => wsClient.centerGimbal()}
              >
                <Crosshair size={16} strokeWidth={1.75} />
                <span>מרכוז גימבל (0)</span>
              </button>

              {(sheetOpen || typeof window === 'undefined' || window.innerWidth >= 768) && (
                <>
                  <hr
                    style={{
                      border: 'none',
                      borderBlockStart: '1px solid var(--sys-border-subtle)',
                      margin: '2px 0',
                    }}
                  />

                  {/* Lighting Quick Controls */}
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <span className="type-body" style={{ fontWeight: 600 }}>
                      תאורת בסיס
                    </span>
                    <button
                      type="button"
                      className={`btn ${telemetry.lights.base_on ? 'btn--primary' : 'btn--secondary'}`}
                      style={{ minHeight: '38px', padding: '6px 14px' }}
                      disabled={!wsConnected}
                      onClick={() => wsClient.setLights({ base_on: !telemetry.lights.base_on })}
                    >
                      <Lightbulb size={16} strokeWidth={1.75} />
                      <span>{telemetry.lights.base_on ? 'דולקת' : 'כבויה'}</span>
                    </button>
                  </div>

                  <HornControls />

                  <div className="field">
                    <span className="type-caption" style={{ fontWeight: 600, color: 'var(--sys-text-secondary)' }}>
                      זיהוי AI במחשב האישי (YOLO11s)
                    </span>
                    <div className="segmented segmented--full" role="group" aria-label="בחירת מצלמת AI מהירה">
                      {(
                        [
                          { id: 'off', label: 'כבוי' },
                          { id: 'top', label: 'עליונה' },
                          { id: 'bottom', label: 'תחתונה' },
                        ] as Array<{ id: AiCameraSource; label: string }>
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          disabled={!wsConnected}
                          className={`segmented__btn ${
                            aiStatus.ai_camera === opt.id ? 'segmented__btn--active' : ''
                          }`}
                          onClick={() => handleAiCamera(opt.id)}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="field">
                    <label htmlFor="quick-cv-select" className="type-caption" style={{ fontWeight: 600, color: 'var(--sys-text-secondary)' }}>
                      מצב ראייה ממוחשבת מקומי ב-Pi (CV)
                    </label>
                    <select
                      id="quick-cv-select"
                      className="select"
                      value={status.cv_mode}
                      disabled={!wsConnected}
                      onChange={(e) => {
                        const mode = e.target.value as CvMode;
                        wsClient.setCameraSettings({ cv_mode: mode });
                        cameraStore.updateStatus({ ...status, cv_mode: mode });
                      }}
                    >
                      {CV_MODES.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <button
                    type="button"
                    className="btn btn--tertiary btn--full"
                    style={{ justifyContent: 'space-between' }}
                    onClick={() => uiStore.navigate('map')}
                  >
                    <span>עבור למפה ואוטונומיה</span>
                    <ArrowLeft size={17} strokeWidth={1.75} />
                  </button>
                </>
              )}
            </div>
          </div>
        </aside>
      </div>
    </>
  );
};
