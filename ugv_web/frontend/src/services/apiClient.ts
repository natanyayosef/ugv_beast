import type {
  AiCameraSource,
  AudioFileItem,
  CameraId,
  CamerasStatus,
  CvMode,
  DetectionReaction,
  HeadLightMode,
  MediaItem,
} from '../types/robot';

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: {
      ...(init?.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(init?.headers || {}),
    },
    ...init,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data?.message || `שגיאת תקשורת מול הרובוט (${res.status})`);
  }
  return data as T;
}

export interface RosLaunchStatus {
  state: 'idle' | 'running' | 'done' | 'failed';
  message: string;
  started_at: number | null;
  finished_at: number | null;
  log: string[];
}

export const apiClient = {
  /** Runs ugv_cont/start_ros.sh on the robot (restarts the ROS container, ~45 s) */
  startRos: () => requestJson<{ ok: boolean; message: string }>('/api/system/ros/start', { method: 'POST' }),
  rosLaunchStatus: () => requestJson<RosLaunchStatus>('/api/system/ros/status'),

  /** Mapping / navigation commands, executed by ugv_autonomy_node on the robot */
  autonomyAction: (body: { action: string } & Record<string, unknown>) =>
    requestJson<{ ok: boolean; message: string; id?: string }>('/api/autonomy/action', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  capturePhoto: (camera: CameraId = 'top') =>
    requestJson<{ ok: boolean; filename: string; url: string; message: string }>(
      '/api/cameras/capture',
      { method: 'POST', body: JSON.stringify({ camera }) }
    ),

  toggleRecording: (start: boolean) =>
    requestJson<{ ok: boolean; status: CamerasStatus }>('/api/cameras/record', {
      method: 'POST',
      body: JSON.stringify({ action: start ? 'start' : 'stop' }),
    }),

  updateCameraSettings: (settings: {
    zoom?: 1 | 2 | 4;
    cv_mode?: CvMode;
    detection_reaction?: DetectionReaction;
    motion_lock?: boolean;
    head_light?: HeadLightMode;
    ai_camera?: AiCameraSource;
  }) =>
    requestJson<{ ok: boolean; status: CamerasStatus }>('/api/cameras/settings', {
      method: 'POST',
      body: JSON.stringify(settings),
    }),

  reconnectCamera: (camId: CameraId) =>
    requestJson<{ ok: boolean; connected: boolean; message: string }>(
      `/api/cameras/${camId}/reconnect`,
      { method: 'POST' }
    ),

  getMediaItems: () =>
    requestJson<{ photos: MediaItem[]; videos: MediaItem[] }>('/api/media/items'),

  deleteMediaItem: (type: 'photo' | 'video', filename: string) =>
    requestJson<{ ok: boolean }>(`/api/media/${type}/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    }),

  getAudioFiles: () =>
    requestJson<{
      files: AudioFileItem[];
      status: { audio_available: boolean; volume: number; playing: string | null };
    }>('/api/audio/files'),

  uploadAudio: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return requestJson<{ ok: boolean; files: AudioFileItem[] }>('/api/audio/upload', {
      method: 'POST',
      body: form,
    });
  },

  playAudio: (filename: string) =>
    requestJson<{ ok: boolean; playing: string }>('/api/audio/play', {
      method: 'POST',
      body: JSON.stringify({ filename }),
    }),

  stopAudio: () =>
    requestJson<{ ok: boolean }>('/api/audio/stop', { method: 'POST' }),

  setAudioVolume: (volume: number) =>
    requestJson<{ ok: boolean; volume: number }>('/api/audio/volume', {
      method: 'POST',
      body: JSON.stringify({ volume }),
    }),

  speakTts: (text: string) =>
    requestJson<{ ok: boolean; text: string }>('/api/audio/tts', {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),

  deleteAudio: (filename: string) =>
    requestJson<{ ok: boolean; files: AudioFileItem[] }>(
      `/api/audio/files/${encodeURIComponent(filename)}`,
      { method: 'DELETE' }
    ),

  getSystemStatus: () =>
    requestJson<{
      serial_log: Array<{ time: string; dir: string; text: string }>;
    }>('/api/system/status'),

  reconnectSerial: () =>
    requestJson<{ ok: boolean; hardware_connected: boolean; message: string }>(
      '/api/system/serial/reconnect',
      { method: 'POST' }
    ),

  servoAction: (action: 'release_torque' | 'lock_torque' | 'set_mid' | 'set_pan_id' | 'set_tilt_id') =>
    requestJson<{ ok: boolean; message: string }>('/api/system/servo', {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),

  sendTerminalCommand: (command: string) =>
    requestJson<{
      ok: boolean;
      message: string;
      serial_log: Array<{ time: string; dir: string; text: string }>;
    }>('/api/system/command', {
      method: 'POST',
      body: JSON.stringify({ command }),
    }),

  getConfigYaml: () =>
    requestJson<{ parsed: Record<string, unknown>; raw: string }>('/api/system/config'),

  saveConfigYaml: (raw: string) =>
    requestJson<{ ok: boolean; message: string; raw: string }>('/api/system/config', {
      method: 'PUT',
      body: JSON.stringify({ raw }),
    }),
};
