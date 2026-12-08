import { useSyncExternalStore } from 'react';
import type { AutonomyStatus } from '../types/robot';

export interface AutonomyStoreState {
  status: AutonomyStatus;
  mapZoom: number;
  panX: number;
  panY: number;
  layers: {
    grid: boolean;
    lidar: boolean;
    path: boolean;
  };
  selectedMapMode: 'new_slam' | 'saved_map';
  selectedMissionId: string;
  durationMin: string;
  previewGoal: { x: number; y: number } | null;
  pipMinimized: boolean;
}

const DEFAULT_AUTONOMY: AutonomyStatus = {
  connected: false,
  future_placeholder: true,
  mode: 'manual',
  system_state: 'FUTURE_STANDBY',
  status_label: 'מוכן לחיבור עתידי',
  notice:
    'מצב אוטונומי ומיפוי ROS2/SLAM אינם מחוברים בגרסה זו. כל יכולות הנהיגה הידנית, המצלמות והחיישנים פעילות כרגיל.',
  services: [
    { id: 'ros2', name: 'ליבת ROS 2 Humble', status: 'unconnected', label: 'לא מחובר (עתידי)' },
    { id: 'slam', name: 'מיפוי SLAM Toolbox', status: 'unconnected', label: 'לא מחובר (עתידי)' },
    { id: 'ekf', name: 'היתוך חיישנים EKF', status: 'unconnected', label: 'לא מחובר (עתידי)' },
    { id: 'lidar', name: 'סורק LD19 LiDAR', status: 'unconnected', label: 'לא מחובר (עתידי)' },
  ],
  pose: { x: 0, y: 0, yaw_deg: 0 },
  saved_maps: [],
  available_missions: [
    {
      id: 'nbv_explore',
      name: 'חקירה ומיפוי אוטונומי (NBV)',
      description: 'בחירת יעדי גבול (Frontier) אוטומטית למיפוי חלל לא מוכר והימנעות ממכשולים.',
      default_duration_sec: 300,
      enabled: false,
    },
    {
      id: 'return_origin',
      name: 'חזרה לנקודת מוצא',
      description: 'ניווט בטוח חזרה לנקודת ההתחלה (0, 0) על גבי המפה הפעילה.',
      default_duration_sec: 120,
      enabled: false,
    },
    {
      id: 'goto_goal',
      name: 'ניווט לנקודת יעד על המפה',
      description: 'בחירת יעד בלחיצה על קנבס המפה ותכנון מסלול עוקף מכשולים.',
      default_duration_sec: 180,
      enabled: false,
    },
  ],
};

let state: AutonomyStoreState = {
  status: DEFAULT_AUTONOMY,
  mapZoom: 1,
  panX: 0,
  panY: 0,
  layers: { grid: true, lidar: true, path: true },
  selectedMapMode: 'new_slam',
  selectedMissionId: 'nbv_explore',
  durationMin: '5',
  previewGoal: null,
  pipMinimized: false,
};

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export const autonomyStore = {
  getState: () => state,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  updateStatus: (status: AutonomyStatus) => {
    state = { ...state, status };
    emit();
  },
  setZoom: (zoom: number) => {
    state = { ...state, mapZoom: Math.max(0.5, Math.min(3.0, Number(zoom.toFixed(2)))) };
    emit();
  },
  setPan: (panX: number, panY: number) => {
    state = { ...state, panX, panY };
    emit();
  },
  centerOnRobot: () => {
    state = { ...state, panX: 0, panY: 0, mapZoom: 1 };
    emit();
  },
  toggleLayer: (layer: 'grid' | 'lidar' | 'path') => {
    state = { ...state, layers: { ...state.layers, [layer]: !state.layers[layer] } };
    emit();
  },
  setSelectedMapMode: (selectedMapMode: 'new_slam' | 'saved_map') => {
    state = { ...state, selectedMapMode };
    emit();
  },
  setSelectedMissionId: (selectedMissionId: string) => {
    state = { ...state, selectedMissionId };
    emit();
  },
  setDurationMin: (durationMin: string) => {
    state = { ...state, durationMin };
    emit();
  },
  setPreviewGoal: (previewGoal: { x: number; y: number } | null) => {
    state = { ...state, previewGoal };
    emit();
  },
  setPipMinimized: (pipMinimized: boolean) => {
    state = { ...state, pipMinimized };
    emit();
  },
};

export function useAutonomyStore(): AutonomyStoreState {
  return useSyncExternalStore(autonomyStore.subscribe, autonomyStore.getState);
}
