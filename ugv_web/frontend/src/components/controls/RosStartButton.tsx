import React, { useEffect, useState } from 'react';
import { Power } from 'lucide-react';
import { apiClient, type RosLaunchStatus } from '../../services/apiClient';
import { uiStore } from '../../stores/uiStore';

/**
 * Starts ROS 2 from the web UI (runs start_ros.sh on the robot). When ROS already runs it restarts it,
 * after a confirmation: the container restart resets SLAM, Nav2 and the live map (an unsaved mapping
 * is auto-saved first).
 */
export const RosStartButton: React.FC<{ rosConnected: boolean; compact?: boolean }> = ({ rosConnected, compact }) => {
  const [st, setSt] = useState<RosLaunchStatus | null>(null);
  const running = st?.state === 'running';

  useEffect(() => {
    let alive = true;
    const poll = async () => {
      try {
        const s = await apiClient.rosLaunchStatus();
        if (alive) setSt(s);
      } catch {
        /* backend unreachable */
      }
    };
    poll();
    const id = window.setInterval(poll, running ? 1500 : 5000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [running]);

  const launch = async () => {
    try {
      const res = await apiClient.startRos();
      uiStore.addToast({ kind: res.ok ? 'info' : 'warning', message: res.message });
      setSt((s) => ({ ...(s ?? { message: '', started_at: null, finished_at: null, log: [] }), state: 'running' }));
    } catch (e) {
      uiStore.addToast({ kind: 'danger', message: e instanceof Error ? e.message : String(e) });
    }
  };

  const onClick = () => {
    if (!rosConnected) {
      launch();
      return;
    }
    uiStore.openConfirm({
      title: 'להפעיל מחדש את ROS 2?',
      description:
        'ההפעלה מחדש עוצרת ניווט וחקירה ומתחילה מיפוי חדש. מיפוי שלא נשמר יישמר אוטומטית קודם. לוקח כ-45 שניות.',
      confirmLabel: 'הפעל מחדש',
      danger: true,
      onConfirm: launch,
    });
  };

  const lastLine = st?.log?.length ? st.log[st.log.length - 1] : '';
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <button
        type="button"
        className={`btn ${rosConnected ? 'btn--secondary' : 'btn--primary'}`}
        style={compact ? { minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' } : undefined}
        disabled={running}
        onClick={onClick}
      >
        <Power size={compact ? 14 : 16} strokeWidth={1.75} />
        <span>{running ? 'מפעיל את ROS 2...' : rosConnected ? 'הפעל מחדש את ROS 2' : 'הפעל ROS 2'}</span>
      </button>
      {running && lastLine && (
        <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', direction: 'ltr', textAlign: 'start' }}>
          <bdi>{lastLine}</bdi>
        </span>
      )}
      {!running && st?.state === 'failed' && (
        <details className="type-caption" style={{ color: 'var(--sys-danger, #f87171)' }}>
          <summary>{st.message}</summary>
          <pre style={{ direction: 'ltr', whiteSpace: 'pre-wrap', fontSize: 11, margin: 0 }}>{st.log.join('\n')}</pre>
        </details>
      )}
    </div>
  );
};
