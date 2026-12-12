import React from 'react';
import {
  AlertTriangle,
  Battery,
  BatteryCharging,
  BatteryLow,
  BatteryWarning,
  CheckCircle2,
  Compass,
  Cpu,
  Moon,
  OctagonAlert,
  RotateCcw,
  ShieldCheck,
  Sun,
  SunMoon,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { wsClient } from '../../services/wsClient';
import { useAutonomyStore } from '../../stores/autonomyStore';
import { useTelemetryStore } from '../../stores/telemetryStore';
import { uiStore, useUiStore } from '../../stores/uiStore';
import { VoiceTalkButton } from '../voice/VoicePanel';

export const TopStatusBar: React.FC = () => {
  const { wsConnected, telemetry, estop } = useTelemetryStore();
  const { theme } = useUiStore();
  const { status: autoStatus } = useAutonomyStore();
  const autonomous = autoStatus.mode === 'autonomous';

  const bat = telemetry.battery;
  const BatteryIcon =
    bat.level === 'critical'
      ? BatteryWarning
      : bat.level === 'low'
      ? BatteryLow
      : bat.percent >= 85
      ? BatteryCharging
      : Battery;

  const batColor =
    bat.level === 'critical'
      ? 'var(--sys-danger)'
      : bat.level === 'low'
      ? 'var(--sys-warning)'
      : 'var(--sys-success)';

  const themeLabel = theme === 'dark' ? 'מצב כהה' : theme === 'light' ? 'מצב בהיר' : 'נושא אוטומטי';
  const ThemeIcon = theme === 'dark' ? Moon : theme === 'light' ? Sun : SunMoon;

  const handleEStopClick = () => {
    if (estop.estop_active) {
      wsClient.clearEStop();
      uiStore.addToast({
        kind: 'info',
        message: 'נעילת עצירת החירום שוחררה — ניתן לחזור לנהיגה ידנית.',
      });
    } else {
      wsClient.triggerEStop('לחיצת מפעיל על כפתור עצירת חירום בסרגל העליון');
      uiStore.addToast({
        kind: 'danger',
        message: 'עצירת חירום (E-Stop) הופעלה — המנועים נעצרו מיד.',
      });
    }
  };

  return (
    <header className="top-status-bar" role="banner">
      {/* Start (Right in RTL): System Name + Connection Badge + Mode Badge */}
      <div className="topbar-group">
        <span className="type-subtitle" style={{ fontWeight: 700 }}>
          UGV Beast
        </span>

        {wsConnected ? (
          <span className={`badge ${telemetry.hardware_connected ? 'badge--success' : 'badge--action'}`}>
            <CheckCircle2 size={14} strokeWidth={1.75} />
            <span>
              {telemetry.hardware_connected ? 'מחובר • בקר רובוט' : 'מחובר • סימולציה'}
            </span>
          </span>
        ) : (
          <span className="badge badge--danger">
            <WifiOff size={14} strokeWidth={1.75} />
            <span>מנותק</span>
          </span>
        )}

        {autonomous ? (
          <span className="badge badge--action hide-mobile" title={autoStatus.status_label}>
            <Compass size={14} strokeWidth={1.75} />
            <span>מצב: אוטונומי</span>
          </span>
        ) : (
          <span className="badge badge--neutral hide-mobile" title="השליטה הידנית פעילה">
            <ShieldCheck size={14} strokeWidth={1.75} />
            <span>מצב: ידני</span>
          </span>
        )}
      </div>

      {/* Center: 3 Live Tabular Telemetry Pills (<bdi> isolated) */}
      <div className="topbar-telemetry" aria-label="מדדי רובוט בזמן אמת">
        <div
          className="telemetry-pill"
          style={{
            borderColor: bat.level !== 'ok' ? batColor : undefined,
          }}
          title={`מתח סוללה (${bat.percent}%)`}
        >
          <BatteryIcon size={16} strokeWidth={1.75} color={batColor} />
          <bdi>{bat.voltage.toFixed(1)} V</bdi>
          {bat.level !== 'ok' && (
            <span style={{ color: batColor }}>
              {bat.level === 'critical' ? 'קריטי!' : 'חלשה'}
            </span>
          )}
        </div>

        <div className="telemetry-pill hide-mobile" title={`מצב רשת: ${telemetry.network.wifi_mode}`}>
          <Wifi
            size={15}
            strokeWidth={1.75}
            color={telemetry.network.rssi < -75 ? 'var(--sys-warning)' : 'var(--sys-text-secondary)'}
          />
          <bdi>{telemetry.network.rssi} dBm</bdi>
        </div>

        <div className="telemetry-pill hide-mobile" title={`טמפרטורת מעבד: ${telemetry.sbc.temp}°C`}>
          <Cpu size={15} strokeWidth={1.75} color="var(--sys-text-secondary)" />
          <bdi>CPU {Math.round(telemetry.sbc.cpu)}%</bdi>
        </div>
      </div>

      {/* End (Left in RTL — Spatially isolated per Fitts's Law): Theme Switch + Global E-Stop */}
      <div className="topbar-group">
        <VoiceTalkButton />

        <button
          type="button"
          className="btn btn--secondary btn--icon"
          aria-label={`החלף ערכת נושא (כעת: ${themeLabel})`}
          title={`ערכת נושא: ${themeLabel}`}
          onClick={() => uiStore.cycleTheme()}
        >
          <ThemeIcon size={18} strokeWidth={1.75} />
        </button>

        <button
          type="button"
          aria-keyshortcuts="Space"
          aria-live="assertive"
          className={`btn btn--estop ${estop.estop_active ? 'btn--estop-latched' : ''}`}
          onClick={handleEStopClick}
        >
          {estop.estop_active ? (
            <>
              <RotateCcw size={18} strokeWidth={2} />
              <span>שחרר חירום</span>
            </>
          ) : (
            <>
              <OctagonAlert size={18} strokeWidth={2} />
              <span>עצור חירום</span>
              <span className="hide-mobile" style={{ fontSize: '12px', opacity: 0.9 }}>
                (Space)
              </span>
            </>
          )}
        </button>
      </div>
    </header>
  );
};

export const GlobalAlertBanners: React.FC = () => {
  const { wsConnected, lastSeenTime, telemetry, estop } = useTelemetryStore();
  const { alertPrefs } = useUiStore();

  return (
    <>
      {/* 1. Full Disconnect Sticky Red Banner (UX §6.3) */}
      {!wsConnected && alertPrefs.connection && (
        <div className="alert-banner alert-banner--danger" role="alert" aria-live="assertive">
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <WifiOff size={20} strokeWidth={1.75} />
            <span>
              אבד קשר עם הרובוט — מנסה להתחבר מחדש אוטומטית
              {lastSeenTime ? ` • עדכון אחרון ` : ''}
              {lastSeenTime && <bdi>{lastSeenTime}</bdi>}
            </span>
          </div>
          <button
            type="button"
            className="btn btn--secondary"
            style={{ minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' }}
            onClick={() => wsClient.reconnectNow()}
          >
            התחבר עכשיו
          </button>
        </div>
      )}

      {/* 2. Latched E-Stop Safety Banner */}
      {wsConnected && estop.estop_active && (
        <div className="alert-banner alert-banner--warning" role="alert" aria-live="assertive">
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <OctagonAlert size={20} strokeWidth={1.75} />
            <span>
              נעילת עצירת חירום (E-Stop) פעילה — פקודות הנהיגה חסומות עד לשחרור יזום.
            </span>
          </div>
          <button
            type="button"
            className="btn btn--secondary"
            style={{ minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' }}
            onClick={() => wsClient.clearEStop()}
          >
            שחרר נעילת חירום
          </button>
        </div>
      )}

      {/* 3. Low Battery Specific Numeric Alert (UX §7.2 Micro-copy rule WUX-18) */}
      {wsConnected && telemetry.battery.level !== 'ok' && alertPrefs.battery && (
        <div
          className={`alert-banner ${
            telemetry.battery.level === 'critical' ? 'alert-banner--danger' : 'alert-banner--warning'
          }`}
          role="alert"
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <AlertTriangle size={19} strokeWidth={1.75} />
            <span>
              סוללה {telemetry.battery.level === 'critical' ? 'קריטית' : 'חלשה'} (
              <bdi>{telemetry.battery.voltage.toFixed(1)} V</bdi>) — מומלץ לחבר את הרובוט לטעינה.
            </span>
          </div>
        </div>
      )}
    </>
  );
};
