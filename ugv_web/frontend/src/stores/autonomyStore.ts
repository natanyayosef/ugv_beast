import { useSyncExternalStore } from 'react';
import type { AutonomyStatus } from '../types/robot';

export type StageView = 'map2d' | 'live3d' | 'full3d' | 'radar';
export type MapTool = 'goal' | 'waypoint' | 'initpose';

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
  /** Which picture fills the main stage */
  stageView: StageView;
  /** What a click on the 2D map does */
  tool: MapTool;
  /** Waypoints being edited (meters, map frame) */
  draftWaypoints: Array<{ x: number; y: number }>;
  /** Full 3D model view parameters (rendered in the browser) */
  full3d: {
    view: 'iso' | 'top';
    az: number;
    /** cut walls / objects at CUT_HEIGHT for a look into the rooms */
    removeCeiling: boolean;
    mapId: string | null;
    nonce: number;
    colorMode: 'rgb' | 'height' | 'clay';
  };
  /** 2D map keeps the robot centred */
  follow: boolean;
  pipCamera: 'bottom' | 'top';
  busy: boolean;
}

const DEFAULT_AUTONOMY: AutonomyStatus = {
  connected: false,
  future_placeholder: false,
  mode: 'manual',
  system_state: 'ROS_OFFLINE',
  status_label: 'מתחבר...',
  notice: '',
  services: [],
  pose: { x: 0, y: 0, yaw_deg: 0, valid: false },
  saved_maps: [],
  available_missions: [],
};

let state: AutonomyStoreState = {
  status: DEFAULT_AUTONOMY,
  mapZoom: 1,
  panX: 0,
  panY: 0,
  layers: { grid: true, lidar: true, path: true },
  selectedMapMode: 'new_slam',
  selectedMissionId: 'goto_goal',
  durationMin: '5',
  previewGoal: null,
  pipMinimized: false,
  stageView: 'map2d',
  tool: 'goal',
  draftWaypoints: [],
  full3d: { view: 'iso', az: 0, removeCeiling: true, mapId: null, nonce: 0, colorMode: 'rgb' },
  follow: false,
  pipCamera: 'bottom',
  busy: false,
};

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
const set = (patch: Partial<AutonomyStoreState>) => {
  state = { ...state, ...patch };
  emit();
};

let waypointsSyncedFor: string | null | undefined;

export const autonomyStore = {
  getState: () => state,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  updateStatus: (status: AutonomyStatus) => {
    const patch: Partial<AutonomyStoreState> = { status };
    // Load the saved waypoints once whenever another map becomes active
    const key = status.connected ? `${status.map_mode}:${status.active_map ?? ''}` : null;
    if (key !== waypointsSyncedFor && status.connected) {
      waypointsSyncedFor = key;
      patch.draftWaypoints = (status.waypoints || []).map(([x, y]) => ({ x, y }));
    }
    set(patch);
  },
  setZoom: (zoom: number) => set({ mapZoom: Math.max(0.5, Math.min(6.0, Number(zoom.toFixed(2)))) }),
  setPan: (panX: number, panY: number) => set({ panX, panY }),
  /** Fit the whole map into the view */
  centerOnRobot: () => set({ panX: 0, panY: 0, mapZoom: 1, follow: false }),
  setFollow: (follow: boolean) => set(follow ? { follow, mapZoom: Math.max(state.mapZoom, 2) } : { follow }),
  toggleLayer: (layer: 'grid' | 'lidar' | 'path') =>
    set({ layers: { ...state.layers, [layer]: !state.layers[layer] } }),
  setSelectedMapMode: (selectedMapMode: 'new_slam' | 'saved_map') => set({ selectedMapMode }),
  setSelectedMissionId: (selectedMissionId: string) => set({ selectedMissionId }),
  setDurationMin: (durationMin: string) => set({ durationMin }),
  setPreviewGoal: (previewGoal: { x: number; y: number } | null) => set({ previewGoal }),
  setPipMinimized: (pipMinimized: boolean) => set({ pipMinimized }),
  setStageView: (stageView: StageView) => set({ stageView }),
  setTool: (tool: MapTool) => set({ tool }),
  addWaypoint: (p: { x: number; y: number }) => set({ draftWaypoints: [...state.draftWaypoints, p] }),
  removeWaypoint: (i: number) => set({ draftWaypoints: state.draftWaypoints.filter((_, k) => k !== i) }),
  clearWaypoints: () => set({ draftWaypoints: [] }),
  setFull3d: (patch: Partial<AutonomyStoreState['full3d']>) =>
    set({ full3d: { ...state.full3d, ...patch, nonce: state.full3d.nonce + 1 } }),
  setPipCamera: (pipCamera: 'bottom' | 'top') => set({ pipCamera }),
  setBusy: (busy: boolean) => set({ busy }),
};

export function useAutonomyStore(): AutonomyStoreState {
  return useSyncExternalStore(autonomyStore.subscribe, autonomyStore.getState);
}
