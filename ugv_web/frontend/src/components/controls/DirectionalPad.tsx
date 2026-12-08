/**
 * Accessible Directional Button Pad (WCAG 2.5.7 drag-free alternative for Driving & Gimbal).
 * Physical directions preserved (Right arrow = physical right turn / pan right).
 */
import React, { useEffect, useRef } from 'react';
import { ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Crosshair, Square } from 'lucide-react';

interface DirectionalPadProps {
  mode: 'drive' | 'gimbal';
  disabled?: boolean;
  onVector: (x: number, y: number) => void;
  onCenterOrStop: () => void;
}

export const DirectionalPad: React.FC<DirectionalPadProps> = ({
  mode,
  disabled = false,
  onVector,
  onCenterOrStop,
}) => {
  const holdTimer = useRef<number | null>(null);

  const clearHold = () => {
    if (holdTimer.current !== null) {
      clearInterval(holdTimer.current);
      holdTimer.current = null;
    }
    if (mode === 'drive') {
      onVector(0, 0);
    }
  };

  // Never leave a gimbal nudge repeating after unmount
  useEffect(() => () => {
    if (holdTimer.current !== null) clearInterval(holdTimer.current);
  }, []);

  const startHold = (x: number, y: number) => {
    if (disabled) return;
    onVector(x, y);
    if (mode === 'gimbal') {
      clearHold();
      holdTimer.current = window.setInterval(() => onVector(x, y), 95);
    }
  };

  const makeProps = (x: number, y: number, ariaLabel: string) => ({
    type: 'button' as const,
    className: 'btn btn--secondary btn--icon',
    disabled,
    'aria-label': ariaLabel,
    onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
      e.currentTarget.setPointerCapture(e.pointerId);
      startHold(x, y);
    },
    onPointerUp: clearHold,
    onPointerCancel: clearHold,
    onLostPointerCapture: clearHold, // mobile: finger slid off / OS gesture took over
    onContextMenu: (e: React.MouseEvent) => e.preventDefault(), // long-press menu would swallow pointerup
    style: { touchAction: 'none' as const },
  });

  return (
    <div className="dpad-grid" role="group" aria-label={mode === 'drive' ? 'כפתורי נהיגה' : 'כפתורי גימבל'}>
      <div />
      <button {...makeProps(0, 1, mode === 'drive' ? 'סע קדימה' : 'הטה מצלמה למעלה')}>
        <ArrowUp size={20} strokeWidth={1.75} />
      </button>
      <div />

      <button {...makeProps(-1, 0, mode === 'drive' ? 'פנה שמאלה' : 'סובב מצלמה שמאלה')}>
        <ArrowLeft size={20} strokeWidth={1.75} />
      </button>
      <button
        type="button"
        className="btn btn--secondary btn--icon"
        disabled={disabled}
        aria-label={mode === 'drive' ? 'עצור תנועה' : 'מרכז גימבל (0)'}
        onClick={onCenterOrStop}
      >
        {mode === 'drive' ? <Square size={18} strokeWidth={1.75} /> : <Crosshair size={18} strokeWidth={1.75} />}
      </button>
      <button {...makeProps(1, 0, mode === 'drive' ? 'פנה ימינה' : 'סובב מצלמה ימינה')}>
        <ArrowRight size={20} strokeWidth={1.75} />
      </button>

      <div />
      <button {...makeProps(0, -1, mode === 'drive' ? 'סע אחורה' : 'הטה מצלמה למטה')}>
        <ArrowDown size={20} strokeWidth={1.75} />
      </button>
      <div />
    </div>
  );
};
