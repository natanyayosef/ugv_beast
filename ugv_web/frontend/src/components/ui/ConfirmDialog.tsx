import React, { useEffect, useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { uiStore, useUiStore } from '../../stores/uiStore';

export const ConfirmDialog: React.FC = () => {
  const { confirmDialog } = useUiStore();
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!confirmDialog) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        uiStore.closeConfirm();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [confirmDialog]);

  if (!confirmDialog) return null;

  const handleConfirm = async () => {
    setBusy(true);
    try {
      await confirmDialog.onConfirm();
      uiStore.closeConfirm();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) uiStore.closeConfirm();
      }}
    >
      <div className="modal-card">
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <AlertTriangle
            size={24}
            strokeWidth={1.75}
            color={confirmDialog.danger ? 'var(--sys-danger)' : 'var(--sys-warning)'}
          />
          <h2 id="confirm-dialog-title" className="type-title">
            {confirmDialog.title}
          </h2>
        </div>
        <p className="type-body prose-measure" style={{ color: 'var(--sys-text-secondary)' }}>
          {confirmDialog.description}
        </p>
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '12px', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn--secondary"
            disabled={busy}
            onClick={() => uiStore.closeConfirm()}
          >
            {confirmDialog.cancelLabel || 'השאר'}
          </button>
          <button
            type="button"
            className={`btn ${confirmDialog.danger ? 'btn--estop' : 'btn--primary'}`}
            style={{ minInlineSize: 'auto' }}
            disabled={busy}
            onClick={handleConfirm}
          >
            {busy ? 'מבצע...' : confirmDialog.confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
};
