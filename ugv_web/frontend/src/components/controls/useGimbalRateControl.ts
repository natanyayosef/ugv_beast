/**
 * Rate control for the touch gimbal joystick.
 * Joystick deflection sets the camera's turning SPEED (not its absolute angle): the camera turns
 * only while the stick is held off-center, proportionally to how far it is pulled, and stops on release.
 * (Absolute mapping made a light touch jump the camera tens of degrees at full servo speed.)
 */
import { useCallback, useEffect, useRef } from 'react';
import { wsClient } from '../../services/wsClient';

/** Max turning rate at full deflection, degrees per second. */
export const GIMBAL_MAX_RATE = { pan: 60, tilt: 40 };
const DEADZONE = 0.15;
const TICK_MS = 80; // must stay above wsClient's 65 ms gimbal throttle so no step is dropped

/** Deadzone + quadratic curve: small pulls give fine, slow movement. */
const shape = (v: number): number => {
  const a = Math.abs(v);
  if (a < DEADZONE) return 0;
  const t = (a - DEADZONE) / (1 - DEADZONE);
  return Math.sign(v) * t * t;
};

export function useGimbalRateControl() {
  const vector = useRef({ x: 0, y: 0 });
  const timer = useRef<number | null>(null);
  const lastTick = useRef(0);

  const stop = useCallback(() => {
    vector.current = { x: 0, y: 0 };
    if (timer.current !== null) {
      clearInterval(timer.current);
      timer.current = null;
    }
  }, []);

  const onMove = useCallback((nx: number, ny: number) => {
    vector.current = { x: nx, y: ny };
    if (timer.current !== null) return;
    lastTick.current = performance.now();
    timer.current = window.setInterval(() => {
      const now = performance.now();
      const dt = Math.min(0.25, (now - lastTick.current) / 1000);
      lastTick.current = now;
      const dpan = shape(vector.current.x) * GIMBAL_MAX_RATE.pan * dt;
      const dtilt = shape(vector.current.y) * GIMBAL_MAX_RATE.tilt * dt;
      if (dpan !== 0 || dtilt !== 0) {
        wsClient.nudgeGimbal(Number(dpan.toFixed(2)), Number(dtilt.toFixed(2)));
      }
    }, TICK_MS);
  }, []);

  useEffect(() => stop, [stop]); // never leave the camera turning after unmount

  return { onMove, onRelease: stop };
}
