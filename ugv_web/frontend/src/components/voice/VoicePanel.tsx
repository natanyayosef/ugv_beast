import React from 'react';
import { Loader2, Mic, MicOff, Navigation, Volume2, VolumeX } from 'lucide-react';
import { wsClient } from '../../services/wsClient';
import { uiStore } from '../../stores/uiStore';
import { useVoiceStore } from '../../stores/voiceStore';
import type { VoiceDriveStatus, VoiceWorkerState } from '../../types/robot';

export const VOICE_STATE_LABEL: Record<VoiceWorkerState, string> = {
  off: 'כבוי',
  loading: 'טוען מודלים...',
  ready: 'מוכן',
  listening: 'מקשיב...',
  thinking: 'מעבד...',
  speaking: 'עונה',
  error: 'שגיאה',
};

const BUSY_STATES: VoiceWorkerState[] = ['loading', 'listening', 'thinking', 'speaking'];

const DRIVE_DIRECTION_LABEL: Record<string, string> = {
  forward: 'קדימה',
  backward: 'רוורס',
  left: 'פונה שמאלה',
  right: 'פונה ימינה',
};
const DRIVE_SPEED_LABEL: Record<VoiceDriveStatus['speed'], string> = {
  slow: 'איטי',
  normal: 'רגיל',
  fast: 'מהיר',
};

function voiceDriveLabel(drive: VoiceDriveStatus): string {
  const dir = drive.direction ? DRIVE_DIRECTION_LABEL[drive.direction] : '';
  return drive.kind === 'turn'
    ? `נהיגה קולית: ${dir}`
    : `נהיגה קולית: ${dir} • ${DRIVE_SPEED_LABEL[drive.speed]}`;
}

/** Asks the PC worker to record one utterance; shows the server's refusal as a toast */
export async function startVoiceListen(): Promise<void> {
  const res = await wsClient.voiceListen();
  if (!res.ok) {
    uiStore.addToast({ kind: 'warning', message: res.message || 'העוזר הקולי אינו זמין' });
  }
}

/** Push-to-talk button for the top bar; hidden while the assistant is disabled */
export const VoiceTalkButton: React.FC = () => {
  const voice = useVoiceStore();
  if (!voice.enabled) return null;

  const busy = BUSY_STATES.includes(voice.state);
  const usable = voice.worker_connected && voice.state === 'ready';
  const label = !voice.worker_connected
    ? 'עוזר קולי: שירות ה-AI במחשב לא מחובר'
    : `עוזר קולי (${VOICE_STATE_LABEL[voice.state]}) — לחץ ודבר באנגלית`;

  const listening = voice.worker_connected && voice.state === 'listening';
  const working = voice.worker_connected && (voice.state === 'thinking' || voice.state === 'speaking');
  const drive = voice.drive;

  return (
    <>
      {drive?.active && (
        <span
          className="badge badge--action"
          role="status"
          aria-live="polite"
          title="נהיגה בפקודות קוליות — כל נגיעה בג'ויסטיק או במקשים עוצרת אותה"
        >
          <Navigation size={14} strokeWidth={1.75} />
          <span>{voiceDriveLabel(drive)}</span>
        </span>
      )}
      {listening && (
        <span className="badge badge--danger voice-listening-badge" role="status" aria-live="assertive">
          <span className="voice-rec-dot" aria-hidden="true" />
          <span>
            מקשיב<span className="hide-mobile"> — דבר באנגלית</span>
          </span>
        </span>
      )}
      {working && (
        <span className="badge badge--action hide-mobile" role="status" aria-live="polite">
          <span>{VOICE_STATE_LABEL[voice.state]}</span>
        </span>
      )}
      <button
        type="button"
        className={`btn btn--icon ${listening ? 'btn--voice-listening' : 'btn--secondary'}`}
        aria-label={label}
        title={label}
        disabled={!usable && !busy}
        onClick={() => {
          if (usable) void startVoiceListen();
        }}
      >
        {busy && voice.state !== 'listening' ? (
          <Loader2 size={18} strokeWidth={1.75} className="spin" />
        ) : voice.worker_connected ? (
          <Mic size={18} strokeWidth={1.75} />
        ) : (
          <MicOff size={18} strokeWidth={1.75} />
        )}
      </button>
    </>
  );
};

/** Settings and status card of the English voice assistant */
export const VoicePanel: React.FC = () => {
  const voice = useVoiceStore();
  const usable = voice.enabled && voice.worker_connected && voice.state === 'ready';

  const toggleBtn = (active: boolean) => ({
    className: `btn ${active ? 'btn--primary' : 'btn--secondary'}`,
    style: { minHeight: '38px', fontSize: 'var(--ref-type-caption)' } as React.CSSProperties,
  });

  const stateColor =
    voice.state === 'error'
      ? 'var(--sys-danger)'
      : voice.state === 'ready'
      ? 'var(--sys-success)'
      : 'var(--sys-text-secondary)';

  return (
    <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '14px', alignSelf: 'start' }}>
      <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <Mic size={20} strokeWidth={1.75} color="var(--sys-action)" />
        <span>עוזר קולי (אנגלית)</span>
      </h2>
      <p className="type-caption prose-measure" style={{ color: 'var(--sys-text-secondary)' }}>
        לחיצה על "דבר" מקליטה פקודה אחת ממיקרופון המחשב (למשל <bdi>"drive forward slowly"</bdi>,{' '}
        <bdi>"turn left thirty degrees"</bdi>, <bdi>"speed up"</bdi>, <bdi>"turn on the lights"</bdi>,{' '}
        <bdi>"stop"</bdi>). התשובה מושמעת ברובוט ובדפדפן. בנהיגה קולית הרובוט עוצר לבד מול מכשול בלידר, אחרי 30
        שניות בלי פקודה חדשה, או כשנוגעים בג'ויסטיק או במקשים.
      </p>

      <div className="field">
        <span className="field__label">הפעלה והשמעה</span>
        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
          <button
            type="button"
            {...toggleBtn(voice.enabled)}
            onClick={() => wsClient.setVoiceSettings({ enabled: !voice.enabled })}
          >
            {voice.enabled ? <Mic size={16} strokeWidth={1.75} /> : <MicOff size={16} strokeWidth={1.75} />}
            <span>{voice.enabled ? 'עוזר קולי פעיל' : 'עוזר קולי כבוי'}</span>
          </button>
          <button
            type="button"
            {...toggleBtn(!voice.mute_robot)}
            aria-pressed={voice.mute_robot}
            onClick={() => wsClient.setVoiceSettings({ mute_robot: !voice.mute_robot })}
          >
            {voice.mute_robot ? <VolumeX size={16} strokeWidth={1.75} /> : <Volume2 size={16} strokeWidth={1.75} />}
            <span>{voice.mute_robot ? 'רמקול הרובוט מושתק' : 'השמעה ברובוט'}</span>
          </button>
          <button
            type="button"
            {...toggleBtn(!voice.mute_browser)}
            aria-pressed={voice.mute_browser}
            onClick={() => wsClient.setVoiceSettings({ mute_browser: !voice.mute_browser })}
          >
            {voice.mute_browser ? <VolumeX size={16} strokeWidth={1.75} /> : <Volume2 size={16} strokeWidth={1.75} />}
            <span>{voice.mute_browser ? 'הדפדפן מושתק' : 'השמעה בדפדפן'}</span>
          </button>
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
        <button type="button" className="btn btn--primary" disabled={!usable} onClick={() => void startVoiceListen()}>
          <Mic size={18} strokeWidth={1.75} />
          <span>{voice.state === 'listening' ? 'מקשיב...' : 'דבר'}</span>
        </button>
        <span className="type-caption" style={{ color: stateColor }} aria-live="polite">
          {!voice.enabled
            ? 'העוזר כבוי'
            : !voice.worker_connected
            ? 'שירות ה-AI במחשב לא מחובר'
            : `מצב: ${VOICE_STATE_LABEL[voice.state]}`}
          {voice.detail && voice.state === 'error' ? ` — ${voice.detail}` : ''}
        </span>
      </div>

      {(voice.last_transcript || voice.last_reply) && (
        <div className="type-caption" style={{ display: 'flex', flexDirection: 'column', gap: '4px' }} dir="ltr">
          {voice.last_transcript && (
            <span>
              <strong>You:</strong> {voice.last_transcript}
            </span>
          )}
          {voice.last_reply && (
            <span>
              <strong>Robot:</strong> {voice.last_reply}
            </span>
          )}
        </div>
      )}
    </section>
  );
};
