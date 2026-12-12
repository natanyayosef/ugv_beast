import { useSyncExternalStore } from 'react';
import type { VoiceStatus } from '../types/robot';

const DEFAULT_VOICE: VoiceStatus = {
  enabled: false,
  mute_robot: false,
  mute_browser: false,
  worker_connected: false,
  state: 'off',
  detail: '',
  last_transcript: '',
  last_reply: '',
  last_ts: 0,
};

let state: VoiceStatus = DEFAULT_VOICE;
const listeners = new Set<() => void>();

export const voiceStore = {
  getState: (): VoiceStatus => state,
  update(next: Partial<VoiceStatus>): void {
    state = { ...state, ...next };
    listeners.forEach((l) => l());
  },
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};

export function useVoiceStore(): VoiceStatus {
  return useSyncExternalStore(voiceStore.subscribe, voiceStore.getState, voiceStore.getState);
}
