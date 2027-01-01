import {
  useEffect,
  useLayoutEffect,
  useRef,
  type ComponentType,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'

export type ContextMenuEntry =
  | {
      type: 'item'
      id: string
      label: string
      icon?: ComponentType<{ size?: number; className?: string }>
      hint?: string
      danger?: boolean
      disabled?: boolean
      active?: boolean
      onSelect: () => void | Promise<void>
    }
  | { type: 'separator'; id: string }
  | { type: 'label'; id: string; text: string }

interface ContextMenuProps {
  open: boolean
  nonce: number
  x?: number
  y?: number
  anchorRect?: DOMRect | null
  ariaLabel: string
  entries: ContextMenuEntry[]
  onClose: () => void
  returnFocusTo?: HTMLElement | null
}

function hasNativePopover(): boolean {
  return (
    typeof HTMLElement !== 'undefined' &&
    'popover' in HTMLElement.prototype &&
    typeof HTMLElement.prototype.showPopover === 'function'
  )
}

function hasNativeFocusGroup(): boolean {
  return typeof HTMLElement !== 'undefined' && 'focusGroup' in HTMLElement.prototype
}

export function ContextMenu({
  open,
  nonce,
  x,
  y,
  anchorRect,
  ariaLabel,
  entries,
  onClose,
  returnFocusTo,
}: ContextMenuProps) {
  const supportsPopover = hasNativePopover()
  const supportsFocusGroup = hasNativeFocusGroup()

  const popoverRef = useRef<HTMLDivElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const onCloseRef = useRef(onClose)
  const returnFocusRef = useRef(returnFocusTo)
  const openRef = useRef(open)
  const closedByKeyRef = useRef(false)
  const cachedEntriesRef = useRef<ContextMenuEntry[]>(entries)

  onCloseRef.current = onClose
  returnFocusRef.current = returnFocusTo

  if (open && entries.length > 0) {
    cachedEntriesRef.current = entries
  }
  const renderedEntries = open ? entries : cachedEntriesRef.current

  useLayoutEffect(() => {
    openRef.current = open
    const el = popoverRef.current
    if (!el) return

    if (!open) {
      if (supportsPopover) {
        try {
          if (el.matches(':popover-open')) {
            el.hidePopover()
          }
        } catch {
          // ignore
        }
      }
      return
    }

    closedByKeyRef.current = false

    if (supportsPopover) {
      try {
        if (!el.matches(':popover-open')) {
          el.showPopover()
        }
      } catch {
        // ignore if already open or detached
      }
    }

    // Reset previous inline coordinates before measuring intrinsic menu size.
    el.style.left = '0px'
    el.style.top = '0px'

    const pad = 8
    const vw = window.innerWidth
    const vh = window.innerHeight
    const w = el.offsetWidth || el.getBoundingClientRect().width || 196
    const h = el.offsetHeight || el.getBoundingClientRect().height || 120

    let left = pad
    let top = pad
    let origin = 'top left'

    if (anchorRect) {
      let flipX = false
      let flipY = false
      left = anchorRect.right - w
      if (left < pad) {
        left = anchorRect.left
        flipX = true
      }
      left = Math.max(pad, Math.min(left, vw - w - pad))

      top = anchorRect.bottom + 6
      if (top + h > vh - pad && anchorRect.top - 6 - h >= pad) {
        top = anchorRect.top - 6 - h
        flipY = true
      } else {
        top = Math.max(pad, Math.min(top, vh - h - pad))
      }

      origin = `${flipY ? 'bottom' : 'top'} ${flipX ? 'left' : 'right'}`
    } else {
      const px = typeof x === 'number' ? x : pad
      const py = typeof y === 'number' ? y : pad
      let flipX = false
      let flipY = false

      left = px
      if (left + w > vw - pad && px - w >= pad) {
        left = px - w
        flipX = true
      }
      left = Math.max(pad, Math.min(left, vw - w - pad))

      top = py
      if (top + h > vh - pad && py - h >= pad) {
        top = py - h
        flipY = true
      }
      top = Math.max(pad, Math.min(top, vh - h - pad))

      origin = `${flipY ? 'bottom' : 'top'} ${flipX ? 'right' : 'left'}`
    }

    el.style.left = `${Math.round(left)}px`
    el.style.top = `${Math.round(top)}px`
    el.style.setProperty('--menu-origin', origin)

    const openedFromPointer = !anchorRect && typeof x === 'number' && typeof y === 'number'
    const menuEl = menuRef.current
    if (!menuEl) return

    if (openedFromPointer) {
      menuEl.focus({ preventScroll: true })
    } else {
      const firstItem = getEnabledItems(menuEl)[0]
      if (firstItem) {
        firstItem.focus({ preventScroll: true })
      } else {
        menuEl.focus({ preventScroll: true })
      }
    }
  }, [open, nonce, x, y, anchorRect, supportsPopover])

  // Native popover light-dismiss / toggle synchronization
  useEffect(() => {
    const el = popoverRef.current
    if (!el || !supportsPopover) return

    const handleToggle = (e: Event) => {
      const te = e as Event & { newState?: string }
      if (te.newState === 'closed' && openRef.current) {
        openRef.current = false
        const shouldRestore = closedByKeyRef.current
        closedByKeyRef.current = false
        onCloseRef.current()
        if (shouldRestore) {
          requestAnimationFrame(() => {
            returnFocusRef.current?.focus({ preventScroll: true })
          })
        }
      }
    }

    el.addEventListener('toggle', handleToggle)
    return () => {
      el.removeEventListener('toggle', handleToggle)
    }
  }, [supportsPopover])

  // Close on outside click in non-popover fallback mode, and on viewport resize/scroll while open
  useEffect(() => {
    if (!open) return

    const closeMenu = () => {
      if (!openRef.current) return
      openRef.current = false
      if (supportsPopover) {
        try {
          if (popoverRef.current?.matches(':popover-open')) {
            popoverRef.current.hidePopover()
          }
        } catch {
          // ignore
        }
      }
      onCloseRef.current()
    }

    const handleResize = () => closeMenu()
    const handleScroll = (e: Event) => {
      if (popoverRef.current && popoverRef.current.contains(e.target as Node)) return
      closeMenu()
    }

    window.addEventListener('resize', handleResize)
    window.addEventListener('scroll', handleScroll, true)

    let cleanupPointerDown: (() => void) | undefined
    if (!supportsPopover) {
      const handlePointerDown = (e: PointerEvent) => {
        if (popoverRef.current?.contains(e.target as Node)) return
        closeMenu()
      }
      document.addEventListener('pointerdown', handlePointerDown, true)
      cleanupPointerDown = () => {
        document.removeEventListener('pointerdown', handlePointerDown, true)
      }
    }

    return () => {
      window.removeEventListener('resize', handleResize)
      window.removeEventListener('scroll', handleScroll, true)
      cleanupPointerDown?.()
    }
  }, [open, supportsPopover])

  const hideAndClose = (restoreFocus: boolean) => {
    closedByKeyRef.current = restoreFocus
    if (supportsPopover) {
      const el = popoverRef.current
      try {
        if (el?.matches(':popover-open')) {
          el.hidePopover()
          return
        }
      } catch {
        // fall through to manual close
      }
    }
    openRef.current = false
    closedByKeyRef.current = false
    onCloseRef.current()
    if (restoreFocus) {
      requestAnimationFrame(() => {
        returnFocusRef.current?.focus({ preventScroll: true })
      })
    }
  }

  const handleKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      hideAndClose(true)
      return
    }

    if (e.key === 'Tab') {
      hideAndClose(false)
      return
    }

    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return

    const menuEl = menuRef.current
    if (!menuEl) return
    const items = getEnabledItems(menuEl)
    if (items.length === 0) return

    const current = items.indexOf(document.activeElement as HTMLButtonElement)
    const shouldHandle = !supportsFocusGroup || current < 0 || e.key === 'Home' || e.key === 'End'
    if (!shouldHandle) return

    let next = 0
    if (e.key === 'Home') {
      next = 0
    } else if (e.key === 'End') {
      next = items.length - 1
    } else if (current < 0) {
      next = e.key === 'ArrowUp' ? items.length - 1 : 0
    } else {
      next = (current + (e.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length
    }

    e.preventDefault()
    e.stopPropagation()
    items[next].focus({ preventScroll: true })
  }

  if (!supportsPopover && !open) {
    return null
  }

  const content = (
    <div
      ref={menuRef}
      tabIndex={-1}
      {...({ focusgroup: 'menu nomemory' } as Record<string, string>)}
      {...(!supportsFocusGroup ? { role: 'menu' } : {})}
      aria-label={ariaLabel}
      className="council-context-menu-list"
      onKeyDown={handleKeyDown}
    >
      {renderedEntries.map((entry) => {
        if (entry.type === 'separator') {
          return <hr key={entry.id} aria-hidden="true" className="council-context-menu-sep" />
        }
        if (entry.type === 'label') {
          return (
            <div key={entry.id} className="council-context-menu-label" role="presentation">
              {entry.text}
            </div>
          )
        }
        const Icon = entry.icon
        return (
          <button
            key={entry.id}
            type="button"
            data-context-menu-item=""
            data-danger={entry.danger ? 'true' : undefined}
            data-active={entry.active ? 'true' : undefined}
            disabled={entry.disabled}
            {...(!supportsFocusGroup ? { role: 'menuitem' } : {})}
            className="council-context-menu-item"
            onPointerMove={(e) => {
              if (!entry.disabled && document.activeElement !== e.currentTarget) {
                e.currentTarget.focus({ preventScroll: true })
              }
            }}
            onClick={() => {
              if (entry.disabled) return
              openRef.current = false
              closedByKeyRef.current = false
              if (supportsPopover) {
                try {
                  popoverRef.current?.hidePopover()
                } catch {
                  // ignore
                }
              }
              onCloseRef.current()
              void entry.onSelect()
            }}
          >
            <span className="w-4 h-4 flex items-center justify-center shrink-0" aria-hidden="true">
              {Icon ? <Icon size={14} /> : null}
            </span>
            <span className="flex-1 text-left truncate">{entry.label}</span>
            {entry.hint && (
              <span className="ml-auto text-[11px] opacity-60 pl-3 shrink-0" aria-hidden="true">
                {entry.hint}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )

  if (!supportsPopover) {
    return (
      <div
        ref={popoverRef}
        className="council-context-menu-fallback"
        onContextMenu={(e) => e.preventDefault()}
      >
        {content}
      </div>
    )
  }

  return (
    <div
      ref={popoverRef}
      {...({ popover: 'auto' } as Record<string, string>)}
      className="council-context-menu"
      onContextMenu={(e) => e.preventDefault()}
    >
      {content}
    </div>
  )
}

function getEnabledItems(menu: HTMLElement): HTMLButtonElement[] {
  return Array.from(menu.querySelectorAll<HTMLButtonElement>('button[data-context-menu-item]')).filter(
    (item) => !item.disabled && item.getAttribute('aria-disabled') !== 'true',
  )
}
