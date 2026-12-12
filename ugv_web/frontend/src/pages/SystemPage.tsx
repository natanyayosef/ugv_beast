import { RosStartButton } from '../components/controls/RosStartButton';
import React, { useEffect, useState } from 'react';
import {
  Activity,
  Battery,
  CheckCircle2,
  ChevronDown,
  Cpu,
  FileCode,
  HardDrive,
  Keyboard,
  RefreshCw,
  Save,
  Send,
  Settings,
  Terminal,
  Thermometer,
  Wifi,
  Wrench,
} from 'lucide-react';
import { apiClient } from '../services/apiClient';
import { useAutonomyStore } from '../stores/autonomyStore';
import { useCameraStore } from '../stores/cameraStore';
import { useTelemetryStore } from '../stores/telemetryStore';
import { uiStore, useUiStore } from '../stores/uiStore';
import type { ThemePreference } from '../types/robot';

export const SystemPage: React.FC = () => {
  const { telemetry, wsConnected } = useTelemetryStore();
  const { status: camStatus } = useCameraStore();
  const { status: autoStatus } = useAutonomyStore();
  const { theme, alertPrefs } = useUiStore();

  const [cmdInput, setCmdInput] = useState('{"T": 1, "L": 0, "R": 0}');
  const [serialLog, setSerialLog] = useState<Array<{ time: string; dir: string; text: string }>>([]);
  const [yamlRaw, setYamlRaw] = useState('');
  const [savingYaml, setSavingYaml] = useState(false);

  useEffect(() => {
    apiClient
      .getSystemStatus()
      .then((res) => setSerialLog(res.serial_log || []))
      .catch(() => {});
    apiClient
      .getConfigYaml()
      .then((res) => setYamlRaw(res.raw))
      .catch(() => {});
  }, []);

  const handleReconnectSerial = async () => {
    try {
      const res = await apiClient.reconnectSerial();
      uiStore.addToast({
        kind: res.ok ? 'success' : 'info',
        message: res.message,
      });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בבדיקת חיבור סריאלי',
      });
    }
  };

  const handleServoAction = (
    action: 'release_torque' | 'lock_torque' | 'set_mid' | 'set_pan_id' | 'set_tilt_id',
    title: string,
    description: string
  ) => {
    uiStore.openConfirm({
      title,
      description,
      confirmLabel: title,
      cancelLabel: 'ביטול',
      danger: action !== 'lock_torque',
      onConfirm: async () => {
        const res = await apiClient.servoAction(action);
        uiStore.addToast({ kind: 'success', message: res.message });
      },
    });
  };

  const handleSendCommand = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cmdInput.trim()) return;
    try {
      const res = await apiClient.sendTerminalCommand(cmdInput);
      setSerialLog(res.serial_log || []);
      uiStore.addToast({ kind: 'success', message: res.message });
    } catch (err) {
      uiStore.addToast({
        kind: 'warning',
        message: err instanceof Error ? err.message : 'שגיאה בשליחת פקודה',
      });
    }
  };

  const handleSaveConfig = async () => {
    setSavingYaml(true);
    try {
      const res = await apiClient.saveConfigYaml(yamlRaw);
      setYamlRaw(res.raw);
      uiStore.addToast({ kind: 'success', message: res.message });
    } catch (err) {
      uiStore.addToast({
        kind: 'danger',
        message: err instanceof Error ? err.message : 'שגיאה בשמירת config.yaml',
      });
    } finally {
      setSavingYaml(false);
    }
  };

  const batColor =
    telemetry.battery.level === 'critical'
      ? 'var(--sys-danger)'
      : telemetry.battery.level === 'low'
      ? 'var(--sys-warning)'
      : 'var(--sys-success)';

  const tempPercent = Math.min(100, Math.max(0, Math.round((telemetry.sbc.temp / 85) * 100)));

  return (
    <>
      <div className="section-header">
        <div>
          <h1 className="type-title">מערכת, חיישנים ואבחון</h1>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
            מדדי Raspberry Pi, סוללה, IMU, תקינות שירותים ותחזוקה מתקדמת
          </p>
        </div>
      </div>

      {/* ROW 1: 4 Hero KPI Cards (Single 32px tabular hero metric + 0..100% bar — AUI-50..53) */}
      <div className="kpi-grid">
        <article className="card" aria-label={`סוללת הרובוט ${telemetry.battery.voltage.toFixed(1)} וולט`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
              מתח סוללה
            </span>
            <Battery size={20} strokeWidth={1.75} color={batColor} />
          </div>
          <p className="type-display" style={{ marginBlock: '8px 4px' }}>
            <bdi>{telemetry.battery.voltage.toFixed(1)} V</bdi>
          </p>
          <div className="meter-track" aria-hidden="true">
            <div
              className="meter-fill"
              style={{ inlineSize: `${telemetry.battery.percent}%`, background: batColor }}
            />
          </div>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)', marginBlockStart: '6px' }}>
            קיבולת משוערת: <bdi>{telemetry.battery.percent}%</bdi>
          </p>
        </article>

        <article className="card" aria-label={`עומס מעבד ${Math.round(telemetry.sbc.cpu)} אחוז`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
              עומס מעבד (CPU)
            </span>
            <Cpu size={20} strokeWidth={1.75} color="var(--sys-action)" />
          </div>
          <p className="type-display" style={{ marginBlock: '8px 4px' }}>
            <bdi>{Math.round(telemetry.sbc.cpu)}%</bdi>
          </p>
          <div className="meter-track" aria-hidden="true">
            <div
              className="meter-fill"
              style={{
                inlineSize: `${Math.min(100, telemetry.sbc.cpu)}%`,
                background: telemetry.sbc.cpu > 85 ? 'var(--sys-warning)' : 'var(--sys-action)',
              }}
            />
          </div>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)', marginBlockStart: '6px' }}>
            טווח <bdi>0%–100%</bdi> • SBC
          </p>
        </article>

        <article className="card" aria-label={`שימוש בזיכרון ${Math.round(telemetry.sbc.ram)} אחוז`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
              זיכרון (RAM)
            </span>
            <HardDrive size={20} strokeWidth={1.75} color="var(--sys-action)" />
          </div>
          <p className="type-display" style={{ marginBlock: '8px 4px' }}>
            <bdi>{Math.round(telemetry.sbc.ram)}%</bdi>
          </p>
          <div className="meter-track" aria-hidden="true">
            <div
              className="meter-fill"
              style={{
                inlineSize: `${Math.min(100, telemetry.sbc.ram)}%`,
                background: 'var(--sys-action)',
              }}
            />
          </div>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)', marginBlockStart: '6px' }}>
            מדיה שמורה:{' '}
            <bdi>
              {(telemetry.storage.photos_size_mb + telemetry.storage.videos_size_mb).toFixed(1)} MB
            </bdi>
          </p>
        </article>

        <article className="card" aria-label={`טמפרטורת מעבד ${telemetry.sbc.temp.toFixed(1)} מעלות`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
              טמפרטורת SBC
            </span>
            <Thermometer
              size={20}
              strokeWidth={1.75}
              color={telemetry.sbc.temp >= 75 ? 'var(--sys-warning)' : 'var(--sys-success)'}
            />
          </div>
          <p className="type-display" style={{ marginBlock: '8px 4px' }}>
            <bdi>{telemetry.sbc.temp.toFixed(1)}°C</bdi>
          </p>
          <div className="meter-track" aria-hidden="true">
            <div
              className="meter-fill"
              style={{
                inlineSize: `${tempPercent}%`,
                background: telemetry.sbc.temp >= 75 ? 'var(--sys-warning)' : 'var(--sys-success)',
              }}
            />
          </div>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)', marginBlockStart: '6px' }}>
            סף התראה תרמי: <bdi>75°C</bdi>
          </p>
        </article>
      </div>

      {/* ROW 2: Services Health + IMU/Network/Theme */}
      <div className="two-col-grid">
        {/* Core & Future Services Card */}
        <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Activity size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>תקינות בקרים ושירותים</span>
            </h2>
            <button
              type="button"
              className="btn btn--secondary"
              style={{ minHeight: '36px', padding: '4px 12px', fontSize: 'var(--ref-type-caption)' }}
              onClick={handleReconnectSerial}
            >
              <RefreshCw size={14} strokeWidth={1.75} />
              <span>בדוק חיבור סריאלי</span>
            </button>
          </div>
          <RosStartButton rosConnected={!!autoStatus.connected} compact />

          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div className="card card--compact card--elevated" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <p className="type-body" style={{ fontWeight: 600 }}>בקר תנועה סריאלי (ESP32)</p>
                <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                  פורט: <bdi>{telemetry.serial_port}</bdi>
                </p>
              </div>
              <span className={`badge ${telemetry.hardware_connected ? 'badge--success' : 'badge--action'}`}>
                <CheckCircle2 size={14} />
                <span>{telemetry.hardware_connected ? 'מחובר לחומרה' : 'מצב סימולציה'}</span>
              </span>
            </div>

            <div className="card card--compact card--elevated" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>מצלמה עליונה (ראשית + CV)</span>
              <span className={`badge ${camStatus.cameras.top.connected ? 'badge--success' : 'badge--warning'}`}>
                {camStatus.cameras.top.connected ? 'פעילה' : 'מנותקת'}
              </span>
            </div>

            <div className="card card--compact card--elevated" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>מצלמה תחתונה</span>
              <span className={`badge ${camStatus.cameras.bottom.connected ? 'badge--success' : 'badge--neutral'}`}>
                {camStatus.cameras.bottom.connected ? 'פעילה' : 'לא מחוברת'}
              </span>
            </div>

            <div className="card card--compact card--elevated" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <span>מצלמה טרמית</span>
              <span className="badge badge--neutral">לא מחובר (עתידי)</span>
            </div>

            {autoStatus.services.map((srv) => (
              <div
                key={srv.id}
                className="card card--compact card--elevated"
                style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}
              >
                <span>{srv.name}</span>
                <span className="badge badge--neutral">{srv.label}</span>
              </div>
            ))}
          </div>
        </section>

        {/* IMU, Odometry, Network & Display Preferences Card */}
        <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
          <h2 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Wifi size={20} strokeWidth={1.75} color="var(--sys-action)" />
            <span>טלמטריית IMU, רשת ותצוגה</span>
          </h2>

          <div className="two-col-grid" style={{ gap: '10px' }}>
            <div className="card card--compact card--elevated">
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                אוריינטציה (IMU)
              </span>
              <p className="type-body" style={{ fontWeight: 700, marginBlockStart: '4px' }}>
                <bdi>
                  R: {telemetry.imu.roll.toFixed(1)}° | P: {telemetry.imu.pitch.toFixed(1)}° | Y:{' '}
                  {telemetry.imu.yaw.toFixed(0)}°
                </bdi>
              </p>
            </div>

            <div className="card card--compact card--elevated">
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                אודומטריית גלגלים
              </span>
              <p className="type-body" style={{ fontWeight: 700, marginBlockStart: '4px' }}>
                <bdi>
                  L: {telemetry.motion.odom_left_m.toFixed(2)}m | R:{' '}
                  {telemetry.motion.odom_right_m.toFixed(2)}m
                </bdi>
              </p>
            </div>

            <div className="card card--compact card--elevated">
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                כתובת אלחוטית (wlan0)
              </span>
              <p className="type-body" style={{ fontWeight: 700, marginBlockStart: '4px' }}>
                <bdi>{telemetry.network.wlan_ip || 'לא משויך'}</bdi> ({telemetry.network.wifi_mode})
              </p>
            </div>

            <div className="card card--compact card--elevated">
              <span className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                עוצמת Wi-Fi ואחסון
              </span>
              <p className="type-body" style={{ fontWeight: 700, marginBlockStart: '4px' }}>
                <bdi>{telemetry.network.rssi} dBm</bdi> •{' '}
                <bdi>{telemetry.storage.photos_count}</bdi> תמ&apos; /{' '}
                <bdi>{telemetry.storage.videos_count}</bdi> ויד&apos;
              </p>
            </div>
          </div>

          {/* Theme Mode Selector (Dark / Light / System Auto) */}
          <div className="field">
            <span className="field__label">ערכת נושא (מעבדה / אור שמש ישיר בשטח)</span>
            <div className="segmented segmented--full">
              {(
                [
                  { id: 'dark', label: 'כהה (טקטי)' },
                  { id: 'light', label: 'בהיר (שמש חוץ)' },
                  { id: 'auto', label: 'אוטומטי (מערכת)' },
                ] as Array<{ id: ThemePreference; label: string }>
              ).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`segmented__btn ${theme === t.id ? 'segmented__btn--active' : ''}`}
                  onClick={() => uiStore.setTheme(t.id)}
                >
                  {t.label}
                </button>
              ))}
            </div>
          </div>

          {/* Fine-grained Operational Alert Preferences (AUX-31) */}
          <div className="field">
            <span className="field__label">באנרי התראות מבצעיות</span>
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              <button
                type="button"
                className={`btn ${alertPrefs.battery ? 'btn--primary' : 'btn--secondary'}`}
                style={{ minHeight: '38px', fontSize: 'var(--ref-type-caption)' }}
                onClick={() => uiStore.toggleAlertPref('battery')}
              >
                התראות סוללה חלשה
              </button>
              <button
                type="button"
                className={`btn ${alertPrefs.connection ? 'btn--primary' : 'btn--secondary'}`}
                style={{ minHeight: '38px', fontSize: 'var(--ref-type-caption)' }}
                onClick={() => uiStore.toggleAlertPref('connection')}
              >
                באנר אובדן תקשורת
              </button>
            </div>
          </div>
        </section>
      </div>

      {/* LAYER 2: PROGRESSIVE DISCLOSURE ACCORDIONS (Closed by default — UI §4.4, UX §5.3) */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {/* 1. Servo Maintenance & Calibration */}
        <details className="accordion">
          <summary className="accordion__summary">
            <span style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <Wrench size={20} strokeWidth={1.75} color="var(--sys-warning)" />
              <span>תחזוקת וכיול מנועי סרוו (גימבל)</span>
            </span>
            <ChevronDown size={20} strokeWidth={1.75} />
          </summary>
          <div className="accordion__body">
            <p className="type-caption prose-measure" style={{ color: 'var(--sys-text-secondary)' }}>
              פעולות שירות מתקדמות לסרוו המצלמה. כל פעולת כיול דורשת אישור מפורש למניעת פגיעה בכיול הרובוט.
            </p>
            <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn--secondary"
                disabled={!wsConnected}
                onClick={() =>
                  handleServoAction(
                    'release_torque',
                    'שחרר מומנט סרוו',
                    'שחרור המומנט יאפשר להזיז את צירי הגימבל ידנית. האם לשחרר את נעילת הסרוו?'
                  )
                }
              >
                שחרור מומנט סרוו
              </button>

              <button
                type="button"
                className="btn btn--secondary"
                disabled={!wsConnected}
                onClick={() =>
                  handleServoAction(
                    'lock_torque',
                    'נעל מומנט סרוו',
                    'הפעלת מומנט מחדש תייצב את מנועי הגימבל במקומם.'
                  )
                }
              >
                נעילת מומנט מחדש
              </button>

              <button
                type="button"
                className="btn btn--secondary"
                disabled={!wsConnected}
                onClick={() =>
                  handleServoAction(
                    'set_mid',
                    'קבע נקודת אמצע לסרוו',
                    'הזווית הפיזית הנוכחית של הסרוו תישמר כנקודת האמצע (0°). ודא שהמצלמה פונה ישר קדימה.'
                  )
                }
              >
                קביעת נקודת אמצע
              </button>

              <button
                type="button"
                className="btn btn--danger-outline"
                disabled={!wsConnected}
                onClick={() =>
                  handleServoAction(
                    'set_pan_id',
                    'הגדר מזהה סרוו Pan (ID=2)',
                    'שים לב: יש לנתק תחילה פיזית את כבל סרוו ה-Tilt לפני הגדרת מזהה ה-Pan!'
                  )
                }
              >
                הגדר Pan ID (2)
              </button>

              <button
                type="button"
                className="btn btn--danger-outline"
                disabled={!wsConnected}
                onClick={() =>
                  handleServoAction(
                    'set_tilt_id',
                    'הגדר מזהה סרוו Tilt (ID=1)',
                    'שחזור מזהה סרוו הטיה ל-ID=1. בצע רק בעת החלפת סרוו או איפוס מזהים.'
                  )
                }
              >
                הגדר Tilt ID (1)
              </button>
            </div>
          </div>
        </details>

        {/* 2. Direct JSON / CLI Command Terminal (Strictly dir="ltr" per UI §7.4) */}
        <details className="accordion">
          <summary className="accordion__summary">
            <span style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <Terminal size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>מסוף פקודות ישיר לבקר (JSON / CLI)</span>
            </span>
            <ChevronDown size={20} strokeWidth={1.75} />
          </summary>
          <div className="accordion__body">
            <form onSubmit={handleSendCommand} style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
              <input
                type="text"
                dir="ltr"
                aria-label="שורת פקודה JSON או CLI"
                className="input mono-ltr"
                style={{ flex: '1 1 300px' }}
                value={cmdInput}
                onChange={(e) => setCmdInput(e.target.value)}
                placeholder='{"T": 1, "L": 0.2, "R": 0.2}'
              />
              <button type="submit" className="btn btn--primary" disabled={!wsConnected}>
                <Send size={16} strokeWidth={1.75} />
                <span>שלח פקודה</span>
              </button>
            </form>

            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
              {[
                { label: 'עצירה (T:1)', cmd: '{"T": 1, "L": 0, "R": 0}' },
                { label: 'מרכוז גימבל (T:133)', cmd: '{"T": 133, "X": 0, "Y": 0, "SPD": 200, "ACC": 10}' },
                { label: 'תאורה דולקת (T:132)', cmd: '{"T": 132, "IO4": 255, "IO5": 255}' },
                { label: 'תאורה כבויה', cmd: '{"T": 132, "IO4": 0, "IO5": 0}' },
              ].map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  className="btn btn--secondary"
                  style={{ minHeight: '34px', padding: '4px 10px', fontSize: 'var(--ref-type-caption)' }}
                  onClick={() => setCmdInput(preset.cmd)}
                >
                  {preset.label}
                </button>
              ))}
            </div>

            <div
              className="mono-ltr card card--compact"
              style={{
                background: 'var(--sys-surface-base)',
                maxBlockSize: '200px',
                overflowY: 'auto',
                fontSize: '13px',
              }}
            >
              {serialLog.length === 0 ? (
                <span style={{ color: 'var(--sys-text-muted)' }}>// Serial TX/RX log ready</span>
              ) : (
                serialLog.map((entry, idx) => (
                  <div key={idx} style={{ paddingBlock: '2px' }}>
                    <span style={{ color: 'var(--sys-text-muted)' }}>[{entry.time}]</span>{' '}
                    <strong style={{ color: 'var(--sys-action)' }}>{entry.dir}:</strong> {entry.text}
                  </div>
                ))
              )}
            </div>
          </div>
        </details>

        {/* 3. Robot Configuration Editor (config.yaml — dir="ltr") */}
        <details className="accordion">
          <summary className="accordion__summary">
            <span style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <FileCode size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>הגדרות תצורת רובוט (config.yaml)</span>
            </span>
            <ChevronDown size={20} strokeWidth={1.75} />
          </summary>
          <div className="accordion__body">
            <textarea
              dir="ltr"
              aria-label="עורך קובץ config.yaml"
              rows={14}
              className="textarea mono-ltr"
              style={{ fontSize: '14px', lineHeight: 1.5 }}
              value={yamlRaw}
              onChange={(e) => setYamlRaw(e.target.value)}
            />
            <div>
              <button
                type="button"
                className="btn btn--primary"
                disabled={savingYaml}
                onClick={handleSaveConfig}
              >
                <Save size={17} strokeWidth={1.75} />
                <span>{savingYaml ? 'שומר תצורה...' : 'שמור config.yaml ברובוט'}</span>
              </button>
            </div>
          </div>
        </details>

        {/* 4. Keyboard Shortcuts Legend & WCAG 2.2 AA / IS 5568 Accessibility Statement (WUX-38) */}
        <details className="accordion">
          <summary className="accordion__summary">
            <span style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <Keyboard size={20} strokeWidth={1.75} color="var(--sys-action)" />
              <span>מקרא קיצורי מקלדת והצהרת נגישות (תקן 5568 / WCAG 2.2 AA)</span>
            </span>
            <ChevronDown size={20} strokeWidth={1.75} />
          </summary>
          <div className="accordion__body">
            <div className="two-col-grid">
              <div className="prose-measure" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <h3 className="type-subtitle">קיצורי מקלדת בדסקטופ</h3>
                <p className="type-caption">• <bdi>W / A / S / D</bdi> או חצים: נהיגת הרובוט (שחרור = עצירה מיידית)</p>
                <p className="type-caption">• <bdi>I / J / K / L</bdi> ו-<bdi>0</bdi>: הזזת גימבל מצלמה ומרכוז</p>
                <p className="type-caption">• <bdi>Space</bdi>: עצירת חירום מיידית (E-Stop) מכל מסך</p>
                <p className="type-caption">• <bdi>1 / 2 / 3</bdi>: החלפת מצלמה ראשית (עליונה / תחתונה / טרמית)</p>
                <p className="type-caption">• <bdi>C</bdi>: צילום תמונת סטילס • <bdi>R</bdi>: התחלה/עצירת הקלטת וידאו • <bdi>H</bdi> (לחיצה ממושכת): צופר</p>
              </div>

              <div className="prose-measure" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <h3 className="type-subtitle" style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                  <Settings size={17} strokeWidth={1.75} />
                  <span>הצהרת נגישות מובנית</span>
                </h3>
                <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                  ממשק ה-UGV Beast תוכנן ונבנה מלידה לפי דרישות WCAG 2.2 ברמת AA ותקן ישראלי 5568:
                  יחסי ניגודיות מאומתים (4.5:1 ומעלה במצב כהה ובהיר), תפעול מקלדת מלא עם טבעת פוקוס גלויה,
                  חלופת כפתורי לחיצה מלאה לג&apos;ויסטיקים ולמפה (WCAG 2.5.7), תמיכה בהפחתת תנועה ושקיפות,
                  ועמידות להגדלת גופן עד 200%.
                </p>
              </div>
            </div>
          </div>
        </details>
      </div>
    </>
  );
};
