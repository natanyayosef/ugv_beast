import React, { useState } from 'react';
import { Compass, Cpu, Film, Gamepad2, Video, type LucideIcon } from 'lucide-react';
import { apiClient } from '../../services/apiClient';
import { useAutonomyStore } from '../../stores/autonomyStore';
import { uiStore, useUiStore } from '../../stores/uiStore';
import type { RouteId } from '../../types/robot';

const NAV_ITEMS: Array<{
  id: RouteId;
  desktopLabel: string;
  mobileLabel: string;
  Icon: LucideIcon;
}> = [
  { id: 'control', desktopLabel: 'שליטה', mobileLabel: 'שליטה', Icon: Gamepad2 },
  { id: 'map', desktopLabel: 'מפה ואוטונומיה', mobileLabel: 'מפה', Icon: Compass },
  { id: 'cameras', desktopLabel: 'מצלמות וראייה', mobileLabel: 'מצלמות', Icon: Video },
  { id: 'media', desktopLabel: 'מדיה ושמע', mobileLabel: 'מדיה', Icon: Film },
  { id: 'system', desktopLabel: 'מערכת וחיישנים', mobileLabel: 'מערכת', Icon: Cpu },
];

export const SideNav: React.FC = () => {
  const { route } = useUiStore();
  const { status: autoStatus } = useAutonomyStore();
  const autonomous = autoStatus.mode === 'autonomous';
  const [stopping, setStopping] = useState(false);

  const stopAutonomy = async () => {
    setStopping(true);
    try {
      const res = await apiClient.autonomyAction({ action: 'cancel' });
      uiStore.addToast({
        kind: res.ok ? 'success' : 'warning',
        message: res.ok ? 'הניווט האוטונומי נעצר — שליטה ידנית' : res.message,
      });
    } catch (e) {
      uiStore.addToast({ kind: 'danger', message: e instanceof Error ? e.message : String(e) });
    } finally {
      setStopping(false);
    }
  };

  return (
    <nav className="side-nav" aria-label="ניווט ראשי">
      <ul className="side-nav__list">
        {NAV_ITEMS.map(({ id, desktopLabel, Icon }) => {
          const active = route === id;
          return (
            <li key={id}>
              <button
                type="button"
                className={`side-nav__btn ${active ? 'side-nav__btn--active' : ''}`}
                aria-current={active ? 'page' : undefined}
                onClick={() => uiStore.navigate(id)}
              >
                <Icon size={20} strokeWidth={active ? 2.1 : 1.75} />
                <span>{desktopLabel}</span>
              </button>
            </li>
          );
        })}
      </ul>

      {/* Operation mode: reflects whether Nav2 is driving (exploration / goal / patrol) */}
      <div
        className="card card--compact card--elevated side-nav__footer-label"
        style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
      >
        <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
          מצב הפעלה
        </span>
        <div className="segmented segmented--full">
          <button
            type="button"
            className={`segmented__btn${autonomous ? '' : ' segmented__btn--active'}`}
            aria-pressed={!autonomous}
            disabled={stopping}
            title={autonomous ? 'עצירת הניווט האוטונומי וחזרה לשליטה ידנית' : 'השליטה הידנית פעילה'}
            onClick={autonomous ? stopAutonomy : undefined}
          >
            ידני
          </button>
          <button
            type="button"
            className={`segmented__btn${autonomous ? ' segmented__btn--active' : ''}`}
            aria-pressed={autonomous}
            title={autonomous ? autoStatus.status_label : 'הפעלת משימה אוטונומית ממסך המפה'}
            onClick={() => {
              uiStore.navigate('map');
              if (!autonomous) {
                uiStore.addToast({
                  kind: 'info',
                  message: 'בחר משימה אוטונומית: חקירה אוטומטית, נסיעה ליעד או סיור בין נקודות.',
                });
              }
            }}
          >
            אוטונומי
          </button>
        </div>
        {autonomous && (
          <span className="type-caption" style={{ color: 'var(--sys-action)' }}>
            {autoStatus.status_label}
          </span>
        )}
      </div>
    </nav>
  );
};

export const BottomTabBar: React.FC = () => {
  const { route } = useUiStore();

  return (
    <nav className="bottom-tab-bar" aria-label="ניווט ראשי תחתון">
      {NAV_ITEMS.map(({ id, mobileLabel, Icon }) => {
        const active = route === id;
        return (
          <button
            key={id}
            type="button"
            className={`bottom-tab-bar__btn ${active ? 'bottom-tab-bar__btn--active' : ''}`}
            aria-current={active ? 'page' : undefined}
            onClick={() => uiStore.navigate(id)}
          >
            <span className="bottom-tab-bar__pill">
              <Icon size={22} strokeWidth={active ? 2.2 : 1.75} />
            </span>
            <span>{mobileLabel}</span>
          </button>
        );
      })}
    </nav>
  );
};
