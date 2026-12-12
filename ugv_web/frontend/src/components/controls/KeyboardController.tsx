/**
 * Global Desktop Keyboard Controller (UX §3 / WUX-33..35):
 * - W/A/S/D or Arrow keys: Continuous differential driving (supports diagonals e.g. W+D), instant stop on release
 * - I/J/K/L + 0: Gimbal Pan/Tilt & Center
 * - Space: Immediate Global E-Stop anywhere outside text inputs
 * - 1 / 2 / 3: Select primary camera (Top / Bottom / Thermal)
 * - C: Capture photo with instant Toast
 * - R: Toggle video recording
 * - H (hold): Horn on the robot speaker
 */
import React, { useEffect, useRef } from 'react';
import { apiClient } from '../../services/apiClient';
import { wsClient } from '../../services/wsClient';
import { cameraStore } from '../../stores/cameraStore';
import { telemetryStore } from '../../stores/telemetryStore';
import { uiStore } from '../../stores/uiStore';

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName.toLowerCase();
  return tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
}

export const KeyboardController: React.FC = () => {
  const driveKeys = useRef<Set<string>>(new Set());

  useEffect(() => {
    const recomputeDrive = () => {
      const keys = driveKeys.current;
      let vx = 0;
      let omega = 0;
      if (keys.has('KeyW') || keys.has('ArrowUp')) vx += 1;
      if (keys.has('KeyS') || keys.has('ArrowDown')) vx -= 1;
      if (keys.has('KeyD') || keys.has('ArrowRight')) omega += 1; // Physical right turn
      if (keys.has('KeyA') || keys.has('ArrowLeft')) omega -= 1;  // Physical left turn

      if (vx === 0 && omega === 0) {
        wsClient.sendImmediateStop();
      } else if (!telemetryStore.getState().estop.estop_active) {
        wsClient.setDriveVector(vx, omega);
      }
    };

    const onKeyDown = async (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (isEditableElement(e.target)) return;

      // Global E-Stop on Spacebar
      if (e.code === 'Space') {
        e.preventDefault();
        driveKeys.current.clear();
        wsClient.triggerEStop('הופעלה עצירת חירום במקש Space');
        uiStore.addToast({
          kind: 'danger',
          message: 'עצירת חירום (E-Stop) הופעלה — כל התנועה נעצרה.',
        });
        return;
      }

      // Driving keys
      if (
        e.code === 'KeyW' ||
        e.code === 'KeyA' ||
        e.code === 'KeyS' ||
        e.code === 'KeyD' ||
        e.code === 'ArrowUp' ||
        e.code === 'ArrowDown' ||
        e.code === 'ArrowLeft' ||
        e.code === 'ArrowRight'
      ) {
        e.preventDefault();
        uiStore.setKeyPressed(e.code, true);
        if (!driveKeys.current.has(e.code)) {
          driveKeys.current.add(e.code);
          recomputeDrive();
        }
        return;
      }

      // Gimbal keys: I/J/K/L and 0
      if (e.code === 'KeyI') {
        e.preventDefault();
        uiStore.setKeyPressed(e.code, true);
        wsClient.nudgeGimbal(0, 5);
        return;
      }
      if (e.code === 'KeyK') {
        e.preventDefault();
        uiStore.setKeyPressed(e.code, true);
        wsClient.nudgeGimbal(0, -5);
        return;
      }
      if (e.code === 'KeyJ') {
        e.preventDefault();
        uiStore.setKeyPressed(e.code, true);
        wsClient.nudgeGimbal(-6, 0);
        return;
      }
      if (e.code === 'KeyL') {
        e.preventDefault();
        uiStore.setKeyPressed(e.code, true);
        wsClient.nudgeGimbal(6, 0);
        return;
      }
      if (e.code === 'Digit0' || e.code === 'Numpad0') {
        e.preventDefault();
        wsClient.centerGimbal();
        return;
      }

      // Horn: H held = honk (key repeat ignored, released on keyup)
      if (e.code === 'KeyH') {
        e.preventDefault();
        if (!e.repeat) {
          uiStore.setKeyPressed(e.code, true);
          wsClient.setHorn(true);
        }
        return;
      }

      if (e.repeat) return;

      // Primary camera switching: 1 / 2 / 3
      if (e.code === 'Digit1') {
        cameraStore.setPrimaryCamera('top');
        return;
      }
      if (e.code === 'Digit2') {
        cameraStore.setPrimaryCamera('bottom');
        return;
      }
      if (e.code === 'Digit3') {
        cameraStore.setPrimaryCamera('thermal');
        return;
      }

      // Capture photo: C
      if (e.code === 'KeyC') {
        try {
          const cam = cameraStore.getState().primaryCamera === 'bottom' ? 'bottom' : 'top';
          await apiClient.capturePhoto(cam);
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
        return;
      }

      // Toggle video recording: R
      if (e.code === 'KeyR') {
        try {
          const isRec = cameraStore.getState().status.recording.active;
          const res = await apiClient.toggleRecording(!isRec);
          cameraStore.updateStatus(res.status);
          uiStore.addToast({
            kind: 'info',
            message: !isRec ? 'הקלטת וידאו החלה' : 'ההקלטה נשמרה בגלריה',
            actionLabel: !isRec ? undefined : 'פתח בגלריה',
            actionRoute: !isRec ? undefined : 'media',
          });
        } catch (err) {
          uiStore.addToast({
            kind: 'warning',
            message: err instanceof Error ? err.message : 'שגיאה בהקלטת וידאו',
          });
        }
      }
    };

    const onKeyUp = (e: KeyboardEvent) => {
      uiStore.setKeyPressed(e.code, false);
      if (e.code === 'KeyH') wsClient.setHorn(false);
      if (driveKeys.current.has(e.code)) {
        driveKeys.current.delete(e.code);
        recomputeDrive();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
    };
  }, []);

  return null;
};
