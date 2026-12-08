/**
 * Mini map for the drive screens: the real SLAM map around the robot, heading up, with the live lidar.
 * Same renderer as the full map page (MapCanvas), so both always look alike.
 */
import React from 'react';
import { useAutonomyStore } from '../../stores/autonomyStore';
import { MapCanvas } from './MapCanvas';

interface SlamMapCanvasProps {
  mini?: boolean;
}

export const SlamMapCanvas: React.FC<SlamMapCanvasProps> = ({ mini = true }) => {
  const { status, previewGoal } = useAutonomyStore();
  return (
    <div style={{ position: 'absolute', inset: 0 }}>
      <MapCanvas enabled={status.connected} mini={mini} previewGoal={previewGoal} showGrid />
      {!status.connected && (
        <span
          className="type-caption"
          style={{ position: 'absolute', insetBlockEnd: 6, insetInlineStart: 8, color: 'var(--sys-text-secondary)' }}
        >
          אין מפה (ROS כבוי)
        </span>
      )}
    </div>
  );
};
