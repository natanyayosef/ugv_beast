import React from 'react';
import { Compass, Cpu, Film, Gamepad2, Video, type LucideIcon } from 'lucide-react';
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

      {/* Quick Manual / Future Autonomous Mode Box (Bottom of Right Sidebar per UI §4.1) */}
      <div
        className="card card--compact card--elevated side-nav__footer-label"
        style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}
      >
        <span className="type-caption" style={{ color: 'var(--sys-text-secondary)', fontWeight: 600 }}>
          מצב הפעלה
        </span>
        <div className="segmented segmented--full">
          <button type="button" className="segmented__btn segmented__btn--active">
            ידני פעיל
          </button>
          <button
            type="button"
            className="segmented__btn"
            onClick={() => {
              uiStore.navigate('map');
              uiStore.addToast({
                kind: 'info',
                message: 'מצב אוטונומי שמור לחיבור עתידי — השליטה הידנית פעילה.',
              });
            }}
          >
            אוטו&apos; (עתידי)
          </button>
        </div>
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
