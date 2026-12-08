import { useSyncExternalStore } from 'react';
import type { CameraId, CamerasStatus } from '../types/robot';

export interface CameraStoreState {
  primaryCamera: CameraId;
  mobileViewMode: CameraId | 'split';
  camerasLayout: 'parallel' | 'single';
  streamNonce: number;
  status: CamerasStatus;
}

const DEFAULT_STATUS: CamerasStatus = {
  zoom: 1,
  cv_mode: 'none',
  detection_reaction: 'none',
  motion_lock: true,
  head_light: 'off',
  recording: { active: false, duration_sec: 0, filename: null },
  cameras: {
    top: {
      id: 'top',
      name: 'מצלמה עליונה',
      connected: true,
      future_placeholder: false,
      fps: 0,
      source: null,
      error: null,
      stream_url: '/api/cameras/top/stream',
    },
    bottom: {
      id: 'bottom',
      name: 'מצלמה תחתונה',
      connected: false,
      future_placeholder: false,
      fps: 0,
      source: null,
      error: null,
      stream_url: '/api/cameras/bottom/stream',
    },
    thermal: {
      id: 'thermal',
      name: 'מצלמה טרמית',
      connected: false,
      future_placeholder: true,
      fps: 0,
      source: null,
      error: 'המצלמה הטרמית אינה מחוברת בגרסה זו (מוכן לחיבור עתידי).',
      stream_url: null,
      temps: { min: null, center: null, max: null },
    },
  },
};

let state: CameraStoreState = {
  primaryCamera: 'top',
  mobileViewMode: 'top',
  camerasLayout: 'parallel',
  streamNonce: 1,
  status: DEFAULT_STATUS,
};

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export const cameraStore = {
  getState: () => state,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  setPrimaryCamera: (cam: CameraId) => {
    state = { ...state, primaryCamera: cam, mobileViewMode: cam };
    emit();
  },
  setMobileViewMode: (mode: CameraId | 'split') => {
    state = {
      ...state,
      mobileViewMode: mode,
      primaryCamera: mode === 'split' ? state.primaryCamera : mode,
    };
    emit();
  },
  setCamerasLayout: (layout: 'parallel' | 'single') => {
    state = { ...state, camerasLayout: layout };
    emit();
  },
  bumpStreamNonce: () => {
    state = { ...state, streamNonce: state.streamNonce + 1 };
    emit();
  },
  updateStatus: (status: CamerasStatus) => {
    state = { ...state, status };
    emit();
  },
};

export function useCameraStore(): CameraStoreState {
  return useSyncExternalStore(cameraStore.subscribe, cameraStore.getState);
}
