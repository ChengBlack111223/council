import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from 'react'
import { createPortal } from 'react-dom'
import {
  Check,
  ChevronDown,
  ChevronRight,
  RefreshCw,
  Search,
  Settings,
  Star,
  X,
} from 'lucide-react'
import type { ProviderSpec } from '../../types'
import {
  COMPANY_META,
  COMPANY_ORDER,
  STARRED_MODELS_EVENT,
  buildModelGroups,
  formatModelWithEffort,
  inferModelCompany,
  inferModelIconSlug,
  isGroupStarred,
  loadStarredModelKeys,
  toggleStarredModelKey,
  type ModelCompanyId,
  type ModelEffortOption,
  type ModelGroupItem,
  type ProviderCompanyId,
} from '../../modelCatalog'
import { CompanyIcon } from './CompanyIcon'

export interface ModelSelectionValue {
  driverId: string
  model: string
  effort?: string
}

export interface ModelSelectedPayload {
  driverId: string
  model: string
  effort?: string
  displayName: string
  providerName: string
}

export interface ModelTogglePayload extends ModelSelectedPayload {
  key: string
  company: ProviderCompanyId
}

interface ModelPickerBaseProps {
  providers: ProviderSpec[]
  restrictDriverId?: string
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  refreshingProviders?: boolean
}

type ModelPickerModeProps =
  | {
      mode: 'single'
      value?: ModelSelectionValue
      onSelect: (item: ModelSelectedPayload) => void
    }
  | {
      mode: 'multi'
      selectedKeys: Set<string>
      onToggle: (item: ModelTogglePayload) => void
    }

export type ModelPickerPanelProps = ModelPickerBaseProps &
  ModelPickerModeProps & {
    maxHeight?: number | string
    className?: string
    autoFocusSearch?: boolean
    onRequestClose?: () => void
    externalQuery?: string
    onExternalQueryChange?: (q: string) => void
    hideSearchBar?: boolean
  }

export type ModelPickerPopoverProps = ModelPickerBaseProps &
  ModelPickerModeProps & {
    placeholder?: string
    compact?: boolean
    disabled?: boolean
    className?: string
    buttonClassName?: string
    ariaLabel?: string
    align?: 'left' | 'right'
  }

export type ModelPickerComboboxProps = ModelPickerBaseProps &
  ModelPickerModeProps & {
    placeholder?: string
    disabled?: boolean
    className?: string
    ariaLabel?: string
    align?: 'left' | 'right'
  }

function useStarredKeys() {
  const [starred, setStarred] = useState<Set<string>>(() => loadStarredModelKeys())

  useEffect(() => {
    const sync = () => setStarred(loadStarredModelKeys())
    window.addEventListener(STARRED_MODELS_EVENT, sync)
    window.addEventListener('storage', sync)
    return () => {
      window.removeEventListener(STARRED_MODELS_EVENT, sync)
      window.removeEventListener('storage', sync)
    }
  }, [])

  const toggle = useCallback((key: string) => {
    setStarred((prev) => toggleStarredModelKey(prev, key))
  }, [])

  return { starred, toggle }
}

interface CompanySection {
  id: ModelCompanyId
  label: string
  items: ModelGroupItem[]
}

interface HoveredFlyoutState {
  group: ModelGroupItem
  rowRect: DOMRect
  panelRect: DOMRect
}

const FLYOUT_WIDTH = 188
const FLYOUT_CLOSE_DELAY_MS = 140

function getViewportScale(): number {
  if (typeof window === 'undefined' || typeof document === 'undefined') return 1
  const raw = Number.parseFloat(getComputedStyle(document.documentElement).zoom || '1')
  return Number.isFinite(raw) && raw > 0 ? raw : 1
}

function useTopLayerPopover(ref: React.RefObject<HTMLElement | null>, active: boolean) {
  useLayoutEffect(() => {
    const el = ref.current as (HTMLElement & { showPopover?: () => void; hidePopover?: () => void }) | null
    if (!active || !el || typeof el.showPopover !== 'function') return
    try {
      el.showPopover()
    } catch {
      // Already open or unsupported in environment.
    }
    return () => {
      try {
        el.hidePopover?.()
      } catch {
        // Ignore if already hidden or detached.
      }
    }
  }, [ref, active])
}

export function ModelPickerPanel(props: ModelPickerPanelProps) {
  const {
    providers,
    restrictDriverId,
    onOpenSettings,
    onRefreshProviders,
    refreshingProviders = false,
    maxHeight = 360,
    className = '',
    autoFocusSearch = false,
    onRequestClose,
    externalQuery,
    onExternalQueryChange,
    hideSearchBar = false,
  } = props

  const [internalQuery, setInternalQuery] = useState('')
  const isQueryControlled = externalQuery !== undefined
  const query = isQueryControlled ? externalQuery : internalQuery
  const setQuery = useCallback(
    (next: string) => {
      if (isQueryControlled) {
        onExternalQueryChange?.(next)
      } else {
        setInternalQuery(next)
      }
    },
    [isQueryControlled, onExternalQueryChange],
  )

  const [localRefreshing, setLocalRefreshing] = useState(false)
  const isRefreshing = Boolean(refreshingProviders || localRefreshing)

  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  const [activeCompany, setActiveCompany] = useState<ModelCompanyId | null>(null)
  const [hoveredFlyout, setHoveredFlyout] = useState<HoveredFlyoutState | null>(null)
  const [portalTarget, setPortalTarget] = useState<HTMLElement>(() => document.body)
  const { starred, toggle: toggleStar } = useStarredKeys()

  const panelRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const flyoutRef = useRef<HTMLDivElement>(null)
  const sectionRefs = useRef<Map<ModelCompanyId, HTMLDivElement>>(new Map())
  const scrollLockUntilRef = useRef<number>(0)
  const closeTimerRef = useRef<number | null>(null)

  const clearCloseTimer = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = null
    }
  }, [])

  const scheduleCloseFlyout = useCallback(() => {
    clearCloseTimer()
    closeTimerRef.current = window.setTimeout(() => {
      setHoveredFlyout(null)
      closeTimerRef.current = null
    }, FLYOUT_CLOSE_DELAY_MS)
  }, [clearCloseTimer])

  const closeFlyoutNow = useCallback(() => {
    clearCloseTimer()
    setHoveredFlyout(null)
  }, [clearCloseTimer])

  useEffect(() => () => clearCloseTimer(), [clearCloseTimer])

  useEffect(() => {
    if (isQueryControlled) {
      closeFlyoutNow()
    }
  }, [externalQuery, isQueryControlled, closeFlyoutNow])

  const handleRefresh = useCallback(async () => {
    if (!onRefreshProviders || isRefreshing) return
    closeFlyoutNow()
    setLocalRefreshing(true)
    try {
      await onRefreshProviders()
    } finally {
      setLocalRefreshing(false)
    }
  }, [onRefreshProviders, isRefreshing, closeFlyoutNow])

  // Close flyout on Escape before enclosing popover/combobox/dialog handles it.
  useEffect(() => {
    if (!hoveredFlyout) return
    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        closeFlyoutNow()
      }
    }
    const onResize = () => closeFlyoutNow()
    document.addEventListener('keydown', onKeyDownCapture, true)
    window.addEventListener('resize', onResize)
    return () => {
      document.removeEventListener('keydown', onKeyDownCapture, true)
      window.removeEventListener('resize', onResize)
    }
  }, [hoveredFlyout, closeFlyoutNow])

  useEffect(() => {
    if (!autoFocusSearch || hideSearchBar) return
    const id = window.setTimeout(() => searchInputRef.current?.focus(), 0)
    return () => window.clearTimeout(id)
  }, [autoFocusSearch, hideSearchBar])

  const groups = useMemo(
    () => buildModelGroups(providers, { restrictDriverId }),
    [providers, restrictDriverId],
  )

  const trimmedQuery = query.trim()
  const lowerQuery = trimmedQuery.toLowerCase()

  const filteredGroups = useMemo(() => {
    if (!lowerQuery) return groups
    return groups.filter((group) => {
      const meta = COMPANY_META[group.company]
      if (group.baseDisplayName.toLowerCase().includes(lowerQuery)) return true
      if (group.providerName.toLowerCase().includes(lowerQuery)) return true
      if (group.driverId.toLowerCase().includes(lowerQuery)) return true
      if (group.searchableModelIds.some((id) => id.toLowerCase().includes(lowerQuery))) return true
      if (group.efforts.some((opt) => opt.label.toLowerCase().includes(lowerQuery))) return true
      if (meta.label.toLowerCase().includes(lowerQuery)) return true
      return meta.searchAliases.some((a) => a.toLowerCase().includes(lowerQuery))
    })
  }, [groups, lowerQuery])

  const sections = useMemo<CompanySection[]>(() => {
    const result: CompanySection[] = []

    const starredItems = filteredGroups.filter((group) => isGroupStarred(group, starred))
    if (starredItems.length > 0) {
      result.push({
        id: 'starred',
        label: COMPANY_META.starred.label,
        items: starredItems,
      })
    }

    const byCompany = new Map<ProviderCompanyId, ModelGroupItem[]>()
    for (const group of filteredGroups) {
      const list = byCompany.get(group.company)
      if (list) list.push(group)
      else byCompany.set(group.company, [group])
    }

    for (const cid of COMPANY_ORDER) {
      const list = byCompany.get(cid)
      if (list && list.length > 0) {
        result.push({
          id: cid,
          label: COMPANY_META[cid].label,
          items: list,
        })
      }
    }

    return result
  }, [filteredGroups, starred])

  useEffect(() => {
    if (sections.length === 0) {
      setActiveCompany(null)
      return
    }
    if (!activeCompany || !sections.some((s) => s.id === activeCompany)) {
      setActiveCompany(sections[0].id)
    }
  }, [sections, activeCompany])

  const updateActiveOnScroll = useCallback(() => {
    closeFlyoutNow()
    if (Date.now() < scrollLockUntilRef.current) return
    const container = listRef.current
    if (!container || sections.length === 0) return

    const top = container.scrollTop + 28
    let current: ModelCompanyId = sections[0].id
    for (const sec of sections) {
      const el = sectionRefs.current.get(sec.id)
      if (!el) continue
      if (el.offsetTop <= top) {
        current = sec.id
      } else {
        break
      }
    }
    setActiveCompany((prev) => (prev === current ? prev : current))
  }, [sections, closeFlyoutNow])

  const jumpToCompany = (cid: ModelCompanyId) => {
    closeFlyoutNow()
    setCollapsed((prev) => (prev[cid] ? { ...prev, [cid]: false } : prev))
    setActiveCompany(cid)
    scrollLockUntilRef.current = Date.now() + 500
    requestAnimationFrame(() => {
      const el = sectionRefs.current.get(cid)
      const container = listRef.current
      if (!el || !container) return
      const targetTop = Math.max(0, el.offsetTop - 4)
      container.scrollTo({ top: targetTop, behavior: 'smooth' })
    })
  }

  const toggleSectionCollapse = (cid: ModelCompanyId) => {
    closeFlyoutNow()
    setCollapsed((prev) => ({ ...prev, [cid]: !prev[cid] }))
  }

  const isOptionSelected = useCallback(
    (opt: ModelEffortOption): boolean => {
      if (props.mode === 'multi') {
        return props.selectedKeys.has(opt.key)
      }
      if (!props.value) return false
      return (
        props.value.driverId === opt.driverId &&
        (props.value.model || '') === opt.modelId &&
        (props.value.effort || '').trim().toLowerCase() === (opt.effort || '').trim().toLowerCase()
      )
    },
    [props],
  )

  const getSelectedOptionsInGroup = useCallback(
    (group: ModelGroupItem): ModelEffortOption[] => {
      if (group.efforts.length === 0) {
        return isOptionSelected(group.defaultOption) ? [group.defaultOption] : []
      }
      return group.efforts.filter((opt) => isOptionSelected(opt))
    },
    [isOptionSelected],
  )

  const handleSelectOption = (group: ModelGroupItem, opt: ModelEffortOption) => {
    if (props.mode === 'multi') {
      props.onToggle({
        key: opt.key,
        driverId: opt.driverId,
        model: opt.modelId,
        effort: opt.effort,
        displayName: opt.fullDisplayName,
        providerName: group.providerName,
        company: group.company,
      })
      return
    }
    props.onSelect({
      driverId: opt.driverId,
      model: opt.modelId,
      effort: opt.effort,
      displayName: opt.fullDisplayName,
      providerName: group.providerName,
    })
    closeFlyoutNow()
    onRequestClose?.()
  }

  const handleSelectGroupRow = (group: ModelGroupItem) => {
    if (props.mode === 'multi') {
      const selectedInGroup = getSelectedOptionsInGroup(group)
      if (selectedInGroup.length > 0) {
        for (const opt of selectedInGroup) {
          handleSelectOption(group, opt)
        }
      } else {
        handleSelectOption(group, group.defaultOption)
      }
      return
    }
    handleSelectOption(group, group.defaultOption)
  }

  const openFlyoutForRow = (group: ModelGroupItem, rowEl: HTMLElement | null) => {
    clearCloseTimer()
    if (group.efforts.length < 2 || !rowEl || !panelRef.current) {
      setHoveredFlyout(null)
      return
    }
    const enclosingDialog = panelRef.current.closest('dialog[open]') as HTMLElement | null
    setPortalTarget(enclosingDialog || document.body)
    setHoveredFlyout({
      group,
      rowRect: rowEl.getBoundingClientRect(),
      panelRect: panelRef.current.getBoundingClientRect(),
    })
  }

  const panelStyle: CSSProperties = {
    background: 'var(--bg-surface)',
    borderColor: 'var(--border-strong)',
    height: typeof maxHeight === 'number' ? `${maxHeight}px` : maxHeight,
    maxHeight: typeof maxHeight === 'number' ? `${maxHeight}px` : maxHeight,
  }

  const flyoutStyle = useMemo<CSSProperties | null>(() => {
    if (!hoveredFlyout) return null
    const { group, rowRect, panelRect } = hoveredFlyout
    const scale = getViewportScale()
    const vw = window.innerWidth / scale
    const vh = window.innerHeight / scale
    const panelRight = panelRect.right / scale
    const panelLeft = panelRect.left / scale
    const rowTop = rowRect.top / scale
    const margin = 8
    const estimatedHeight = 32 + group.efforts.length * 32 + 12

    let left = panelRight + 4
    if (left + FLYOUT_WIDTH > vw - margin) {
      const flipLeft = panelLeft - FLYOUT_WIDTH - 4
      left = flipLeft >= margin ? flipLeft : Math.max(margin, vw - FLYOUT_WIDTH - margin)
    }

    let top = rowTop - 6
    top = Math.max(margin, Math.min(vh - estimatedHeight - margin, top))

    return {
      position: 'fixed',
      top,
      left,
      width: FLYOUT_WIDTH,
      maxHeight: vh - margin * 2,
      zIndex: 10000,
    }
  }, [hoveredFlyout])

  useTopLayerPopover(flyoutRef, Boolean(hoveredFlyout && flyoutStyle))

  const flyoutNode =
    hoveredFlyout && flyoutStyle
      ? createPortal(
          <div
            ref={flyoutRef}
            {...({ popover: 'manual' } as Record<string, string>)}
            data-model-picker-portal="true"
            data-model-picker-flyout="true"
            role="menu"
            aria-label={`${hoveredFlyout.group.baseDisplayName} 推理强度`}
            onMouseEnter={clearCloseTimer}
            onMouseLeave={scheduleCloseFlyout}
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
            className="council-picker-popover"
            style={flyoutStyle}
          >
            <div
              className="rounded-xl border overflow-y-auto scroller p-1.5 space-y-0.5"
              style={{
                maxHeight: flyoutStyle.maxHeight,
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-strong)',
                boxShadow: 'var(--shadow-md)',
              }}
            >
              <div
                className="px-2 py-1 text-[10.5px] font-semibold flex items-center justify-between"
                style={{ color: 'var(--text-muted)' }}
              >
                <span>推理强度</span>
                <span className="truncate max-w-[84px] font-normal">
                  {hoveredFlyout.group.baseDisplayName}
                </span>
              </div>
              {hoveredFlyout.group.efforts.map((opt) => {
                const selected = isOptionSelected(opt)
                return (
                  <button
                    key={opt.key}
                    type="button"
                    role="menuitemcheckbox"
                    aria-checked={selected}
                    onClick={(e) => {
                      e.stopPropagation()
                      handleSelectOption(hoveredFlyout.group, opt)
                    }}
                    className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-left cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                    style={{
                      background: selected ? 'var(--accent-soft)' : undefined,
                    }}
                  >
                    <span
                      className="text-[12px] font-medium flex-1 truncate"
                      style={{ color: selected ? 'var(--accent)' : 'var(--text-primary)' }}
                    >
                      {opt.label}
                    </span>
                    {opt.hint && (
                      <span className="text-[10.5px] shrink-0" style={{ color: 'var(--text-muted)' }}>
                        {opt.hint}
                      </span>
                    )}
                    {selected && (
                      <Check size={13} className="shrink-0" style={{ color: 'var(--accent)' }} />
                    )}
                  </button>
                )
              })}
            </div>
          </div>,
          portalTarget,
        )
      : null

  return (
    <div
      ref={panelRef}
      className={`flex flex-col rounded-xl border overflow-hidden ${className}`}
      style={panelStyle}
      onMouseLeave={scheduleCloseFlyout}
    >
      {/* Top search bar */}
      {!hideSearchBar && (
        <div
          className="flex items-center gap-1.5 px-2.5 h-[40px] border-b shrink-0"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
        >
          <Search size={14} className="shrink-0" style={{ color: 'var(--text-muted)' }} />
          <input
            ref={searchInputRef}
            type="text"
            value={query}
            onChange={(e) => {
              closeFlyoutNow()
              setQuery(e.target.value)
            }}
            placeholder="搜索可用模型..."
            aria-label="搜索可用模型"
            className="flex-1 min-w-0 bg-transparent border-0 outline-none focus-visible:outline-none text-[12.5px]"
            style={{ color: 'var(--text-primary)' }}
          />
          {query && (
            <button
              type="button"
              onClick={() => {
                closeFlyoutNow()
                setQuery('')
                searchInputRef.current?.focus()
              }}
              aria-label="清除搜索"
              className="p-0.5 rounded-md cursor-pointer hover:bg-[var(--bg-hover)]"
              style={{ color: 'var(--text-muted)' }}
            >
              <X size={13} />
            </button>
          )}
          {onRefreshProviders && (
            <button
              type="button"
              disabled={isRefreshing}
              onClick={() => void handleRefresh()}
              title="立即扫描刷新可用模型"
              aria-label="立即扫描刷新可用模型"
              className="p-1 rounded-lg cursor-pointer hover:bg-[var(--bg-hover)] shrink-0 disabled:opacity-50"
              style={{ color: 'var(--text-secondary)' }}
            >
              <RefreshCw size={14} className={isRefreshing ? 'animate-spin' : undefined} />
            </button>
          )}
          {onOpenSettings && (
            <button
              type="button"
              onClick={() => {
                closeFlyoutNow()
                onRequestClose?.()
                onOpenSettings()
              }}
              title="打开模型与供应商设置"
              aria-label="打开模型与供应商设置"
              className="p-1 rounded-lg cursor-pointer hover:bg-[var(--bg-hover)] shrink-0"
              style={{ color: 'var(--text-secondary)' }}
            >
              <Settings size={14} />
            </button>
          )}
        </div>
      )}

      {/* Split body: company icon rail + scrollable sections */}
      <div className="flex flex-1 min-h-0">
        {/* Left vertical rail */}
        {sections.length > 0 && (
          <nav
            aria-label="按公司跳转"
            onMouseEnter={scheduleCloseFlyout}
            className="w-[46px] shrink-0 border-r overflow-y-auto scroller py-1.5 flex flex-col items-center gap-1"
            style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
          >
            {sections.map((sec) => {
              const active = activeCompany === sec.id
              return (
                <button
                  key={sec.id}
                  type="button"
                  onClick={() => jumpToCompany(sec.id)}
                  title={`${sec.label} (${sec.items.length})`}
                  aria-label={`${sec.label} (${sec.items.length})`}
                  aria-current={active ? 'true' : undefined}
                  className="relative w-[32px] h-[32px] rounded-lg flex items-center justify-center shrink-0 cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                  style={{
                    background: active ? 'var(--bg-active)' : 'transparent',
                    color: active ? 'var(--text-primary)' : 'var(--text-secondary)',
                  }}
                >
                  {active && (
                    <span
                      className="absolute -left-[6px] top-1.5 bottom-1.5 w-[2.5px] rounded-r-full"
                      style={{ background: 'var(--accent)' }}
                    />
                  )}
                  <CompanyIcon company={sec.id} size={18} />
                </button>
              )
            })}
          </nav>
        )}

        {/* Right scrollable list */}
        <div
          ref={listRef}
          onScroll={updateActiveOnScroll}
          className="flex-1 min-w-0 overflow-y-auto scroller px-1.5 py-1.5 space-y-1 relative"
        >
          {sections.length === 0 ? (
            <div
              className="h-full min-h-[140px] flex flex-col items-center justify-center gap-2.5 px-4 text-center text-[12px]"
              style={{ color: 'var(--text-muted)' }}
            >
              {lowerQuery ? (
                <>
                  <span>未找到匹配的可用模型</span>
                  <button
                    type="button"
                    onClick={() => setQuery('')}
                    className="text-[11.5px] cursor-pointer hover:underline"
                    style={{ color: 'var(--accent)' }}
                  >
                    清除搜索词
                  </button>
                </>
              ) : (
                <>
                  <span>暂未扫描到可用模型</span>
                  {(onRefreshProviders || onOpenSettings) && (
                    <div className="flex flex-wrap items-center justify-center gap-2">
                      {onRefreshProviders && (
                        <button
                          type="button"
                          disabled={isRefreshing}
                          onClick={() => void handleRefresh()}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border text-[11.5px] font-medium cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-50"
                          style={{
                            borderColor: 'var(--border-subtle)',
                            background: 'var(--bg-elevated)',
                            color: 'var(--text-primary)',
                          }}
                        >
                          <RefreshCw
                            size={12.5}
                            className={isRefreshing ? 'animate-spin' : undefined}
                          />
                          <span>立即扫描刷新</span>
                        </button>
                      )}
                      {onOpenSettings && (
                        <button
                          type="button"
                          onClick={() => {
                            closeFlyoutNow()
                            onRequestClose?.()
                            onOpenSettings()
                          }}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border text-[11.5px] font-medium cursor-pointer hover:bg-[var(--bg-hover)]"
                          style={{
                            borderColor: 'var(--accent)',
                            background: 'var(--accent-soft)',
                            color: 'var(--accent)',
                          }}
                        >
                          <Settings size={12.5} />
                          <span>前往设置登录</span>
                        </button>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          ) : (
            sections.map((sec) => {
              const isCollapsed = !lowerQuery && Boolean(collapsed[sec.id])
              return (
                <div
                  key={sec.id}
                  ref={(el) => {
                    if (el) sectionRefs.current.set(sec.id, el)
                    else sectionRefs.current.delete(sec.id)
                  }}
                  className="space-y-0.5"
                >
                  <button
                    type="button"
                    onMouseEnter={scheduleCloseFlyout}
                    onClick={() => toggleSectionCollapse(sec.id)}
                    aria-expanded={!isCollapsed}
                    className="w-full flex items-center gap-1.5 px-2 py-1.5 rounded-lg text-[11.5px] font-semibold cursor-pointer hover:bg-[var(--bg-hover)] sticky top-0 z-10"
                    style={{
                      background: 'var(--bg-surface)',
                      color: 'var(--text-secondary)',
                    }}
                  >
                    <CompanyIcon company={sec.id} size={15} />
                    <span className="truncate">{sec.label}</span>
                    <span
                      className="text-[10.5px] font-normal px-1.5 rounded-full"
                      style={{ background: 'var(--bg-chip)', color: 'var(--text-muted)' }}
                    >
                      {sec.items.length}
                    </span>
                    <span className="ml-auto shrink-0" style={{ color: 'var(--text-muted)' }}>
                      {isCollapsed ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
                    </span>
                  </button>

                  {!isCollapsed && (
                    <div className="space-y-0.5 pb-1">
                      {sec.items.map((group) => {
                        const selectedOpts = getSelectedOptionsInGroup(group)
                        const hasSelected = selectedOpts.length > 0
                        const hasEfforts = group.efforts.length >= 2
                        const isFlyoutOpen = hoveredFlyout?.group.groupKey === group.groupKey
                        const isStarred = isGroupStarred(group, starred)

                        const effortBadge =
                          hasEfforts && selectedOpts.length > 0
                            ? selectedOpts.length === 1
                              ? selectedOpts[0].label
                              : `${selectedOpts.length} 档`
                            : null

                        return (
                          <div
                            key={`${sec.id}-${group.groupKey}`}
                            role="option"
                            tabIndex={0}
                            aria-selected={hasSelected}
                            aria-haspopup={hasEfforts ? 'menu' : undefined}
                            aria-expanded={hasEfforts ? isFlyoutOpen : undefined}
                            onMouseEnter={(e) => openFlyoutForRow(group, e.currentTarget)}
                            onFocus={(e) => {
                              if (hasEfforts) openFlyoutForRow(group, e.currentTarget)
                            }}
                            onClick={() => handleSelectGroupRow(group)}
                            onKeyDown={(e) => {
                              if (e.key === 'ArrowRight' && hasEfforts) {
                                e.preventDefault()
                                openFlyoutForRow(group, e.currentTarget)
                              } else if (e.key === 'Enter' || e.key === ' ') {
                                e.preventDefault()
                                handleSelectGroupRow(group)
                              }
                            }}
                            title={
                              group.searchableModelIds.length > 0
                                ? `${group.baseDisplayName} (${group.searchableModelIds[0]})`
                                : group.baseDisplayName
                            }
                            className="group flex items-center gap-2 px-2 py-1.5 rounded-lg cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                            style={{
                              background: hasSelected
                                ? 'var(--accent-soft)'
                                : isFlyoutOpen
                                  ? 'var(--bg-hover)'
                                  : undefined,
                            }}
                          >
                            <CompanyIcon
                              company={group.company}
                              iconSlug={group.iconSlug}
                              size={18}
                            />
                            <span
                              className="flex-1 min-w-0 truncate text-[12.5px] font-medium"
                              style={{
                                color: hasSelected ? 'var(--accent)' : 'var(--text-primary)',
                              }}
                            >
                              {group.cleanDisplayName || group.baseDisplayName}
                            </span>

                            {effortBadge && (
                              <span
                                className="px-1.5 py-[1px] rounded text-[10px] font-medium shrink-0"
                                style={{
                                  background: 'var(--bg-surface)',
                                  color: 'var(--accent)',
                                }}
                              >
                                {effortBadge}
                              </span>
                            )}

                            {!restrictDriverId && (
                              <span
                                className="px-1.5 py-[1px] rounded text-[10px] shrink-0 max-w-[88px] truncate"
                                style={{
                                  background: 'var(--bg-chip)',
                                  color: 'var(--text-muted)',
                                }}
                              >
                                {group.providerName}
                              </span>
                            )}

                            {hasSelected && !hasEfforts && (
                              <Check
                                size={13.5}
                                className="shrink-0"
                                style={{ color: 'var(--accent)' }}
                              />
                            )}

                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation()
                                toggleStar(group.groupKey)
                              }}
                              aria-label={
                                isStarred
                                  ? `取消收藏 ${group.baseDisplayName}`
                                  : `收藏 ${group.baseDisplayName}`
                              }
                              title={isStarred ? '取消收藏' : '收藏到置顶'}
                              className="p-0.5 rounded shrink-0 cursor-pointer hover:bg-[var(--bg-chip)] transition-opacity"
                              style={{
                                opacity: isStarred ? 1 : 0.45,
                                color: isStarred ? 'var(--amber)' : 'var(--text-muted)',
                              }}
                            >
                              <Star
                                size={13}
                                fill={isStarred ? '#f59e0b' : 'none'}
                                stroke={isStarred ? '#f59e0b' : 'currentColor'}
                              />
                            </button>

                            {hasEfforts && (
                              <ChevronRight
                                size={13}
                                className="shrink-0 transition-opacity"
                                style={{
                                  color: isFlyoutOpen
                                    ? 'var(--text-primary)'
                                    : 'var(--text-muted)',
                                  opacity: isFlyoutOpen ? 1 : 0.55,
                                }}
                              />
                            )}
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>
      </div>

      {flyoutNode}
    </div>
  )
}

export function ModelPickerPopover(props: ModelPickerPopoverProps) {
  const {
    providers,
    restrictDriverId,
    onOpenSettings,
    onRefreshProviders,
    refreshingProviders = false,
    placeholder = '选择模型...',
    compact = false,
    disabled = false,
    className = '',
    buttonClassName = '',
    ariaLabel = '选择模型',
    align = 'left',
  } = props

  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const portalRef = useRef<HTMLDivElement>(null)
  const [portalTarget, setPortalTarget] = useState<HTMLElement>(() => document.body)
  const [coords, setCoords] = useState<{
    top: number
    left: number
    width: number
    height: number
  } | null>(null)

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current
    if (!trigger) return
    const scale = getViewportScale()
    const raw = trigger.getBoundingClientRect()
    const rect = {
      top: raw.top / scale,
      bottom: raw.bottom / scale,
      left: raw.left / scale,
      right: raw.right / scale,
      width: raw.width / scale,
    }
    const vw = window.innerWidth / scale
    const vh = window.innerHeight / scale
    const margin = 8
    const width = Math.min(420, Math.max(296, vw - margin * 2))
    const desiredHeight = 380
    const spaceBelow = vh - rect.bottom - margin - 6
    const spaceAbove = rect.top - margin - 6
    const openAbove = spaceBelow < 260 && spaceAbove > spaceBelow
    const availHeight = openAbove ? spaceAbove : spaceBelow
    const height = Math.max(220, Math.min(desiredHeight, availHeight))

    let top = openAbove ? rect.top - height - 6 : rect.bottom + 6
    top = Math.max(margin, Math.min(vh - height - margin, top))

    let left = align === 'right' ? rect.right - width : rect.left
    left = Math.max(margin, Math.min(vw - width - margin, left))

    setCoords({ top, left, width, height })
  }, [align])

  useTopLayerPopover(portalRef, Boolean(open && coords))

  const openPopover = () => {
    if (disabled) return
    const enclosingDialog = triggerRef.current?.closest('dialog[open]') as HTMLElement | null
    setPortalTarget(enclosingDialog || document.body)
    setOpen(true)
  }

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
  }, [open, updatePosition])

  useEffect(() => {
    if (!open) return
    const onResizeOrScroll = () => updatePosition()
    window.addEventListener('resize', onResizeOrScroll)
    window.addEventListener('scroll', onResizeOrScroll, true)

    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Element | null
      if (triggerRef.current?.contains(target)) return
      if (portalRef.current?.contains(target)) return
      if (target?.closest?.('[data-model-picker-portal="true"]')) return
      setOpen(false)
    }

    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (document.querySelector('[data-model-picker-flyout="true"]')) return
        e.preventDefault()
        e.stopPropagation()
        setOpen(false)
        triggerRef.current?.focus()
      }
    }

    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDownCapture, true)
    return () => {
      window.removeEventListener('resize', onResizeOrScroll)
      window.removeEventListener('scroll', onResizeOrScroll, true)
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDownCapture, true)
    }
  }, [open, updatePosition])

  const triggerMeta = useMemo(() => {
    if (props.mode === 'multi') {
      return {
        company: 'other' as ModelCompanyId,
        iconSlug: null as string | null,
        label: props.selectedKeys.size > 0 ? `已选 ${props.selectedKeys.size} 个模型` : placeholder,
        source: '',
        hasValue: props.selectedKeys.size > 0,
      }
    }
    const val = props.value
    if (!val || (!val.driverId && !val.model)) {
      return {
        company: 'other' as ModelCompanyId,
        iconSlug: null as string | null,
        label: placeholder,
        source: '',
        hasValue: false,
      }
    }
    const prov = providers.find((p) => p.id === val.driverId)
    const providerName = prov?.name || val.driverId
    const company = inferModelCompany(val.model, val.driverId, providerName)
    const displayName = formatModelWithEffort(val.model, val.effort, prov?.model_labels)
    return {
      company,
      iconSlug: inferModelIconSlug(val.model, company, val.driverId),
      label: displayName,
      source: restrictDriverId ? '' : providerName,
      hasValue: true,
    }
  }, [props, providers, placeholder, restrictDriverId])

  const popoverNode =
    open && coords
      ? createPortal(
          <div
            ref={portalRef}
            {...({ popover: 'manual' } as Record<string, string>)}
            className="council-picker-popover"
            data-model-picker-portal="true"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
            style={{
              position: 'fixed',
              top: coords.top,
              left: coords.left,
              width: coords.width,
              height: coords.height,
              zIndex: 9999,
              boxShadow: 'var(--shadow-md)',
              borderRadius: '12px',
            }}
          >
            {props.mode === 'single' ? (
              <ModelPickerPanel
                mode="single"
                providers={providers}
                restrictDriverId={restrictDriverId}
                value={props.value}
                onSelect={props.onSelect}
                onOpenSettings={onOpenSettings}
                onRefreshProviders={onRefreshProviders}
                refreshingProviders={refreshingProviders}
                maxHeight={coords.height}
                autoFocusSearch
                onRequestClose={() => setOpen(false)}
              />
            ) : (
              <ModelPickerPanel
                mode="multi"
                providers={providers}
                restrictDriverId={restrictDriverId}
                selectedKeys={props.selectedKeys}
                onToggle={props.onToggle}
                onOpenSettings={onOpenSettings}
                onRefreshProviders={onRefreshProviders}
                refreshingProviders={refreshingProviders}
                maxHeight={coords.height}
                autoFocusSearch
                onRequestClose={() => setOpen(false)}
              />
            )}
          </div>,
          portalTarget,
        )
      : null

  return (
    <div className={`inline-flex max-w-full ${className}`}>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel}
        onClick={(e) => {
          e.stopPropagation()
          if (open) setOpen(false)
          else openPopover()
        }}
        className={`w-full min-w-0 inline-flex items-center gap-1.5 border text-left cursor-pointer transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-50 disabled:cursor-not-allowed ${
          compact
            ? 'px-2 py-1 rounded-lg text-[11px]'
            : 'px-2.5 py-1.5 rounded-lg text-[12.5px]'
        } ${buttonClassName}`}
        style={{
          background: 'var(--bg-input)',
          borderColor: open ? 'var(--accent)' : 'var(--border-subtle)',
          color: triggerMeta.hasValue ? 'var(--text-primary)' : 'var(--text-muted)',
        }}
      >
        {triggerMeta.hasValue && (
          <CompanyIcon
            company={triggerMeta.company}
            iconSlug={triggerMeta.iconSlug}
            size={compact ? 13 : 16}
          />
        )}
        <span className="truncate font-medium min-w-0 flex-1">{triggerMeta.label}</span>
        {triggerMeta.source && (
          <span
            className="shrink-0 truncate max-w-[80px] text-[10px] px-1 py-[0.5px] rounded"
            style={{ background: 'var(--bg-chip)', color: 'var(--text-muted)' }}
          >
            {triggerMeta.source}
          </span>
        )}
        <ChevronDown
          size={compact ? 12 : 14}
          className="shrink-0"
          style={{ color: 'var(--text-muted)' }}
        />
      </button>
      {popoverNode}
    </div>
  )
}

export function ModelPickerCombobox(props: ModelPickerComboboxProps) {
  const {
    providers,
    restrictDriverId,
    onOpenSettings,
    onRefreshProviders,
    refreshingProviders = false,
    placeholder,
    disabled = false,
    className = '',
    ariaLabel = '搜索或选择可用模型',
    align = 'left',
  } = props

  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [localRefreshing, setLocalRefreshing] = useState(false)
  const isRefreshing = Boolean(refreshingProviders || localRefreshing)

  const containerRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const portalRef = useRef<HTMLDivElement>(null)
  const suppressFocusOpenRef = useRef(false)
  const [portalTarget, setPortalTarget] = useState<HTMLElement>(() => document.body)
  const [coords, setCoords] = useState<{
    top: number
    left: number
    width: number
    height: number
  } | null>(null)

  const selectedMeta = useMemo(() => {
    if (props.mode !== 'single') return null
    const val = props.value
    if (!val || !val.driverId || !val.model) return null
    const prov = providers.find((p) => p.id === val.driverId)
    const providerName = prov?.name || val.driverId
    const company = inferModelCompany(val.model, val.driverId, providerName)
    return {
      company,
      iconSlug: inferModelIconSlug(val.model, company, val.driverId),
      label: formatModelWithEffort(val.model, val.effort, prov?.model_labels),
      source: restrictDriverId ? '' : providerName,
    }
  }, [props, providers, restrictDriverId])

  const updatePosition = useCallback(() => {
    const anchor = containerRef.current
    if (!anchor) return
    const scale = getViewportScale()
    const raw = anchor.getBoundingClientRect()
    const rect = {
      top: raw.top / scale,
      bottom: raw.bottom / scale,
      left: raw.left / scale,
      right: raw.right / scale,
      width: raw.width / scale,
    }
    const vw = window.innerWidth / scale
    const vh = window.innerHeight / scale
    const margin = 8
    const maxW = Math.max(240, vw - margin * 2)
    const width = Math.min(maxW, Math.max(rect.width, Math.min(420, maxW)))
    const desiredHeight = 360
    const spaceBelow = vh - rect.bottom - margin - 6
    const spaceAbove = rect.top - margin - 6
    const openAbove = spaceBelow < 240 && spaceAbove > spaceBelow
    const availHeight = openAbove ? spaceAbove : spaceBelow
    const height = Math.max(200, Math.min(desiredHeight, availHeight))

    let top = openAbove ? rect.top - height - 6 : rect.bottom + 6
    top = Math.max(margin, Math.min(vh - height - margin, top))

    let left = align === 'right' ? rect.right - width : rect.left
    left = Math.max(margin, Math.min(vw - width - margin, left))

    setCoords({ top, left, width, height })
  }, [align])

  useTopLayerPopover(portalRef, Boolean(open && coords))

  const openDropdown = useCallback(() => {
    if (disabled) return
    const enclosingDialog = containerRef.current?.closest('dialog[open]') as HTMLElement | null
    setPortalTarget(enclosingDialog || document.body)
    setOpen(true)
  }, [disabled])

  useEffect(() => {
    if (!open) return
    const id = window.setTimeout(() => {
      inputRef.current?.focus()
    }, 0)
    return () => window.clearTimeout(id)
  }, [open])

  const closeDropdown = useCallback(() => {
    setOpen(false)
    setQuery('')
  }, [])

  const handleRefresh = useCallback(async () => {
    if (!onRefreshProviders || isRefreshing) return
    setLocalRefreshing(true)
    try {
      await onRefreshProviders()
    } finally {
      setLocalRefreshing(false)
    }
  }, [onRefreshProviders, isRefreshing])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
  }, [open, updatePosition])

  useEffect(() => {
    if (!open) return
    const onResizeOrScroll = () => updatePosition()
    window.addEventListener('resize', onResizeOrScroll)
    window.addEventListener('scroll', onResizeOrScroll, true)

    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Element | null
      if (containerRef.current?.contains(target)) return
      if (portalRef.current?.contains(target)) return
      if (target?.closest?.('[data-model-picker-portal="true"]')) return
      closeDropdown()
    }

    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (document.querySelector('[data-model-picker-flyout="true"]')) return
        e.preventDefault()
        e.stopPropagation()
        suppressFocusOpenRef.current = true
        closeDropdown()
        inputRef.current?.blur()
        window.setTimeout(() => {
          suppressFocusOpenRef.current = false
        }, 0)
      }
    }

    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDownCapture, true)
    return () => {
      window.removeEventListener('resize', onResizeOrScroll)
      window.removeEventListener('scroll', onResizeOrScroll, true)
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDownCapture, true)
    }
  }, [open, updatePosition, closeDropdown])

  const showSingleClosedPreview = props.mode === 'single' && !open && selectedMeta !== null
  const inputPlaceholder =
    props.mode === 'multi'
      ? placeholder || '搜索或按公司下拉添加可用模型...'
      : selectedMeta
        ? selectedMeta.label
        : placeholder || '搜索或选择可用模型...'

  const dropdownNode =
    open && coords
      ? createPortal(
          <div
            ref={portalRef}
            {...({ popover: 'manual' } as Record<string, string>)}
            className="council-picker-popover"
            data-model-picker-portal="true"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
            style={{
              position: 'fixed',
              top: coords.top,
              left: coords.left,
              width: coords.width,
              height: coords.height,
              zIndex: 9999,
              boxShadow: 'var(--shadow-md)',
              borderRadius: '12px',
            }}
          >
            {props.mode === 'single' ? (
              <ModelPickerPanel
                mode="single"
                providers={providers}
                restrictDriverId={restrictDriverId}
                value={props.value}
                onSelect={(item) => {
                  props.onSelect(item)
                  closeDropdown()
                }}
                onOpenSettings={onOpenSettings}
                onRefreshProviders={onRefreshProviders}
                refreshingProviders={isRefreshing}
                maxHeight={coords.height}
                hideSearchBar
                externalQuery={query}
                onExternalQueryChange={setQuery}
                onRequestClose={closeDropdown}
              />
            ) : (
              <ModelPickerPanel
                mode="multi"
                providers={providers}
                restrictDriverId={restrictDriverId}
                selectedKeys={props.selectedKeys}
                onToggle={props.onToggle}
                onOpenSettings={onOpenSettings}
                onRefreshProviders={onRefreshProviders}
                refreshingProviders={isRefreshing}
                maxHeight={coords.height}
                hideSearchBar
                externalQuery={query}
                onExternalQueryChange={setQuery}
                onRequestClose={closeDropdown}
              />
            )}
          </div>,
          portalTarget,
        )
      : null

  return (
    <div className={`w-full min-w-0 ${className}`}>
      <div
        ref={containerRef}
        onClick={() => {
          if (disabled) return
          if (!open) {
            openDropdown()
          } else {
            inputRef.current?.focus()
          }
        }}
        className={`w-full min-w-0 min-h-[36px] flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-colors ${
          disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-text'
        }`}
        style={{
          background: 'var(--bg-input)',
          borderColor: open ? 'var(--accent)' : 'var(--border-subtle)',
        }}
      >
        {showSingleClosedPreview ? (
          <div
            role="combobox"
            tabIndex={disabled ? -1 : 0}
            aria-expanded={open}
            aria-label={ariaLabel}
            onKeyDown={(e) => {
              if (disabled) return
              if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') {
                e.preventDefault()
                openDropdown()
              }
            }}
            className="flex-1 min-w-0 flex items-center gap-1.5 outline-none"
          >
            <CompanyIcon
              company={selectedMeta.company}
              iconSlug={selectedMeta.iconSlug}
              size={15}
            />
            <span
              className="truncate text-[12.5px] font-medium min-w-0 flex-1"
              style={{ color: 'var(--text-primary)' }}
            >
              {selectedMeta.label}
            </span>
            {selectedMeta.source && (
              <span
                className="shrink-0 truncate max-w-[84px] text-[10px] px-1.5 py-[1px] rounded"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-muted)' }}
              >
                {selectedMeta.source}
              </span>
            )}
          </div>
        ) : (
          <>
            <Search size={14} className="shrink-0" style={{ color: 'var(--text-muted)' }} />
            <input
              ref={inputRef}
              type="text"
              role="combobox"
              disabled={disabled}
              aria-expanded={open}
              aria-haspopup="listbox"
              aria-label={ariaLabel}
              value={query}
              placeholder={inputPlaceholder}
              onFocus={() => {
                if (disabled || suppressFocusOpenRef.current) return
                if (!open) openDropdown()
              }}
              onChange={(e) => {
                if (disabled) return
                setQuery(e.target.value)
                if (!open) openDropdown()
              }}
              onKeyDown={(e) => {
                if (e.key === 'ArrowDown' && !open && !disabled) {
                  e.preventDefault()
                  openDropdown()
                }
              }}
              className="flex-1 min-w-0 bg-transparent border-0 outline-none focus-visible:outline-none text-[12.5px]"
              style={{ color: 'var(--text-primary)' }}
            />
          </>
        )}

        {props.mode === 'multi' && props.selectedKeys.size > 0 && (
          <span
            className="shrink-0 px-1.5 py-[1px] rounded-full text-[10.5px] font-medium"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            已选 {props.selectedKeys.size}
          </span>
        )}

        {query && (
          <button
            type="button"
            disabled={disabled}
            onClick={(e) => {
              e.stopPropagation()
              setQuery('')
              inputRef.current?.focus()
            }}
            aria-label="清除搜索"
            className="p-0.5 rounded-md shrink-0 cursor-pointer hover:bg-[var(--bg-hover)] disabled:cursor-not-allowed"
            style={{ color: 'var(--text-muted)' }}
          >
            <X size={13} />
          </button>
        )}

        {onRefreshProviders && (
          <button
            type="button"
            disabled={disabled || isRefreshing}
            onClick={(e) => {
              e.stopPropagation()
              void handleRefresh()
            }}
            title="立即扫描刷新可用模型"
            aria-label="立即扫描刷新可用模型"
            className="p-1 rounded-md shrink-0 cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-50 disabled:cursor-not-allowed"
            style={{ color: 'var(--text-secondary)' }}
          >
            <RefreshCw size={13.5} className={isRefreshing ? 'animate-spin' : undefined} />
          </button>
        )}

        {onOpenSettings && (
          <button
            type="button"
            disabled={disabled}
            onClick={(e) => {
              e.stopPropagation()
              closeDropdown()
              onOpenSettings()
            }}
            title="打开模型与供应商设置"
            aria-label="打开模型与供应商设置"
            className="p-1 rounded-md shrink-0 cursor-pointer hover:bg-[var(--bg-hover)] disabled:cursor-not-allowed"
            style={{ color: 'var(--text-secondary)' }}
          >
            <Settings size={13.5} />
          </button>
        )}

        <button
          type="button"
          disabled={disabled}
          onClick={(e) => {
            e.stopPropagation()
            if (open) closeDropdown()
            else openDropdown()
          }}
          aria-label={open ? '收起模型列表' : '展开模型列表'}
          aria-expanded={open}
          className="p-0.5 rounded-md shrink-0 cursor-pointer hover:bg-[var(--bg-hover)] disabled:cursor-not-allowed"
          style={{ color: 'var(--text-muted)' }}
        >
          <ChevronDown
            size={14}
            className={`transition-transform ${open ? 'rotate-180' : ''}`}
          />
        </button>
      </div>
      {dropdownNode}
    </div>
  )
}
