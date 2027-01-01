import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react'

export interface ToastItem {
  id: string
  kind: 'info' | 'success' | 'error'
  text: string
}

export function ToastStack({
  toasts,
  onDismiss,
}: {
  toasts: ToastItem[]
  onDismiss: (id: string) => void
}) {
  if (toasts.length === 0) return null
  return (
    <div
      className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-[360px] pointer-events-none"
      aria-live="polite"
      aria-atomic="false"
    >
      {toasts.map((t) => {
        const Icon =
          t.kind === 'success' ? CheckCircle2 : t.kind === 'error' ? AlertCircle : Info
        const color =
          t.kind === 'success' ? 'var(--accent)' : t.kind === 'error' ? 'var(--red)' : 'var(--blue)'
        return (
          <div
            key={t.id}
            className="council-toast pointer-events-auto flex items-start gap-2.5 pl-3.5 pr-2.5 py-2.5 rounded-xl border text-[13px] leading-snug"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--border-strong)',
              boxShadow: 'var(--shadow-md)',
              color: 'var(--text-primary)',
            }}
          >
            <Icon size={15} className="shrink-0 mt-[2px]" style={{ color }} />
            <span className="flex-1 break-words">{t.text}</span>
            <button
              type="button"
              onClick={() => onDismiss(t.id)}
              aria-label="关闭通知"
              className="p-0.5 rounded-md hover:bg-[var(--bg-hover)] cursor-pointer shrink-0 transition-colors"
              style={{ color: 'var(--text-muted)' }}
            >
              <X size={13} />
            </button>
          </div>
        )
      })}
    </div>
  )
}
