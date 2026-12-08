import { useSyncExternalStore } from 'react';
import type { RouteId, ThemePreference, ToastItem } from '../types/robot';

const ROUTE_TITLES: Record<RouteId, string> = {
  control: 'שליטה • UGV Beast',
  map: 'מפה ואוטונומיה • UGV Beast',
  cameras: 'מצלמות וראייה • UGV Beast',
  media: 'מדיה ושמע • UGV Beast',
  system: 'מערכת וחיישנים • UGV Beast',
};

function parseRouteFromPathname(pathname: string): RouteId {
  const seg = pathname.replace(/^\/+/, '').split('/')[0] as RouteId;
  if (seg === 'map' || seg === 'cameras' || seg === 'media' || seg === 'system' || seg === 'control') {
    return seg;
  }
  return 'control';
}

function resolveEffectiveTheme(pref: ThemePreference): 'dark' | 'light' {
  if (pref === 'dark' || pref === 'light') return pref;
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: light)').matches) {
    return 'light';
  }
  return 'dark';
}

function applyThemeToDom(pref: ThemePreference): void {
  if (typeof document === 'undefined') return;
  const effective = resolveEffectiveTheme(pref);
  document.documentElement.setAttribute('data-theme', effective);
  const meta = document.getElementById('meta-theme-color');
  if (meta) {
    meta.setAttribute('content', effective === 'dark' ? '#0B0F17' : '#F4F6FA');
  }
}

export interface ConfirmDialogConfig {
  title: string;
  description: string;
  confirmLabel: string;
  cancelLabel?: string;
  danger?: boolean;
  onConfirm: () => void | Promise<void>;
}

export interface UiStoreState {
  route: RouteId;
  theme: ThemePreference;
  controlInputMode: 'joystick' | 'buttons'; // WCAG 2.5.7 accessible alternative
  forceHudMode: boolean;
  pressedKeys: Record<string, boolean>;
  toasts: ToastItem[];
  confirmDialog: ConfirmDialogConfig | null;
  alertPrefs: {
    battery: boolean;
    connection: boolean;
    autonomy: boolean;
  };
}

const savedTheme =
  (typeof localStorage !== 'undefined'
    ? (localStorage.getItem('ugv-theme') as ThemePreference | null)
    : null) || 'dark';

let state: UiStoreState = {
  route: typeof window !== 'undefined' ? parseRouteFromPathname(window.location.pathname) : 'control',
  theme: savedTheme,
  controlInputMode: 'joystick',
  forceHudMode: false,
  pressedKeys: {},
  toasts: [],
  confirmDialog: null,
  alertPrefs: {
    battery: true,
    connection: true,
    autonomy: true,
  },
};

if (typeof window !== 'undefined') {
  applyThemeToDom(state.theme);
  document.title = ROUTE_TITLES[state.route];
  if (window.location.pathname === '/') {
    window.history.replaceState(null, '', '/control');
  }
  window.addEventListener('popstate', () => {
    const nextRoute = parseRouteFromPathname(window.location.pathname);
    state = { ...state, route: nextRoute };
    document.title = ROUTE_TITLES[nextRoute];
    emit();
  });
  window.matchMedia?.('(prefers-color-scheme: light)').addEventListener('change', () => {
    if (state.theme === 'auto') applyThemeToDom('auto');
  });
}

const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export const uiStore = {
  getState: () => state,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  navigate: (route: RouteId) => {
    if (state.route === route && typeof window !== 'undefined') {
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }
    state = { ...state, route, forceHudMode: false };
    if (typeof window !== 'undefined') {
      window.history.pushState(null, '', `/${route}`);
      document.title = ROUTE_TITLES[route];
    }
    emit();
  },
  setTheme: (theme: ThemePreference) => {
    state = { ...state, theme };
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('ugv-theme', theme);
    }
    applyThemeToDom(theme);
    emit();
  },
  cycleTheme: () => {
    const order: ThemePreference[] = ['dark', 'light', 'auto'];
    const next = order[(order.indexOf(state.theme) + 1) % order.length];
    uiStore.setTheme(next);
  },
  setControlInputMode: (controlInputMode: 'joystick' | 'buttons') => {
    state = { ...state, controlInputMode };
    emit();
  },
  setForceHudMode: (forceHudMode: boolean) => {
    state = { ...state, forceHudMode };
    emit();
  },
  setKeyPressed: (code: string, pressed: boolean) => {
    if (Boolean(state.pressedKeys[code]) === pressed) return;
    const next = { ...state.pressedKeys };
    if (pressed) next[code] = true;
    else delete next[code];
    state = { ...state, pressedKeys: next };
    emit();
  },
  addToast: (toast: Omit<ToastItem, 'id'>) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    state = { ...state, toasts: [...state.toasts.slice(-3), { ...toast, id }] };
    emit();
    if (toast.kind !== 'danger' && typeof window !== 'undefined') {
      window.setTimeout(() => uiStore.dismissToast(id), 3400);
    }
  },
  dismissToast: (id: string) => {
    state = { ...state, toasts: state.toasts.filter((t) => t.id !== id) };
    emit();
  },
  openConfirm: (confirmDialog: ConfirmDialogConfig) => {
    state = { ...state, confirmDialog };
    emit();
  },
  closeConfirm: () => {
    state = { ...state, confirmDialog: null };
    emit();
  },
  toggleAlertPref: (key: 'battery' | 'connection' | 'autonomy') => {
    state = {
      ...state,
      alertPrefs: { ...state.alertPrefs, [key]: !state.alertPrefs[key] },
    };
    emit();
  },
};

export function useUiStore(): UiStoreState {
  return useSyncExternalStore(uiStore.subscribe, uiStore.getState);
}
