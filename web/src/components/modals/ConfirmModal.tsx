import { useState } from 'react'
import { Modal } from '../ui/Modal'

interface ConfirmModalProps {
  open: boolean
  title: string
  description: string
  confirmLabel: string
  danger?: boolean
  onClose: () => void
  onConfirm: () => Promise<void> | void
}

export function ConfirmModal({
  open,
  title,
  description,
  confirmLabel,
  danger = true,
  onClose,
  onConfirm,
}: ConfirmModalProps) {
  const [busy, setBusy] = useState(false)

  const handleConfirm = async () => {
    setBusy(true)
    try {
      await onConfirm()
      onClose()
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      maxWidth={420}
      footer={
        <>
          {/* Autofocus on the safe action per modern-web-guidance */}
          <button
            type="button"
            autoFocus
            onClick={onClose}
            className="council-btn-surface px-4 py-1.5 rounded-xl text-[13px] font-medium cursor-pointer"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={handleConfirm}
            className={
              danger
                ? 'px-4 py-1.5 rounded-xl text-[13px] font-semibold cursor-pointer disabled:opacity-50'
                : 'council-btn-primary px-4 py-1.5 rounded-xl text-[13px] font-semibold cursor-pointer'
            }
            style={danger ? { background: 'var(--red)', color: '#fff' } : undefined}
          >
            {busy ? '处理中...' : confirmLabel}
          </button>
        </>
      }
    >
      <p className="text-[13px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
        {description}
      </p>
    </Modal>
  )
}
