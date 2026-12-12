import React, { useEffect, useState } from 'react';
import {
  Box,
  Compass,
  Crosshair,
  Eye,
  Flag,
  Home,
  Info,
  Map as MapIcon,
  MapPin,
  Minimize2,
  Navigation,
  Palette,
  Minus,
  Play,
  Plus,
  Radar,
  ScanSearch,
  Repeat,
  RotateCcw,
  RotateCw,
  Route,
  Save,
  Square,
  Trash2,
  Video,
} from 'lucide-react';
import { CameraViewport } from '../components/cameras/CameraViewport';
import { RosStartButton } from '../components/controls/RosStartButton';
import { TurnScaleSlider } from '../components/controls/TurnScaleSlider';
import { VirtualJoystick } from '../components/controls/VirtualJoystick';
import { wsClient } from '../services/wsClient';
import { CUT_HEIGHT, Full3DView, LidarRadar, Live3DView, Map2DView } from '../components/map/AutonomyViews';
import { apiClient } from '../services/apiClient';
import { autonomyStore, useAutonomyStore, type MapTool, type StageView } from '../stores/autonomyStore';
import { useTelemetryStore } from '../stores/telemetryStore';
import { uiStore } from '../stores/uiStore';

const STAGE_TABS: Array<{ id: StageView; label: string; icon: React.ReactNode }> = [
  { id: 'map2d', label: 'מפה 2D', icon: <MapIcon size={16} strokeWidth={1.75} /> },
  { id: 'live3d', label: 'תלת-ממד חי', icon: <Video size={16} strokeWidth={1.75} /> },
  { id: 'full3d', label: 'מודל מלא', icon: <Box size={16} strokeWidth={1.75} /> },
  { id: 'radar', label: 'לידר', icon: <Radar size={16} strokeWidth={1.75} /> },
];

const COLOR_MODES: Array<{ id: 'rgb' | 'height' | 'clay'; label: string }> = [
  { id: 'rgb', label: 'צבע אמיתי' },
  { id: 'height', label: 'לפי גובה' },
  { id: 'clay', label: 'חימר' },
];

const NAV_LABELS: Record<string, string> = {
  idle: 'ממתין',
  starting: 'מתחיל...',
  navigating: 'בנסיעה',
  succeeded: 'הגיע',
  failed: 'נכשל',
  canceled: 'בוטל',
};

const badgeFor = (s: string) =>
  s === 'ok' ? 'badge--success' : s === 'warning' ? 'badge--warning' : s === 'error' ? 'badge--danger' : 'badge--neutral';

async function run(body: { action: string } & Record<string, unknown>, okToast = true): Promise<boolean> {
  autonomyStore.setBusy(true);
  try {
    const res = await apiClient.autonomyAction(body);
    if (okToast) uiStore.addToast({ kind: res.ok ? 'success' : 'warning', message: res.message });
    return res.ok;
  } catch (e) {
    uiStore.addToast({ kind: 'danger', message: e instanceof Error ? e.message : String(e) });
    return false;
  } finally {
    autonomyStore.setBusy(false);
  }
}

export const MapAutonomyPage: React.FC = () => {
  const {
    status,
    mapZoom,
    panX,
    panY,
    previewGoal,
    pipMinimized,
    stageView,
    tool,
    draftWaypoints,
    full3d,
    pipCamera,
    busy,
    follow,
    layers,
  } = useAutonomyStore();
  const { estop } = useTelemetryStore();
  const [mapName, setMapName] = useState('');
  const [pendingPose, setPendingPose] = useState<{ x: number; y: number } | null>(null);
  const [radarRange, setRadarRange] = useState(4);
  const [exploreMin, setExploreMin] = useState('15');
  const [exploreHome, setExploreHome] = useState(true);
  const [exploreSave, setExploreSave] = useState(true);
  const [, forceTick] = useState(0);
  const exploring = !!status.explore?.active;
  useEffect(() => {
    if (!exploring) return;
    const id = window.setInterval(() => forceTick((t) => t + 1), 15000); // refresh "minutes left"
    return () => window.clearInterval(id);
  }, [exploring]);

  const connected = status.connected;
  const nav = status.nav || { state: 'idle' as const };
  const navActive = nav.state === 'starting' || nav.state === 'navigating';
  const mapMode = status.map_mode || 'idle';
  const localization = mapMode === 'localization';
  const estopActive = estop.estop_active;
  const canDrive = connected && !estopActive && !busy;

  const onPick = (p: { x: number; y: number }) => {
    if (tool === 'goal') autonomyStore.setPreviewGoal(p);
    else if (tool === 'waypoint') autonomyStore.addWaypoint(p);
    else if (tool === 'initpose') {
      if (!pendingPose) {
        setPendingPose(p);
        uiStore.addToast({ kind: 'info', message: 'עכשיו לחץ על נקודה שאליה הרובוט מסתכל (כיוון)' });
      } else {
        const yaw = (Math.atan2(p.y - pendingPose.y, p.x - pendingPose.x) * 180) / Math.PI;
        run({ action: 'set_initial_pose', x: pendingPose.x, y: pendingPose.y, yaw_deg: yaw });
        setPendingPose(null);
        autonomyStore.setTool('goal');
      }
    }
  };

  const selectTool = (t: MapTool) => {
    setPendingPose(null);
    autonomyStore.setTool(t);
    autonomyStore.setStageView('map2d');
  };

  const saveWaypoints = () =>
    run({ action: 'set_waypoints', points: draftWaypoints.map((p) => [p.x, p.y]) });

  const startRoute = async (loop: boolean) => {
    if (draftWaypoints.length === 0) {
      uiStore.addToast({ kind: 'warning', message: 'סמן קודם נקודות ציון על המפה' });
      return;
    }
    const points = draftWaypoints.map((p) => [p.x, p.y]);
    await run({ action: 'set_waypoints', points }, false);
    run({ action: 'follow', points, loop });
  };

  const newMapping = () =>
    uiStore.openConfirm({
      title: 'להתחיל מיפוי חדש?',
      description: 'מיפוי שעדיין לא נשמר יישמר אוטומטית ("שמירה אוטומטית") לפני שהמפה תתאפס. מפות שמורות לא מושפעות.',
      confirmLabel: 'התחל מיפוי חדש',
      danger: true,
      onConfirm: () => {
        autonomyStore.clearWaypoints();
        autonomyStore.setPreviewGoal(null);
        run({ action: 'start_mapping', reset: true });
      },
    });

  const deleteMap = (id: string, name: string) =>
    uiStore.openConfirm({
      title: `למחוק את המפה "${name}"?`,
      description: 'המפה הדו-ממדית, המודל התלת-ממדי ונקודות הציון שלה יימחקו לצמיתות.',
      confirmLabel: 'מחק',
      danger: true,
      onConfirm: () => {
        run({ action: 'delete_map', id });
      },
    });

  const loadMap = (id: string) => {
    autonomyStore.setPreviewGoal(null);
    autonomyStore.setStageView('map2d');
    run({ action: 'load_map', id });
  };

  return (
    <>
      <div className="section-header">
        <div>
          <h1 className="type-title">מפה ואוטונומיה</h1>
          <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
            מיפוי לידר + מצלמת עומק, מודל תלת-ממדי, ניווט לנקודות וסיור במפה שמורה
          </p>
        </div>
        <span className={`badge ${connected ? (navActive ? 'badge--action' : 'badge--success') : 'badge--neutral'}`}>
          <Compass size={15} strokeWidth={1.75} />
          <span>{status.status_label}</span>
        </span>
      </div>

      {!connected && (
        <div className="alert-banner alert-banner--info" style={{ borderRadius: 'var(--ref-radius-md)' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <Info size={20} strokeWidth={1.75} />
            <span style={{ flex: 1 }}>{status.notice || 'מתחבר למערכת המיפוי...'}</span>
            <RosStartButton rosConnected={false} />
          </div>
        </div>
      )}
      {connected && estopActive && (
        <div className="alert-banner alert-banner--danger" style={{ borderRadius: 'var(--ref-radius-md)' }}>
          <span>עצירת חירום פעילה - הניווט האוטונומי חסום עד לשחרור.</span>
        </div>
      )}

      <div className="map-layout">
        {/* ---------------- Stage ---------------- */}
        <div className="map-canvas-stage" style={{ display: 'flex', flexDirection: 'column' }}>
          <div
            className="segmented"
            style={{ position: 'absolute', insetBlockStart: 10, insetInlineStart: 10, zIndex: 11 }}
            role="tablist"
          >
            {STAGE_TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={stageView === t.id}
                className={`segmented__btn ${stageView === t.id ? 'segmented__btn--active' : ''}`}
                onClick={() => autonomyStore.setStageView(t.id)}
              >
                {t.icon}
                <span>{t.label}</span>
              </button>
            ))}
          </div>

          <div style={{ position: 'relative', flex: 1, minBlockSize: 420 }}>
            {stageView === 'map2d' && (
              <Map2DView
                enabled={connected}
                zoom={mapZoom}
                panX={panX}
                panY={panY}
                follow={follow}
                onPan={autonomyStore.setPan}
                onZoom={autonomyStore.setZoom}
                onFollowChange={autonomyStore.setFollow}
                onPick={onPick}
                showGrid={layers.grid}
                showLidar={layers.lidar}
                showPath={layers.path}
                draftWaypoints={draftWaypoints}
                previewGoal={tool === 'goal' ? previewGoal : null}
                pendingPose={pendingPose}
              />
            )}
            {stageView === 'live3d' && <Live3DView enabled={connected} colorMode={full3d.colorMode} />}
            {stageView === 'full3d' && <Full3DView enabled={connected} {...full3d} />}
            {stageView === 'radar' && <LidarRadar points={status.scan_xy || []} rangeM={radarRange} />}
          </div>

          {/* Pose / nav readout */}
          {connected && (
            <div className="hud-overlay-pill" style={{ insetBlockEnd: 12, insetInlineEnd: 12 }}>
              <bdi>
                {status.pose.valid
                  ? `X ${status.pose.x.toFixed(2)} | Y ${status.pose.y.toFixed(2)} | ${Math.round(status.pose.yaw_deg)}°`
                  : 'אין מיקום'}
              </bdi>
              {navActive && nav.distance_remaining != null && (
                <span style={{ color: '#38BDF8' }}>
                  • נותרו <bdi>{nav.distance_remaining.toFixed(1)}m</bdi>
                </span>
              )}
              {typeof status.voxels === 'number' && (
                <span style={{ color: 'var(--sys-text-secondary)' }}>
                  • <bdi>{status.voxels.toLocaleString()}</bdi> משולשים
                </span>
              )}
              {status.refine?.state === 'running' && (
                <span style={{ color: 'var(--sys-text-secondary)' }}>
                  • מחדד מודל <bdi>{Math.round((status.refine.progress || 0) * 100)}%</bdi>
                </span>
              )}
            </div>
          )}

          {/* Stage tools */}
          <div className="map-floating-tools" role="toolbar" aria-label="כלי תצוגה" style={{ insetBlockStart: 60 }}>
            {stageView === 'map2d' && (
              <>
                <button type="button" className="btn btn--secondary btn--icon" aria-label="הגדל" onClick={() => autonomyStore.setZoom(mapZoom * 1.3)}>
                  <Plus size={18} strokeWidth={1.75} />
                </button>
                <button type="button" className="btn btn--secondary btn--icon" aria-label="הקטן" onClick={() => autonomyStore.setZoom(mapZoom / 1.3)}>
                  <Minus size={18} strokeWidth={1.75} />
                </button>
                <button type="button" className="btn btn--secondary btn--icon" aria-label="התאם מפה למסך" title="התאם מפה למסך" onClick={() => autonomyStore.centerOnRobot()}>
                  <Crosshair size={18} strokeWidth={1.75} />
                </button>
                <button
                  type="button"
                  className={`btn ${follow ? 'btn--primary' : 'btn--secondary'} btn--icon`}
                  aria-label="עקוב אחרי הרובוט"
                  title="עקוב אחרי הרובוט"
                  aria-pressed={follow}
                  onClick={() => autonomyStore.setFollow(!follow)}
                >
                  <Navigation size={18} strokeWidth={1.75} />
                </button>
              </>
            )}
            {stageView === 'full3d' && (
              <>
                <button type="button" className="btn btn--secondary btn--icon" aria-label="סובב שמאלה" onClick={() => autonomyStore.setFull3d({ az: (full3d.az + 270) % 360 })}>
                  <RotateCcw size={18} strokeWidth={1.75} />
                </button>
                <button type="button" className="btn btn--secondary btn--icon" aria-label="סובב ימינה" onClick={() => autonomyStore.setFull3d({ az: (full3d.az + 90) % 360 })}>
                  <RotateCw size={18} strokeWidth={1.75} />
                </button>
                <button
                  type="button"
                  className={`btn ${full3d.view === 'top' ? 'btn--primary' : 'btn--secondary'} btn--icon`}
                  aria-label="מבט על / איזומטרי"
                  title="מבט על / איזומטרי"
                  onClick={() => autonomyStore.setFull3d({ view: full3d.view === 'top' ? 'iso' : 'top' })}
                >
                  <Eye size={18} strokeWidth={1.75} />
                </button>
                <button
                  type="button"
                  className={`btn ${full3d.removeCeiling ? 'btn--primary' : 'btn--secondary'} btn--icon`}
                  aria-label="חתוך בגובה"
                  title={`חתוך קירות וחפצים מעל ${CUT_HEIGHT} מ' (מבט לתוך החדרים)`}
                  onClick={() => autonomyStore.setFull3d({ removeCeiling: !full3d.removeCeiling })}
                >
                  <Box size={18} strokeWidth={1.75} />
                </button>
              </>
            )}
            {(stageView === 'full3d' || stageView === 'live3d') && (
              <button
                type="button"
                className="btn btn--secondary btn--icon"
                aria-label={`צביעה: ${COLOR_MODES.find((c) => c.id === full3d.colorMode)?.label}`}
                title={`צביעה: ${COLOR_MODES.find((c) => c.id === full3d.colorMode)?.label}`}
                onClick={() => {
                  const i = COLOR_MODES.findIndex((c) => c.id === full3d.colorMode);
                  autonomyStore.setFull3d({ colorMode: COLOR_MODES[(i + 1) % COLOR_MODES.length].id });
                }}
              >
                <Palette size={18} strokeWidth={1.75} />
              </button>
            )}
            {stageView === 'radar' && (
              <button type="button" className="btn btn--secondary" onClick={() => setRadarRange(radarRange === 4 ? 8 : radarRange === 8 ? 2 : 4)}>
                <bdi>{radarRange}m</bdi>
              </button>
            )}
          </div>
          {stageView === 'full3d' && (
            <div className="hud-overlay-pill hud-overlay-pill--top-start" style={{ insetBlockStart: 60 }}>
              <span>{full3d.mapId ? `מפה שמורה: ${status.saved_maps.find((m) => m.id === full3d.mapId)?.name ?? full3d.mapId}` : 'המודל הנוכחי'}</span>
              {full3d.mapId && (
                <button type="button" className="btn btn--tertiary" style={{ minHeight: 26, padding: '0 6px' }} onClick={() => autonomyStore.setFull3d({ mapId: null })}>
                  הצג נוכחי
                </button>
              )}
            </div>
          )}

          {/* Live camera PiP (OAK bottom camera by default - "see the surroundings while driving") */}
          {pipMinimized ? (
            <button
              type="button"
              className="btn btn--secondary"
              style={{ position: 'absolute', insetBlockEnd: 12, insetInlineStart: 12, zIndex: 10, fontSize: 'var(--ref-type-caption)' }}
              onClick={() => autonomyStore.setPipMinimized(false)}
            >
              <Eye size={16} strokeWidth={1.75} />
              <span>הצג מצלמה חיה</span>
            </button>
          ) : (
            <div className="map-pip-box">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '2px 6px 4px' }}>
                <button
                  type="button"
                  className="btn btn--tertiary"
                  style={{ minHeight: 28, padding: '0 6px', fontSize: 'var(--ref-type-caption)' }}
                  onClick={() => autonomyStore.setPipCamera(pipCamera === 'bottom' ? 'top' : 'bottom')}
                  title="החלף מצלמה"
                >
                  {pipCamera === 'bottom' ? 'מצלמה קדמית (OAK)' : 'מצלמה עליונה'} ⇄
                </button>
                <button
                  type="button"
                  className="btn btn--tertiary btn--icon"
                  aria-label="מזער חלון וידאו צף"
                  style={{ minInlineSize: '30px', minHeight: '30px', padding: '2px' }}
                  onClick={() => autonomyStore.setPipMinimized(true)}
                >
                  <Minimize2 size={15} strokeWidth={1.75} />
                </button>
              </div>
              <CameraViewport key={pipCamera} cameraId={pipCamera} showHud={false} lowQuality compact />
            </div>
          )}
        </div>

        {/* ---------------- Side panel ---------------- */}
        <aside className="card" style={{ display: 'flex', flexDirection: 'column', gap: '16px', overflowY: 'auto' }}>
          {/* 1. Map */}
          <section className="field">
            <span className="field__label">1. מפה</span>
            <div className="card card--compact card--elevated" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
              <span className="type-caption">
                {mapMode === 'mapping' && 'ממפה עכשיו (מפה חדשה)'}
                {mapMode === 'localization' && `מפה שמורה: ${status.saved_maps.find((m) => m.id === status.active_map)?.name ?? status.active_map}`}
                {mapMode === 'idle' && 'אין מיפוי פעיל'}
              </span>
              <button type="button" className="btn btn--secondary" disabled={!connected || busy} onClick={newMapping}>
                <RotateCcw size={16} strokeWidth={1.75} />
                <span>מיפוי חדש</span>
              </button>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input"
                placeholder="שם למפה (למשל: סלון)"
                value={mapName}
                onChange={(e) => setMapName(e.target.value)}
                aria-label="שם המפה לשמירה"
              />
              <button
                type="button"
                className="btn btn--primary"
                disabled={!connected || busy}
                onClick={async () => {
                  if (await run({ action: 'save_map', name: mapName })) setMapName('');
                }}
              >
                <Save size={16} strokeWidth={1.75} />
                <span>שמור</span>
              </button>
            </div>
            <p className="field__hint">השמירה כוללת מפה דו-ממדית לניווט, מודל תלת-ממדי ונקודות ציון.</p>

            {status.saved_maps.length > 0 && (
              <details className="accordion" open={status.saved_maps.length <= 3}>
                <summary className="accordion__summary">מפות שמורות ({status.saved_maps.length})</summary>
                <div className="accordion__body" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {status.saved_maps.map((m) => (
                    <div key={m.id} className="card card--compact card--elevated" style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                      <img
                        src={`/api/autonomy/maps/${encodeURIComponent(m.id)}/preview_2d.jpg`}
                        alt=""
                        loading="lazy"
                        style={{ inlineSize: 56, blockSize: 56, objectFit: 'cover', borderRadius: 6, background: '#161D2B' }}
                      />
                      <div style={{ flex: 1, minInlineSize: 0 }}>
                        <div style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                          {m.name} {status.active_map === m.id && <span className="badge badge--success">פעילה</span>}
                        </div>
                        <div className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                          <bdi>{m.created_at}</bdi>
                          {m.area_m2 != null && <> • <bdi>{Math.round(m.area_m2)}</bdi> מ"ר</>}
                          {!!m.waypoints && <> • {m.waypoints} נק'</>}
                        </div>
                      </div>
                      <button type="button" className="btn btn--secondary btn--icon" title="טען וניווט במפה" aria-label={`טען את ${m.name}`} disabled={!connected || busy} onClick={() => loadMap(m.id)}>
                        <Play size={16} strokeWidth={1.75} />
                      </button>
                      <button
                        type="button"
                        className="btn btn--secondary btn--icon"
                        title="הצג מודל תלת-ממדי"
                        aria-label={`מודל תלת-ממדי של ${m.name}`}
                        disabled={!connected}
                        onClick={() => {
                          autonomyStore.setFull3d({ mapId: m.id });
                          autonomyStore.setStageView('full3d');
                        }}
                      >
                        <Box size={16} strokeWidth={1.75} />
                      </button>
                      <button type="button" className="btn btn--danger-outline btn--icon" title="מחק" aria-label={`מחק את ${m.name}`} disabled={!connected || busy} onClick={() => deleteMap(m.id, m.name)}>
                        <Trash2 size={16} strokeWidth={1.75} />
                      </button>
                    </div>
                  ))}
                </div>
              </details>
            )}
          </section>

          {/* 2. Manual mapping: drive with the joystick, slam_toolbox maps what the lidar sees */}
          <section className="field">
            <span className="field__label">2. מיפוי ידני</span>
            {mapMode !== 'mapping' ? (
              <>
                <p className="field__hint">נוהגים ברובוט בעצמכם והוא ממפה את מה שהוא רואה. בסוף שומרים את המפה בסעיף 1.</p>
                <button type="button" className="btn btn--secondary btn--full" disabled={!connected || busy} onClick={newMapping}>
                  <Navigation size={16} strokeWidth={1.75} />
                  <span>התחל מיפוי ידני</span>
                </button>
              </>
            ) : (
              <>
                <p className="field__hint">
                  סעו לאט לאורך הקירות, סובבו לאט (עוצמת סיבוב 15%-25%), וחזרו בסוף לנקודת ההתחלה כדי לסגור את המעגל. אחר כך
                  שמרו את המפה בסעיף 1.
                </p>
                <div style={{ display: 'flex', justifyContent: 'center' }}>
                  <VirtualJoystick
                    label="ג'ויסטיק נהיגה למיפוי ידני"
                    variant="drive"
                    disabled={!connected || estopActive || exploring || navActive}
                    onMove={(nx, ny) => wsClient.setDriveVector(ny, nx)}
                    onRelease={() => wsClient.sendImmediateStop()}
                  />
                </div>
                {(exploring || navActive) && (
                  <p className="field__hint">הג'ויסטיק נעול בזמן חקירה או ניווט אוטומטיים. עצרו אותם קודם.</p>
                )}
                <TurnScaleSlider id="map-turn-scale" />
              </>
            )}
          </section>

          {/* 3. Autonomous exploration (self-mapping) */}
          <section className="field">
            <span className="field__label">3. חקירה ומיפוי אוטומטי</span>
            {status.explore?.active ? (
              <div className="card card--compact card--elevated" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span className="badge badge--action">
                    <ScanSearch size={14} strokeWidth={1.75} /> חוקר
                  </span>
                  {status.explore.deadline && (
                    <span className="type-caption num-tabular">
                      נותרו <bdi>{Math.max(0, Math.round((status.explore.deadline * 1000 - Date.now()) / 60000))}</bdi> דק'
                    </span>
                  )}
                </div>
                <span className="type-caption">
                  יעדים שהושגו: <bdi>{status.explore.reached}</bdi>
                  {status.explore.failed > 0 && <> • דולגו: <bdi>{status.explore.failed}</bdi></>}
                  {status.explore.frontiers != null && <> • אזורים פתוחים: <bdi>{status.explore.frontiers}</bdi></>}
                </span>
                <button type="button" className="btn btn--danger-outline btn--full" style={{ minHeight: 48 }} onClick={() => run({ action: 'cancel', reason: 'החקירה נעצרה ע"י המפעיל' })}>
                  <Square size={18} strokeWidth={2} /> עצור חקירה
                </button>
              </div>
            ) : (
              <>
                <p className="field__hint" style={{ marginBlockStart: 0 }}>
                  הרובוט נוסע לבד לקצה האזור הלא ממופה, עד שהמפה שלמה. הלידר ומצלמת העומק משמשים לעקיפת מכשולים;
                  יעד שלא מצליח להגיע אליו מדולג. אפשר לעצור בכל רגע (גם ב-E-Stop או בג'ויסטיק).
                </p>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <label className="type-caption" htmlFor="explore-min">
                    זמן מרבי (דקות)
                  </label>
                  <input
                    id="explore-min"
                    className="input"
                    inputMode="numeric"
                    style={{ inlineSize: 70 }}
                    value={exploreMin}
                    onChange={(e) => setExploreMin(e.target.value.replace(/[^0-9]/g, ''))}
                  />
                </div>
                <label className="type-caption" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <input type="checkbox" checked={exploreHome} onChange={(e) => setExploreHome(e.target.checked)} />
                  לחזור לנקודת המוצא בסוף
                </label>
                <label className="type-caption" style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <input type="checkbox" checked={exploreSave} onChange={(e) => setExploreSave(e.target.checked)} />
                  לשמור את המפה אוטומטית בסוף{mapName ? ` בשם "${mapName}"` : ''}
                </label>
                <button
                  type="button"
                  className="btn btn--primary btn--full"
                  style={{ minHeight: 48 }}
                  disabled={!canDrive || navActive || mapMode !== 'mapping'}
                  title={mapMode !== 'mapping' ? 'זמין רק במצב מיפוי - לחץ "מיפוי חדש"' : undefined}
                  onClick={() => {
                    autonomyStore.setStageView('map2d');
                    run({
                      action: 'explore',
                      max_minutes: Number(exploreMin) || 15,
                      return_home: exploreHome,
                      auto_save: exploreSave,
                      name: mapName,
                    });
                  }}
                >
                  <ScanSearch size={18} strokeWidth={2} /> התחל חקירה אוטומטית
                </button>
                {mapMode !== 'mapping' && connected && (
                  <p className="field__hint">חקירה זמינה במצב מיפוי. לחץ "מיפוי חדש" למעלה.</p>
                )}
              </>
            )}
          </section>

          {/* 3. Navigation */}
          <section className="field">
            <span className="field__label">4. ניווט לנקודות וסיור</span>
            <div className="segmented segmented--full" role="radiogroup" aria-label="פעולת לחיצה על המפה">
              <button type="button" className={`segmented__btn ${tool === 'goal' ? 'segmented__btn--active' : ''}`} onClick={() => selectTool('goal')}>
                <Flag size={15} strokeWidth={1.75} /> יעד
              </button>
              <button type="button" className={`segmented__btn ${tool === 'waypoint' ? 'segmented__btn--active' : ''}`} onClick={() => selectTool('waypoint')}>
                <MapPin size={15} strokeWidth={1.75} /> נקודות ציון
              </button>
              {localization && (
                <button type="button" className={`segmented__btn ${tool === 'initpose' ? 'segmented__btn--active' : ''}`} onClick={() => selectTool('initpose')}>
                  <Crosshair size={15} strokeWidth={1.75} /> קבע מיקום
                </button>
              )}
            </div>
            <p className="field__hint">
              {tool === 'goal' && 'לחץ על המפה כדי לבחור יעד, ואז "סע ליעד".'}
              {tool === 'waypoint' && 'לחץ על המפה כדי להוסיף נקודות לפי הסדר. גרירה מזיזה את המפה.'}
              {tool === 'initpose' && (pendingPose ? 'עכשיו לחץ על הנקודה שאליה הרובוט מסתכל.' : 'לחץ על המקום שבו הרובוט נמצא באמת.')}
            </p>

            {tool === 'goal' && (
              <button
                type="button"
                className="btn btn--primary btn--full"
                disabled={!canDrive || !previewGoal}
                onClick={() => previewGoal && run({ action: 'goto', x: previewGoal.x, y: previewGoal.y })}
              >
                <Flag size={18} strokeWidth={2} />
                <span>{previewGoal ? `סע ליעד (${previewGoal.x}, ${previewGoal.y})` : 'בחר יעד על המפה'}</span>
              </button>
            )}

            {tool === 'waypoint' && (
              <>
                {draftWaypoints.length > 0 ? (
                  <ol style={{ margin: 0, paddingInlineStart: 20, display: 'flex', flexDirection: 'column', gap: 4 }}>
                    {draftWaypoints.map((p, i) => (
                      <li key={i} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <bdi className="type-caption num-tabular">
                          ({p.x.toFixed(2)}, {p.y.toFixed(2)})
                        </bdi>
                        <button type="button" className="btn btn--tertiary btn--icon" aria-label={`הסר נקודה ${i + 1}`} style={{ minHeight: 28, minInlineSize: 28 }} onClick={() => autonomyStore.removeWaypoint(i)}>
                          <Trash2 size={14} strokeWidth={1.75} />
                        </button>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="type-caption" style={{ color: 'var(--sys-text-secondary)' }}>
                    אין נקודות ציון עדיין.
                  </p>
                )}
                <div style={{ display: 'flex', gap: 8 }}>
                  <button type="button" className="btn btn--secondary" disabled={!connected || busy} onClick={saveWaypoints}>
                    <Save size={16} strokeWidth={1.75} /> שמור נקודות
                  </button>
                  <button type="button" className="btn btn--tertiary" disabled={draftWaypoints.length === 0} onClick={() => autonomyStore.clearWaypoints()}>
                    נקה
                  </button>
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button type="button" className="btn btn--primary" style={{ flex: 1 }} disabled={!canDrive || draftWaypoints.length === 0} onClick={() => startRoute(false)}>
                    <Route size={16} strokeWidth={2} /> סע במסלול
                  </button>
                  <button type="button" className="btn btn--primary" style={{ flex: 1 }} disabled={!canDrive || draftWaypoints.length < 2} onClick={() => startRoute(true)}>
                    <Repeat size={16} strokeWidth={2} /> סיור מחזורי
                  </button>
                </div>
              </>
            )}

            <button type="button" className="btn btn--secondary btn--full" disabled={!canDrive} onClick={() => run({ action: 'goto', x: 0, y: 0, yaw: 0 })}>
              <Home size={16} strokeWidth={1.75} /> חזרה לנקודת המוצא
            </button>

            {/* Nav state + stop */}
            <div className="card card--compact card--elevated" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span className="type-caption" style={{ fontWeight: 600 }}>
                  מצב ניווט
                </span>
                <span className={`badge ${navActive ? 'badge--action' : nav.state === 'failed' ? 'badge--danger' : nav.state === 'succeeded' ? 'badge--success' : 'badge--neutral'}`}>
                  {nav.exploring && navActive ? 'חקירה' : nav.patrol && navActive ? `סיור • סבב ${(nav.loops ?? 0) + 1}` : NAV_LABELS[nav.state] ?? nav.state}
                </span>
              </div>
              {nav.message && <span className="type-caption">{nav.message}</span>}
              {navActive && !!nav.total_wp && (
                <span className="type-caption">
                  נקודה <bdi>{(nav.current_wp ?? 0) + 1}</bdi> מתוך <bdi>{nav.total_wp}</bdi>
                </span>
              )}
              <button
                type="button"
                className="btn btn--danger-outline btn--full"
                style={{ minHeight: 48 }}
                disabled={!connected || !navActive}
                onClick={() => run({ action: 'cancel' })}
              >
                <Square size={18} strokeWidth={2} /> עצור ניווט
              </button>
            </div>
          </section>

          {/* 4. Services */}
          <section className="card card--compact card--elevated" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <span className="type-caption" style={{ fontWeight: 600 }}>
              סטטוס מערכות
            </span>
            {status.services.map((srv) => (
              <div key={srv.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 'var(--ref-type-caption)' }}>
                <span>{srv.name}</span>
                <span className={`badge ${badgeFor(srv.status)}`}>{srv.label}</span>
              </div>
            ))}
            {(status.errors || []).length > 0 && (
              <details>
                <summary className="type-caption">שגיאות אחרונות ({status.errors!.length})</summary>
                <pre className="mono-ltr type-caption" style={{ whiteSpace: 'pre-wrap', margin: 0 }}>
                  {status.errors!.join('\n')}
                </pre>
              </details>
            )}
          </section>
        </aside>
      </div>
    </>
  );
};
