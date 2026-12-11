/**
 * Mobile Landscape Two-Handed Drive HUD (UI §5.2 & UX §4):
 * - Edge-to-edge live video background
 * - Safe-area inset margins around Dynamic Island / camera notch / home bar
 * - Right Thumb: Driving Joystick (Signal Blue puck) + Photo Capture button
 * - Left Thumb: Gimbal Joystick (Neutral puck) + Lights toggle button
 * - Center Bottom: Compact PiP (Mini-Map or Secondary Camera, tap to swap)
 * - Top HUD Bar (72% dark scrim): Status pill, Exit to Portrait, Accessible D-Pad toggle, E-Stop
 */
import React, { useState } from 'react';
import { Camera, Lightbulb, Minimize2, OctagonAlert, RefreshCw, RotateCcw, SlidersHorizontal } from 'lucide-react';
import { apiClient } from '../../services/apiClient';
import { TOUCH_GIMBAL_STEP, wsClient } from '../../services/wsClient';
import { cameraStore, useCameraStore } from '../../stores/cameraStore';
import { useTelemetryStore } from '../../stores/telemetryStore';
import { uiStore, useUiStore } from '../../stores/uiStore';
import type { CameraId } from '../../types/robot';
import { CameraViewport } from '../cameras/CameraViewport';
import { DirectionalPad } from '../controls/DirectionalPad';
import { VirtualJoystick } from '../controls/VirtualJoystick';
import { useGimbalRateControl } from '../controls/useGimbalRateControl';
import { SlamMapCanvas } from '../map/SlamMapCanvas';

interface DriveHudOverlayProps {
  onExitHud: () => void;
}

export const DriveHudOverlay: React.FC<DriveHudOverlayProps> = ({ onExitHud }) => {
  const { primaryCamera, status } = useCameraStore();
  const { wsConnected, telemetry, estop } = useTelemetryStore();
  const { controlInputMode } = useUiStore();
  const [pipMode, setPipMode] = useState<'map' | 'bottom'>('map');
  const [restartingCam, setRestartingCam] = useState(false);
  const gimbalStick = useGimbalRateControl();

  const driveDisabled = !wsConnected || estop.estop_active;

  const handleQuickCapture = async () => {
    try {
      const cam = primaryCamera === 'bottom' ? 'bottom' : 'top';
      await apiClient.capturePhoto(cam);
      uiStore.addToast({ kind: 'success', message: 'התמונה נשמרה בגלריה' });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בצילום',
      });
    }
  };

  const handleRestartCamera = async () => {
    if (primaryCamera === 'thermal' && !status.cameras.thermal.connected) return;
    setRestartingCam(true);
    try {
      const res = await apiClient.reconnectCamera(primaryCamera);
      cameraStore.bumpStreamNonce();
      uiStore.addToast({ kind: res.connected ? 'success' : 'warning', message: res.message });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'הפעלת המצלמה מחדש נכשלה.',
      });
    } finally {
      setRestartingCam(false);
    }
  };

  const handleToggleBaseLight = () => {
    wsClient.setLights({ base_on: !telemetry.lights.base_on });
  };

  return (
    <div className="drive-hud-fullscreen" role="region" aria-label="ממשק נהיגה במסך מלא (Drive HUD)">
      {/* Fullscreen Video Layer */}
      <div className="drive-hud__video-bg">
        <CameraViewport cameraId={primaryCamera} showHud={false} />
      </div>

      {/* Top Scrimmed HUD Bar */}
      <div className="drive-hud__topbar">
        {/* Right in RTL: Status Pill + Quick Camera Switcher */}
        <div className="drive-hud__bar-pill">
          <bdi>{telemetry.battery.voltage.toFixed(1)} V</bdi>
          <span aria-hidden="true">|</span>
          <bdi>{telemetry.network.rssi} dBm</bdi>
          <span aria-hidden="true">|</span>
          <select
            aria-label="בחירת מצלמה ב-HUD"
            value={primaryCamera}
            onChange={(e) => cameraStore.setPrimaryCamera(e.target.value as CameraId)}
            style={{
              background: 'transparent',
              color: '#EEF2F7',
              border: 'none',
              fontFamily: 'inherit',
              fontWeight: 700,
              cursor: 'pointer',
            }}
          >
            <option value="top" style={{ color: '#0F172A' }}>עליונה</option>
            <option value="bottom" style={{ color: '#0F172A' }}>תחתונה</option>
            <option value="thermal" style={{ color: '#0F172A' }}>
              {status.cameras.thermal.connected ? 'טרמית' : 'טרמית (מוכן)'}
            </option>
          </select>
          {(primaryCamera !== 'thermal' || status.cameras.thermal.connected) && (
            <button
              type="button"
              className="drive-hud__icon-btn"
              title="הפעל מחדש את המצלמה"
              aria-label="הפעל מחדש את המצלמה"
              disabled={restartingCam}
              onClick={handleRestartCamera}
            >
              <RefreshCw
                size={18}
                strokeWidth={1.75}
                className={restartingCam ? 'camera-restart-btn__icon--spin' : undefined}
              />
            </button>
          )}
        </div>

        {/* Center: Exit HUD + WCAG 2.5.7 Input Mode Switch */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <button
            type="button"
            className="btn btn--secondary"
            style={{
              minHeight: '44px',
              background: 'rgba(11, 15, 23, 0.78)',
              color: '#EEF2F7',
              borderColor: 'rgba(255,255,255,0.28)',
              fontSize: 'var(--ref-type-caption)',
            }}
            onClick={() =>
              uiStore.setControlInputMode(controlInputMode === 'joystick' ? 'buttons' : 'joystick')
            }
          >
            <SlidersHorizontal size={16} strokeWidth={1.75} />
            <span>{controlInputMode === 'joystick' ? 'מצב חצים' : "ג'ויסטיק"}</span>
          </button>

          <button
            type="button"
            className="btn btn--secondary"
            style={{
              minHeight: '44px',
              background: 'rgba(11, 15, 23, 0.78)',
              color: '#EEF2F7',
              borderColor: 'rgba(255,255,255,0.28)',
              fontSize: 'var(--ref-type-caption)',
            }}
            onClick={() => {
              wsClient.sendImmediateStop();
              onExitHud();
            }}
          >
            <Minimize2 size={16} strokeWidth={1.75} />
            <span>יציאה לפורטרט</span>
          </button>
        </div>

        {/* Left in RTL: Spatially isolated E-Stop */}
        <button
          type="button"
          className={`btn btn--estop ${estop.estop_active ? 'btn--estop-latched' : ''}`}
          style={{ minInlineSize: '116px', minHeight: '48px' }}
          onClick={() => {
            if (estop.estop_active) wsClient.clearEStop();
            else wsClient.triggerEStop('עצירת חירום ממסך Drive HUD');
          }}
        >
          {estop.estop_active ? (
            <>
              <RotateCcw size={18} strokeWidth={2} />
              <span>שחרר</span>
            </>
          ) : (
            <>
              <OctagonAlert size={18} strokeWidth={2} />
              <span>עצור (E-Stop)</span>
            </>
          )}
        </button>
      </div>

      {/* Bottom Two-Thumb Multi-Touch Zone (Physical Left = Gimbal, Physical Right = Driving) */}
      <div className="drive-hud__thumbs">
        {/* Left Thumb: Gimbal + Lights */}
        <div className="drive-hud__thumb-col">
          <button
            type="button"
            className="btn btn--secondary btn--icon"
            aria-label="הדלק/כבה תאורת בסיס"
            style={{
              minInlineSize: '48px',
              minHeight: '48px',
              background: telemetry.lights.base_on ? 'var(--sys-action)' : 'rgba(11, 15, 23, 0.75)',
              color: telemetry.lights.base_on ? '#06131F' : '#EEF2F7',
            }}
            onClick={handleToggleBaseLight}
          >
            <Lightbulb size={20} strokeWidth={1.75} />
          </button>

          {controlInputMode === 'joystick' ? (
            <VirtualJoystick
              label="ג'ויסטיק גימבל מצלמה"
              variant="gimbal"
              hudMode
              disabled={!wsConnected}
              onMove={gimbalStick.onMove}
              onRelease={gimbalStick.onRelease}
            />
          ) : (
            <DirectionalPad
              mode="gimbal"
              disabled={!wsConnected}
              onVector={(dx, dy) => wsClient.nudgeGimbal(dx * TOUCH_GIMBAL_STEP.pan, dy * TOUCH_GIMBAL_STEP.tilt)}
              onCenterOrStop={() => wsClient.centerGimbal()}
            />
          )}
          <span className="drive-hud__bar-pill" style={{ fontSize: '12px' }}>
            גימבל • <bdi>{telemetry.gimbal.pan.toFixed(0)}°/{telemetry.gimbal.tilt.toFixed(0)}°</bdi>
          </span>
        </div>

        {/* Center Bottom: Compact Mini-PiP (tap to toggle Map vs Secondary Camera) */}
        <div
          className="drive-hud__pip"
          role="button"
          tabIndex={0}
          aria-label="חלון משני — הקש להחלפה בין מפה למצלמה תחתונה"
          onClick={() => setPipMode((m) => (m === 'map' ? 'bottom' : 'map'))}
          onKeyDown={(e) => {
            if (e.key === 'Enter') setPipMode((m) => (m === 'map' ? 'bottom' : 'map'));
          }}
        >
          {pipMode === 'map' ? (
            <SlamMapCanvas mini />
          ) : (
            <CameraViewport cameraId="bottom" showHud={false} lowQuality compact />
          )}
        </div>

        {/* Right Thumb: Driving + Capture */}
        <div className="drive-hud__thumb-col">
          <button
            type="button"
            className="btn btn--secondary btn--icon"
            aria-label="צלם תמונה"
            style={{
              minInlineSize: '48px',
              minHeight: '48px',
              background: 'rgba(11, 15, 23, 0.75)',
              color: '#EEF2F7',
            }}
            onClick={handleQuickCapture}
          >
            <Camera size={20} strokeWidth={1.75} />
          </button>

          {controlInputMode === 'joystick' ? (
            <VirtualJoystick
              label="ג'ויסטיק נהיגת רובוט"
              variant="drive"
              hudMode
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
          <span className="drive-hud__bar-pill" style={{ fontSize: '12px' }}>
            נהיגה
          </span>
        </div>
      </div>
    </div>
  );
};
