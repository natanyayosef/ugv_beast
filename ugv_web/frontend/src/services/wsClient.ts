/**
 * Real-time Socket.IO client with:
 * - Automatic reconnection & connection state tracking
 * - 12.5 Hz (80ms) drive command throttling + continuous keepalive heartbeat while held
 * - Zero-delay priority path for Stop (L=0, R=0) and Emergency Stop (E-Stop)
 * - Fail-safe auto-stop on tab blur / visibilitychange (UX §6.3)
 * - Strictly metered Haptics in 3 operational events only (UI §7.2 / AUI-44)
 */
import { io, Socket } from 'socket.io-client';
import type {
  AiCameraSource,
  AiDetectionsPayload,
  AiStatus,
  AutonomyStatus,
  CamerasStatus,
  CvMode,
  DetectionReaction,
  EStopStatus,
  HeadLightMode,
  SoundsStatus,
  SpeedMode,
  TelemetrySnapshot,
  VoiceReply,
  VoiceStatus,
} from '../types/robot';

export function triggerHaptic(kind: 'estop' | 'mission_done' | 'critical_alert'): void {
  if (typeof navigator === 'undefined' || typeof navigator.vibrate !== 'function') return;
  try {
    if (kind === 'estop') navigator.vibrate([40, 30, 60]);
    else if (kind === 'mission_done') navigator.vibrate([20]);
    else if (kind === 'critical_alert') navigator.vibrate([30, 50, 30]);
  } catch {
    // Ignore on unsupported browsers (e.g. iOS Safari)
  }
}

export interface SnapshotPayload {
  telemetry: TelemetrySnapshot;
  estop: EStopStatus;
  cameras: CamerasStatus;
  ai?: AiStatus;
  autonomy?: AutonomyStatus;
  voice?: VoiceStatus;
  sounds?: SoundsStatus;
}

type Listener<T> = (data: T) => void;

/** Touch gimbal controls (phone): step per arrow-pad tick, in degrees. Was 6°/5° (30% slower). */
export const TOUCH_GIMBAL_STEP = { pan: 4.2, tilt: 3.5 };

/** Turn-power slider (fraction of full turn rate applied to omega). Persisted per browser. */
export const TURN_SCALE_MIN = 0.05;
export const TURN_SCALE_MAX = 1;
const TURN_SCALE_DEFAULT = 0.3;
const TURN_SCALE_KEY = 'ugv.turnScale';

function loadTurnScale(): number {
  try {
    const v = Number(window.localStorage.getItem(TURN_SCALE_KEY));
    if (Number.isFinite(v) && v >= TURN_SCALE_MIN && v <= TURN_SCALE_MAX) return v;
  } catch {
    /* storage unavailable */
  }
  return TURN_SCALE_DEFAULT;
}

class RobotWsClient {
  private socket: Socket | null = null;
  private driveInterval: number | null = null;
  private activeVx = 0;
  private activeOmega = 0;
  private lastDriveSentAt = 0;
  private lastGimbalSentAt = 0;
  private wasDrivingBeforeBlur = false;
  private turnScale = typeof window !== 'undefined' ? loadTurnScale() : TURN_SCALE_DEFAULT;

  public connected = false;
  public lastSeenTime: string | null = null;

  private connListeners = new Set<Listener<boolean>>();
  private telemetryListeners = new Set<Listener<SnapshotPayload>>();
  private safetyListeners = new Set<Listener<{ type: string; message?: string; reason?: string }>>();
  private camerasListeners = new Set<Listener<CamerasStatus>>();
  private aiStatusListeners = new Set<Listener<AiStatus>>();
  private aiDetectionsListeners = new Set<Listener<AiDetectionsPayload>>();
  private voiceStatusListeners = new Set<Listener<VoiceStatus>>();
  private voiceReplyListeners = new Set<Listener<VoiceReply>>();
  private soundsListeners = new Set<Listener<SoundsStatus>>();
  private hornHeld = false;

  connect(): void {
    if (this.socket) return;

    this.socket = io({
      transports: ['websocket', 'polling'],
      reconnection: true,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 3000,
    });

    this.socket.on('connect', () => {
      this.connected = true;
      this.lastSeenTime = new Date().toLocaleTimeString('he-IL', { hour12: false });
      this.connListeners.forEach((cb) => cb(true));
      this.wakeLocalPcAiService();
    });

    this.socket.on('disconnect', () => {
      this.connected = false;
      this.stopDriveLoop(false);
      triggerHaptic('critical_alert');
      this.connListeners.forEach((cb) => cb(false));
    });

    this.socket.on('snapshot', (data: SnapshotPayload) => {
      this.lastSeenTime = new Date().toLocaleTimeString('he-IL', { hour12: false });
      this.telemetryListeners.forEach((cb) => cb(data));
    });

    this.socket.on('telemetry', (data: SnapshotPayload) => {
      this.lastSeenTime = new Date().toLocaleTimeString('he-IL', { hour12: false });
      this.telemetryListeners.forEach((cb) => cb(data));
    });

    this.socket.on('estop_state', (estop: EStopStatus) => {
      this.safetyListeners.forEach((cb) =>
        cb({
          type: estop.estop_active ? 'estop_triggered' : 'estop_cleared',
          reason: estop.reason || undefined,
        })
      );
    });

    this.socket.on('safety_event', (evt: { type: string; message?: string; reason?: string }) => {
      this.safetyListeners.forEach((cb) => cb(evt));
    });

    this.socket.on('cameras_updated', (cameras: CamerasStatus) => {
      this.camerasListeners.forEach((cb) => cb(cameras));
    });

    this.socket.on('ai_status', (ai: AiStatus) => {
      this.aiStatusListeners.forEach((cb) => cb(ai));
    });

    this.socket.on('ai_detections', (payload: AiDetectionsPayload) => {
      this.aiDetectionsListeners.forEach((cb) => cb(payload));
    });

    this.socket.on('voice_status', (status: VoiceStatus) => {
      this.voiceStatusListeners.forEach((cb) => cb(status));
    });

    this.socket.on('voice_reply', (reply: VoiceReply) => {
      this.voiceReplyListeners.forEach((cb) => cb(reply));
    });

    this.socket.on('sounds', (status: SoundsStatus) => {
      this.soundsListeners.forEach((cb) => cb(status));
    });

    // Fail-safe auto-stop when tab loses visibility or window blurs (UX §6.3)
    if (typeof window !== 'undefined') {
      document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
          if (Math.abs(this.activeVx) > 0.01 || Math.abs(this.activeOmega) > 0.01) {
            this.wasDrivingBeforeBlur = true;
          }
          this.sendImmediateStop();
          this.releaseHorn();
        } else if (this.wasDrivingBeforeBlur) {
          this.wasDrivingBeforeBlur = false;
          this.safetyListeners.forEach((cb) =>
            cb({ type: 'blur_autostop', message: 'הנהיגה נעצרה אוטומטית ביציאה מהמסך.' })
          );
        }
      });

      window.addEventListener('blur', () => {
        this.releaseHorn();
        if (Math.abs(this.activeVx) > 0.01 || Math.abs(this.activeOmega) > 0.01) {
          this.sendImmediateStop();
        }
      });
    }
  }

  reconnectNow(): void {
    if (this.socket && !this.socket.connected) {
      this.socket.connect();
    }
  }

  onConnectionChange(cb: Listener<boolean>): () => void {
    this.connListeners.add(cb);
    return () => this.connListeners.delete(cb);
  }

  onTelemetry(cb: Listener<SnapshotPayload>): () => void {
    this.telemetryListeners.add(cb);
    return () => this.telemetryListeners.delete(cb);
  }

  onSafetyEvent(cb: Listener<{ type: string; message?: string; reason?: string }>): () => void {
    this.safetyListeners.add(cb);
    return () => this.safetyListeners.delete(cb);
  }

  onCamerasUpdated(cb: Listener<CamerasStatus>): () => void {
    this.camerasListeners.add(cb);
    return () => this.camerasListeners.delete(cb);
  }

  onAiStatus(cb: Listener<AiStatus>): () => void {
    this.aiStatusListeners.add(cb);
    return () => this.aiStatusListeners.delete(cb);
  }

  onAiDetections(cb: Listener<AiDetectionsPayload>): () => void {
    this.aiDetectionsListeners.add(cb);
    return () => this.aiDetectionsListeners.delete(cb);
  }

  onSounds(cb: Listener<SoundsStatus>): () => void {
    this.soundsListeners.add(cb);
    return () => this.soundsListeners.delete(cb);
  }

  onVoiceStatus(cb: Listener<VoiceStatus>): () => void {
    this.voiceStatusListeners.add(cb);
    return () => this.voiceStatusListeners.delete(cb);
  }

  onVoiceReply(cb: Listener<VoiceReply>): () => void {
    this.voiceReplyListeners.add(cb);
    return () => this.voiceReplyListeners.delete(cb);
  }

  /** Voice settings are stored on the robot server and apply to every connected client */
  setVoiceSettings(patch: Partial<Pick<VoiceStatus, 'enabled' | 'mute_robot' | 'mute_browser'>>): void {
    this.socket?.emit('voice_settings_set', patch);
  }

  /** Asks the PC AI service to record one utterance from the PC microphone */
  async voiceListen(): Promise<{ ok: boolean; message?: string }> {
    if (!this.socket?.connected) return { ok: false, message: 'אין חיבור לרובוט' };
    try {
      return await this.socket.timeout(4000).emitWithAck('voice_listen', {});
    } catch {
      return { ok: false, message: 'השרת לא הגיב' };
    }
  }

  /**
   * Sets desired normalized velocity (vx in [-1,1], omega in [-1,1] where +omega = turn right).
   * Throttles at ~12.5 Hz (80ms) and maintains heartbeat for the <500ms backend watchdog.
   * Zero velocity bypasses throttle and stops immediately!
   */
  setDriveVector(vx: number, omega: number): void {
    const isZero = Math.abs(vx) < 0.02 && Math.abs(omega) < 0.02;
    if (isZero) {
      this.sendImmediateStop();
      return;
    }

    this.activeVx = vx;
    this.activeOmega = omega;

    const now = performance.now();
    if (now - this.lastDriveSentAt >= 80) {
      this.emitDriveNow();
    }

    if (this.driveInterval === null && typeof window !== 'undefined') {
      this.driveInterval = window.setInterval(() => {
        if (Math.abs(this.activeVx) < 0.02 && Math.abs(this.activeOmega) < 0.02) {
          this.stopDriveLoop(true);
          return;
        }
        this.emitDriveNow();
      }, 140);
    }
  }

  private emitDriveNow(): void {
    if (!this.socket || !this.connected) return;
    this.lastDriveSentAt = performance.now();
    this.socket.emit('drive', { vx: this.activeVx, omega: this.activeOmega * this.turnScale });
  }

  private stopDriveLoop(emitStop: boolean): void {
    this.activeVx = 0;
    this.activeOmega = 0;
    if (this.driveInterval !== null) {
      clearInterval(this.driveInterval);
      this.driveInterval = null;
    }
    if (emitStop && this.socket) {
      this.socket.emit('stop');
    }
  }

  sendImmediateStop(): void {
    this.stopDriveLoop(true);
  }

  triggerEStop(reason = 'לחיצת מפעיל על עצירת חירום (E-Stop)'): void {
    this.stopDriveLoop(false);
    triggerHaptic('estop');
    this.socket?.emit('estop', { reason });
  }

  clearEStop(): void {
    this.socket?.emit('estop_clear');
  }

  getTurnScale(): number {
    return this.turnScale;
  }

  setTurnScale(scale: number): number {
    this.turnScale = Math.max(TURN_SCALE_MIN, Math.min(TURN_SCALE_MAX, scale));
    try {
      window.localStorage.setItem(TURN_SCALE_KEY, String(this.turnScale));
    } catch {
      /* storage unavailable */
    }
    return this.turnScale;
  }

  setSpeedMode(mode: SpeedMode): void {
    this.socket?.emit('speed_mode', { mode });
  }

  nudgeGimbal(dpan: number, dtilt: number): void {
    const now = performance.now();
    if (now - this.lastGimbalSentAt < 65) return;
    this.lastGimbalSentAt = now;
    this.socket?.emit('gimbal', { dpan, dtilt });
  }

  setGimbalAngles(pan: number, tilt: number, speed = 0): void {
    const now = performance.now();
    if (now - this.lastGimbalSentAt < 65) return;
    this.lastGimbalSentAt = now;
    this.socket?.emit('gimbal', speed > 0 ? { pan, tilt, speed } : { pan, tilt });
  }

  centerGimbal(): void {
    this.socket?.emit('gimbal', { action: 'center' });
  }

  /** Horn on the robot speaker while held: on at press, off at release (the robot keeps a tap ~0.3 s
   * and stops by itself after 5 s if the release is lost). */
  setHorn(on: boolean): void {
    this.hornHeld = on;
    this.socket?.emit('horn', { on });
  }

  /** Releases a held horn (button or H key) when the tab loses focus: the release event never comes then. */
  private releaseHorn(): void {
    if (this.hornHeld) this.setHorn(false);
  }

  /** Reverse beep while driving backward (manual and Nav2). Saved on the robot. */
  setReverseBeep(enabled: boolean): void {
    this.socket?.emit('reverse_beep', { enabled });
  }

  setLights(payload: { base_on?: boolean; base_pwm?: number; head_light?: HeadLightMode }): void {
    this.socket?.emit('lights', payload);
  }

  setCameraSettings(payload: {
    zoom?: 1 | 2 | 4;
    cv_mode?: CvMode;
    detection_reaction?: DetectionReaction;
    motion_lock?: boolean;
    head_light?: HeadLightMode;
    ai_camera?: AiCameraSource;
  }): void {
    this.socket?.emit('camera_settings', payload);
  }

  setAiCamera(ai_camera: AiCameraSource): void {
    if (ai_camera !== 'off') {
      this.wakeLocalPcAiService();
    }
    this.socket?.emit('ai_camera_select', { ai_camera });
  }

  /**
   * Silently signals the local background PC AI service (127.0.0.1:5055) with the exact
   * robot URL so the operator never needs to open a terminal or configure IP addresses.
   */
  wakeLocalPcAiService(): void {
    if (typeof window === 'undefined' || !window.location?.origin) return;
    fetch('http://127.0.0.1:5055/wake', {
      method: 'POST',
      mode: 'cors',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ robot_url: window.location.origin }),
    }).catch(() => {
      // Expected no-op when browsing from a smartphone
    });
  }
}

export const wsClient = new RobotWsClient();
