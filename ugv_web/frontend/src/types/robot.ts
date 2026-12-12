export type RouteId = 'control' | 'map' | 'cameras' | 'media' | 'system';

export type ThemePreference = 'auto' | 'dark' | 'light';

export type SpeedMode = 'slow' | 'normal' | 'fast';

export type CameraId = 'top' | 'bottom' | 'thermal';

export type AiCameraSource = 'off' | 'top' | 'bottom';

export type HeadLightMode = 'off' | 'auto' | 'on';

export type CvMode =
  | 'none'
  | 'motion'
  | 'face'
  | 'objects'
  | 'color'
  | 'mp_hand'
  | 'mp_face'
  | 'mp_pose'
  | 'auto';

export type DetectionReaction = 'none' | 'capture' | 'record';

export interface BatterySummary {
  voltage: number;
  percent: number;
  level: 'ok' | 'low' | 'critical';
}

export interface TelemetrySnapshot {
  timestamp: number;
  hardware_connected: boolean;
  hardware_mode: 'hardware' | 'simulation';
  serial_port: string;
  battery: BatterySummary;
  sbc: {
    cpu: number;
    ram: number;
    temp: number;
    uptime_sec: number;
  };
  network: {
    rssi: number;
    wifi_mode: string;
    wlan_ip: string | null;
    eth0_ip: string | null;
  };
  motion: {
    speed_mode: SpeedMode;
    cmd_left: number;
    cmd_right: number;
    wheel_left: number;
    wheel_right: number;
    odom_left_m: number;
    odom_right_m: number;
  };
  gimbal: {
    pan: number;
    tilt: number;
  };
  imu: {
    roll: number;
    pitch: number;
    yaw: number;
    gx: number;
    gy: number;
    gz: number;
  };
  lights: {
    base_on: boolean;
    base_pwm: number;
    head_pwm: number;
  };
  storage: {
    photos_count: number;
    photos_size_mb: number;
    videos_count: number;
    videos_size_mb: number;
  };
}

export interface EStopStatus {
  estop_active: boolean;
  reason: string | null;
  timestamp: number | null;
}

export interface CameraInfo {
  id: CameraId;
  name: string;
  connected: boolean;
  future_placeholder: boolean;
  fps: number;
  source: string | null;
  error: string | null;
  auto_restarts?: number;
  stream_url: string | null;
  temps?: {
    min: number | null;
    center: number | null;
    max: number | null;
  };
}

export interface AiStatus {
  ai_camera: AiCameraSource;
  worker_connected: boolean;
  worker_state?: 'disconnected' | 'standby' | 'loading' | 'active';
  worker_device: string | null;
  worker_model: string | null;
  worker_fps: number;
  active_stream: boolean;
  zoom?: number;
  thermal_connected?: boolean;
}

export interface AiDetectionItem {
  bbox: [number, number, number, number];
  class: string;
  class_id: number;
  label_he: string;
  conf: number | null;
  temp_c: number | null;
  temp_max_c?: number | null;
  source: 'rgb' | 'fused' | 'thermal_only' | string;
}

export interface AiHotspotItem {
  bbox: [number, number, number, number];
  temp_c: number;
  temp_max_c: number;
  kind: 'living' | 'fire' | string;
}

export interface AiDetectionsPayload {
  camera: AiCameraSource;
  ts: number;
  frame_w: number;
  frame_h: number;
  fps: number;
  thermal_available: boolean;
  detections: AiDetectionItem[];
  hotspots: AiHotspotItem[];
}

export interface CamerasStatus {
  zoom: 1 | 2 | 4;
  cv_mode: CvMode;
  detection_reaction: DetectionReaction;
  motion_lock: boolean;
  head_light: HeadLightMode;
  recording: {
    active: boolean;
    duration_sec: number;
    filename: string | null;
  };
  cameras: Record<CameraId, CameraInfo>;
  ai?: AiStatus;
}

export interface AutonomyStatus {
  connected: boolean;
  future_placeholder: boolean;
  mode: 'manual' | 'autonomous';
  system_state: string;
  status_label: string;
  notice: string;
  services: Array<{
    id: string;
    name: string;
    status: 'ok' | 'warning' | 'error' | 'unconnected';
    label: string;
  }>;
  pose: { x: number; y: number; yaw_deg: number; valid?: boolean };
  saved_maps: SavedMap[];
  available_missions: Array<{
    id: string;
    name: string;
    description: string;
    default_duration_sec: number;
    enabled: boolean;
  }>;
  active_mission?: string | null;
  /** Live data from ugv_autonomy_node (present when connected) */
  nav?: NavState;
  explore?: ExploreState | null;
  map_info?: MapInfo | null;
  /** Lidar points in the robot frame [x forward, y left] (meters) */
  scan_xy?: Array<[number, number]>;
  voxels?: number;
  active_map?: string | null;
  map_mode?: 'mapping' | 'localization' | 'idle';
  waypoints?: Array<[number, number]>;
  topics?: Record<string, number | null>;
  errors?: string[];
  /** 3D scene served to the browser renderer (scene3d on the robot) */
  scene?: SceneStatus | null;
  layers_version?: string | null;
  /** Nav2 global plan, map frame (thinned) */
  plan_xy?: Array<[number, number]>;
  refine?: { state: 'idle' | 'running' | 'done' | 'failed'; progress: number; map_id: string | null; report: unknown } | null;
  wall_height?: number | null;
}
export interface SceneStatus {
  source: 'live' | 'saved';
  epoch: number;
  version: number;
  triangles: number;
  blocks: number;
  frames: number;
  keyframes: number;
  gate: Record<string, number | null>;
}

export interface SavedMap {
  id: string;
  name: string;
  created_at: string;
  voxels?: number;
  waypoints?: number;
  area_m2?: number | null;
  has_scene?: boolean;
  scene_refined?: boolean;
}

export interface NavState {
  state: 'idle' | 'starting' | 'navigating' | 'succeeded' | 'failed' | 'canceled';
  goal?: [number, number] | null;
  patrol?: boolean;
  loops?: number;
  distance_remaining?: number | null;
  message?: string;
  current_wp?: number | null;
  total_wp?: number;
  exploring?: boolean;
}

export interface ExploreState {
  active: boolean;
  started: number | null;
  deadline: number | null;
  reached: number;
  failed: number;
  frontiers: number | null;
  phase: string;
  saved_as: string | null;
  return_home?: boolean;
}

export interface MapInfo {
  width: number;
  height: number;
  resolution: number;
  origin_x: number;
  origin_y: number;
}

/** Returned in the X-Map-Meta header of /api/autonomy/map2d.png */
export interface Map2dMeta extends MapInfo {
  scale: number;
  img_w: number;
  img_h: number;
}

export interface MediaItem {
  filename: string;
  type: 'photo' | 'video';
  format: string;
  size_mb: number;
  size_kb: number;
  created_at: string;
  url: string;
}

export interface AudioFileItem {
  filename: string;
  source: string;
  deletable: boolean;
  size_kb: number;
}

export interface ToastItem {
  id: string;
  kind: 'success' | 'warning' | 'danger' | 'info';
  message: string;
  actionLabel?: string;
  actionRoute?: RouteId;
}

/** Horn + reverse beep on the robot speaker (backend services/vehicle_sounds.py) */
export interface SoundsStatus {
  available: boolean;
  horn: boolean;
  reversing: boolean;
  reverse_beep: boolean;
}

/** English voice assistant (spec: ugv_ai_worker/VOICE_COMMANDS.md) */
export type VoiceWorkerState = 'off' | 'loading' | 'ready' | 'listening' | 'thinking' | 'speaking' | 'error';

export interface VoiceStatus {
  enabled: boolean;
  mute_robot: boolean;
  mute_browser: boolean;
  worker_connected: boolean;
  state: VoiceWorkerState;
  detail: string;
  last_transcript: string;
  last_reply: string;
  last_ts: number;
  /** Driving by voice (services/voice_drive.py) */
  drive?: VoiceDriveStatus;
}

export interface VoiceDriveStatus {
  active: boolean;
  kind: 'drive' | 'turn' | null;
  direction: 'forward' | 'backward' | 'left' | 'right' | null;
  speed: 'slow' | 'normal' | 'fast';
}

export interface VoiceReply {
  text: string;
  transcript: string;
  ts: number;
  /** WAV audio, only when the operator browser is not muted */
  wav_b64?: string;
}
