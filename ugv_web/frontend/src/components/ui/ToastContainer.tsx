import React from 'react';
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';
import { uiStore, useUiStore } from '../../stores/uiStore';

export const ToastContainer: React.FC = () => {
  const { toasts } = useUiStore();
  if (toasts.length === 0) return null;

  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map((toast) => {
        const Icon =
          toast.kind === 'success'
            ? CheckCircle2
            : toast.kind === 'danger' || toast.kind === 'warning'
            ? AlertCircle
            : Info;
        const color =
          toast.kind === 'success'
            ? 'var(--sys-success)'
            : toast.kind === 'danger'
            ? 'var(--sys-danger)'
            : toast.kind === 'warning'
            ? 'var(--sys-warning)'
            : 'var(--sys-action)';

        return (
          <div key={toast.id} className="toast-pill">
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              <Icon size={20} strokeWidth={1.75} color={color} />
              <span>{toast.message}</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              {toast.actionLabel && toast.actionRoute && (
                <button
                  type="button"
                  className="btn btn--tertiary"
                  style={{ minHeight: '36px', padding: '4px 10px', fontSize: 'var(--ref-type-caption)' }}
                  onClick={() => {
                    uiStore.navigate(toast.actionRoute!);
                    uiStore.dismissToast(toast.id);
                  }}
                >
                  {toast.actionLabel}
                </button>
              )}
              <button
                type="button"
                className="btn btn--tertiary btn--icon"
                aria-label="סגור התראה"
                style={{ minInlineSize: '36px', minHeight: '36px' }}
                onClick={() => uiStore.dismissToast(toast.id)}
              >
                <X size={18} strokeWidth={1.75} />
              </button>
            </div>
          </div>
        );
      })}
    </div>
  );
};
