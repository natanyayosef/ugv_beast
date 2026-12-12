import { useSyncExternalStore } from 'react';
import type { EStopStatus, SoundsStatus, TelemetrySnapshot } from '../types/robot';

export interface TelemetryState {
  wsConnected: boolean;
  lastSeenTime: string | null;
  telemetry: TelemetrySnapshot;
  estop: EStopStatus;
  sounds: SoundsStatus;
}

const DEFAULT_TELEMETRY: TelemetrySnapshot = {
  timestamp: 0,
  hardware_connected: false,
  hardware_mode: 'simulation',
  serial_port: 'מתחבר...',
  battery: { voltage: 12.1, percent: 83, level: 'ok' },
  sbc: { cpu: 14, ram: 38, temp: 43.0, uptime_sec: 0 },
  network: { rssi: -54, wifi_mode: 'STA', wlan_ip: null, eth0_ip: null },
  motion: {
    speed_mode: 'normal',
    cmd_left: 0,
    cmd_right: 0,
    wheel_left: 0,
    wheel_right: 0,
    odom_left_m: 0,
    odom_right_m: 0,
  },
  gimbal: { pan: 0, tilt: 0 },
  imu: { roll: 0, pitch: 0, yaw: 0, gx: 0, gy: 0, gz: 0 },
  lights: { base_on: false, base_pwm: 0, head_pwm: 0 },
  storage: { photos_count: 0, photos_size_mb: 0, videos_count: 0, videos_size_mb: 0 },
};

let state: TelemetryState = {
  wsConnected: false,
  lastSeenTime: null,
  telemetry: DEFAULT_TELEMETRY,
  estop: { estop_active: false, reason: null, timestamp: null },
  sounds: { available: false, horn: false, reversing: false, reverse_beep: true },
};

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export const telemetryStore = {
  getState: () => state,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  setWsConnected: (wsConnected: boolean, lastSeenTime: string | null) => {
    state = { ...state, wsConnected, lastSeenTime: lastSeenTime ?? state.lastSeenTime };
    emit();
  },
  updateFromServer: (
    telemetry: TelemetrySnapshot,
    estop: EStopStatus,
    lastSeenTime: string | null
  ) => {
    state = {
      ...state,
      wsConnected: true,
      lastSeenTime: lastSeenTime ?? state.lastSeenTime,
      telemetry,
      estop,
    };
    emit();
  },
  setSounds: (sounds: SoundsStatus) => {
    state = { ...state, sounds };
    emit();
  },
  setEStop: (estop: EStopStatus) => {
    state = { ...state, estop };
    emit();
  },
};

export function useTelemetryStore(): TelemetryState {
  return useSyncExternalStore(telemetryStore.subscribe, telemetryStore.getState);
}
