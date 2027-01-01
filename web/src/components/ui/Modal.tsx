import { useEffect, useId, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

interface ModalProps {
  open: boolean
  onClose: () => void
  title: string
  subtitle?: string
  maxWidth?: number
  /** 'any' allows Esc + backdrop click; 'closerequest' allows Esc only; 'none' requires explicit button */
  closedBy?: 'any' | 'closerequest' | 'none'
  hideHeader?: boolean
  footer?: ReactNode
  children: ReactNode
}

function isOutsideDialog(e: PointerEvent, dialog: HTMLDialogElement): boolean {
  const r = dialog.getBoundingClientRect()
  return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
}

export function Modal({
  open,
  onClose,
  title,
  subtitle,
  maxWidth = 560,
  closedBy = 'any',
  hideHeader = false,
  footer,
  children,
}: ModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return

    if (open) {
      if (!dialog.open) {
        try {
          dialog.showModal()
        } catch {
          dialog.setAttribute('open', '')
        }
      }
    } else if (dialog.open) {
      dialog.close()
    }
  }, [open])

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return

    const handleClose = () => {
      // Clear stale returnValue per modern-web-guidance
      dialog.returnValue = ''
      onCloseRef.current()
    }

    const handleCancel = (e: Event) => {
      if (closedBy === 'none') {
        e.preventDefault()
      }
    }

    dialog.addEventListener('close', handleClose)
    dialog.addEventListener('cancel', handleCancel)

    // Progressive-enhancement fallback where HTMLDialogElement.prototype.closedBy is missing
    let cleanupFallback: (() => void) | undefined
    if (closedBy === 'any' && !('closedBy' in HTMLDialogElement.prototype)) {
      let pressedOutside = false
      const onDown = (e: PointerEvent) => {
        pressedOutside = isOutsideDialog(e, dialog)
      }
      const onUp = (e: PointerEvent) => {
        if (pressedOutside && isOutsideDialog(e, dialog)) {
          dialog.close()
        }
        pressedOutside = false
      }
      dialog.addEventListener('pointerdown', onDown)
      dialog.addEventListener('pointerup', onUp)
      cleanupFallback = () => {
        dialog.removeEventListener('pointerdown', onDown)
        dialog.removeEventListener('pointerup', onUp)
      }
    }

    return () => {
      dialog.removeEventListener('close', handleClose)
      dialog.removeEventListener('cancel', handleCancel)
      cleanupFallback?.()
    }
  }, [closedBy])

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      // React passes unknown attrs verbatim; keep closedby lowercase for native spec
      {...({ closedby: closedBy } as Record<string, string>)}
      className="council-dialog"
      style={{ '--dialog-max-w': `${maxWidth}px` } as React.CSSProperties}
    >
      {!hideHeader ? (
        <div
          className="flex items-start justify-between gap-4 px-6 py-4 border-b shrink-0"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          <div className="min-w-0">
            <h1
              id={titleId}
              className="text-[16px] font-semibold leading-snug tracking-[-0.01em] truncate"
              style={{ color: 'var(--text-primary)' }}
            >
              {title}
            </h1>
            {subtitle && (
              <p className="text-[12.5px] mt-1 leading-snug" style={{ color: 'var(--text-secondary)' }}>
                {subtitle}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={() => dialogRef.current?.close()}
            aria-label="关闭窗口"
            className="p-1.5 -mr-1 -mt-0.5 rounded-lg shrink-0 transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-secondary)' }}
          >
            <X size={16} />
          </button>
        </div>
      ) : (
        <h1 id={titleId} className="sr-only">
          {title}
        </h1>
      )}

      <div className="flex-1 overflow-y-auto scroller px-6 py-5">{children}</div>

      {footer && (
        <div
          className="flex items-center justify-end gap-2.5 px-6 py-3.5 border-t shrink-0"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
        >
          {footer}
        </div>
      )}
    </dialog>
  )
}
