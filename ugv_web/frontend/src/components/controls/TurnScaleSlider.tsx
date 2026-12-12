import React, { useState } from 'react';
import { TURN_SCALE_MAX, TURN_SCALE_MIN, wsClient } from '../../services/wsClient';

/** "עוצמת סיבוב": scales the turn rate of manual driving (joystick, arrows, A/D). Persisted per browser. */
export const TurnScaleSlider: React.FC<{ id: string }> = ({ id }) => {
  const [turnScale, setTurnScale] = useState(() => wsClient.getTurnScale());
  return (
    <div className="field">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <label htmlFor={id} className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
          עוצמת סיבוב
        </label>
        <bdi className="type-body" style={{ fontWeight: 700 }}>
          {Math.round(turnScale * 100)}%
        </bdi>
      </div>
      <input
        id={id}
        type="range"
        min={TURN_SCALE_MIN}
        max={TURN_SCALE_MAX}
        step={0.05}
        value={turnScale}
        onChange={(e) => setTurnScale(wsClient.setTurnScale(Number(e.target.value)))}
        style={{ inlineSize: '100%', accentColor: 'var(--sys-action)' }}
      />
    </div>
  );
};
