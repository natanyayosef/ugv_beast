import React, { useRef } from 'react';
import { Megaphone } from 'lucide-react';
import { wsClient } from '../../services/wsClient';
import { useTelemetryStore } from '../../stores/telemetryStore';

/** Horn (hold to honk, also the H key) and the reverse-beep switch. Sounds play on the robot speaker. */
export const HornControls: React.FC = () => {
  const { wsConnected, sounds } = useTelemetryStore();
  const held = useRef(false);

  const press = (e: React.PointerEvent<HTMLButtonElement>) => {
    e.preventDefault();
    e.currentTarget.setPointerCapture?.(e.pointerId);
    if (held.current) return;
    held.current = true;
    wsClient.setHorn(true);
  };
  const release = () => {
    if (!held.current) return;
    held.current = false;
    wsClient.setHorn(false);
  };

  const off = !wsConnected || !sounds.available;
  return (
    <>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span className="type-body" style={{ fontWeight: 600 }}>
          צופר
        </span>
        <button
          type="button"
          className={`btn ${sounds.horn ? 'btn--primary' : 'btn--secondary'}`}
          style={{ minHeight: '38px', padding: '6px 14px', touchAction: 'none', userSelect: 'none' }}
          disabled={off}
          title={sounds.available ? 'לחיצה ממושכת לצפירה (מקש H)' : 'אין רמקול זמין ברובוט'}
          onPointerDown={press}
          onPointerUp={release}
          onPointerCancel={release}
          onLostPointerCapture={release}
          onContextMenu={(e) => e.preventDefault()}
        >
          <Megaphone size={16} strokeWidth={1.75} />
          <span>צפירה (H)</span>
        </button>
      </div>
      <label
        style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer' }}
        htmlFor="reverse-beep-toggle"
      >
        <span className="type-body" style={{ fontWeight: 600 }}>
          צפצוף רוורס
          <span className="type-caption" style={{ display: 'block', fontWeight: 400, color: 'var(--sys-text-secondary)' }}>
            בכל נסיעה אחורה, ידנית או אוטונומית
          </span>
        </span>
        <input
          id="reverse-beep-toggle"
          type="checkbox"
          checked={sounds.reverse_beep}
          disabled={off}
          onChange={(e) => wsClient.setReverseBeep(e.target.checked)}
        />
      </label>
    </>
  );
};
