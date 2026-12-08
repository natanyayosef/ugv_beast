/**
 * Multi-Touch 2D Virtual Joystick with 1:1 pointer capture tracking.
 * Physical X/Y axes are preserved regardless of RTL layout (+X = right, +Y = up/forward).
 */
import React, { useRef, useState } from 'react';
import { Move } from 'lucide-react';

interface VirtualJoystickProps {
  label: string;
  variant?: 'drive' | 'gimbal';
  hudMode?: boolean;
  disabled?: boolean;
  onMove: (normX: number, normY: number) => void;
  onRelease: () => void;
}

export const VirtualJoystick: React.FC<VirtualJoystickProps> = ({
  label,
  variant = 'drive',
  hudMode = false,
  disabled = false,
  onMove,
  onRelease,
}) => {
  const padRef = useRef<HTMLDivElement | null>(null);
  const activePointerId = useRef<number | null>(null);
  const [offset, setOffset] = useState<{ x: number; y: number }>({ x: 0, y: 0 });

  const updateFromClientCoords = (clientX: number, clientY: number) => {
    const el = padRef.current;
    if (!el || disabled) return;
    const rect = el.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const maxRadius = (rect.width - 56) / 2;

    const dx = clientX - cx;
    const dy = clientY - cy;
    const dist = Math.hypot(dx, dy);
    const clamped = Math.min(maxRadius, dist);
    const angle = Math.atan2(dy, dx);

    const px = clamped * Math.cos(angle);
    const py = clamped * Math.sin(angle);
    setOffset({ x: px, y: py });

    const normX = Number((px / maxRadius).toFixed(3));
    const normY = Number((-py / maxRadius).toFixed(3)); // Screen up (-Y) => robot forward (+Y)
    onMove(normX, normY);
  };

  const handlePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (disabled || activePointerId.current !== null) return;
    activePointerId.current = e.pointerId;
    e.currentTarget.setPointerCapture(e.pointerId);
    updateFromClientCoords(e.clientX, e.clientY);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== e.pointerId) return;
    updateFromClientCoords(e.clientX, e.clientY);
  };

  const handlePointerEnd = (e: React.PointerEvent<HTMLDivElement>) => {
    if (activePointerId.current !== e.pointerId) return;
    activePointerId.current = null;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore if already released
    }
    setOffset({ x: 0, y: 0 });
    onRelease();
  };

  return (
    <div className="joystick-wrap">
      <div
        ref={padRef}
        role="application"
        aria-label={label}
        aria-disabled={disabled}
        className={`joystick-pad ${hudMode ? 'joystick-pad--hud' : ''}`}
        style={{ opacity: disabled ? 0.45 : 1 }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerEnd}
        onPointerCancel={handlePointerEnd}
      >
        <div
          className={`joystick-puck ${variant === 'gimbal' ? 'joystick-puck--neutral' : ''}`}
          style={{
            transform: `translate3d(${offset.x}px, ${offset.y}px, 0)`,
            transition: activePointerId.current === null ? 'transform 120ms ease-out' : 'none',
          }}
        >
          <Move size={22} strokeWidth={1.75} />
        </div>
      </div>
    </div>
  );
};
