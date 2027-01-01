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
import { Check, ChevronDown, ChevronRight, Search, Star, X } from 'lucide-react'
import type { ProviderSpec } from '../../types'
import {
  COMPANY_META,
  COMPANY_ORDER,
  EFFORT_META,
  STARRED_MODELS_EVENT,
  buildModelGroups,
  formatModelDisplayName,
  inferModelCompany,
  inferModelIconSlug,
  isGroupStarred,
  loadRecentProviderModels,
  loadStarredModelKeys,
  recordRecentProviderModel,
  toggleStarredModelKey,
  type EffortTierId,
  type ModelEffortOption,
  type ModelGroupItem,
  type ProviderCompanyId,
  type RecentProviderModelEntry,
} from '../../modelCatalog'
import { CompanyIcon } from './CompanyIcon'

export interface SettingsModelPickerProps {
  provider: ProviderSpec
  value: { model: string; effort?: string }
  onChange: (next: { model: string; effort?: string }) => void
  disabled?: boolean
  placeholder?: string
}

interface PickerSection {
  id: string
  label: string
  items: ModelGroupItem[]
}

interface MatchedRecentRow {
  key: string
  group: ModelGroupItem
  option: ModelEffortOption
}

interface FlyoutState {
  rowKey: string
  group: ModelGroupItem
  rowRect: DOMRect
  panelRect: DOMRect
}

const FLYOUT_WIDTH = 188
const FLYOUT_CLOSE_DELAY_MS = 140
const OPENCODE_CHANNEL_ORDER = [
  'OpenCode Go',
  'OpenCode API',
  'Google',
  'DeepSeek',
  'Anthropic',
  'OpenAI',
]

function getViewportScale(): number {
  if (typeof window === 'undefined' || typeof document === 'undefined') return 1
  const raw = Number.parseFloat(getComputedStyle(document.documentElement).zoom || '1')
  return Number.isFinite(raw) && raw > 0 ? raw : 1
}

function useTopLayerPopover(ref: React.RefObject<HTMLElement | null>, active: boolean) {
  useLayoutEffect(() => {
    const el = ref.current as
      | (HTMLElement & { showPopover?: () => void; hidePopover?: () => void })
      | null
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

function normalizeEffortValue(effort?: string): string {
  const eff = (effort || '').trim().toLowerCase()
  return eff === 'default' ? '' : eff
}

function isEffortSuffixedGroup(group: ModelGroupItem): boolean {
  return group.efforts.length >= 2 && group.efforts.some((opt) => opt.effort === undefined)
}

function getGroupDisplayName(group: ModelGroupItem): string {
  return group.cleanDisplayName || group.baseDisplayName
}

function findGroupAndOption(
  groups: ModelGroupItem[],
  model?: string,
  effort?: string,
): { group: ModelGroupItem | null; option: ModelEffortOption | null } {
  const normModel = (model || '').trim()
  if (!normModel) return { group: null, option: null }
  const normEffort = normalizeEffortValue(effort)

  // First pass: exact model + normalized effort match.
  for (const group of groups) {
    if (group.efforts.length > 0) {
      const exact = group.efforts.find(
        (opt) => opt.modelId === normModel && normalizeEffortValue(opt.effort) === normEffort,
      )
      if (exact) return { group, option: exact }
    } else if (group.defaultOption.modelId === normModel) {
      return { group, option: group.defaultOption }
    }
  }

  // Fallback pass: match model ID regardless of effort (e.g. legacy effort value).
  for (const group of groups) {
    if (group.efforts.length > 0) {
      const byModel = group.efforts.find((opt) => opt.modelId === normModel)
      if (byModel) return { group, option: byModel }
    } else if (group.defaultOption.modelId === normModel) {
      return { group, option: group.defaultOption }
    }
  }

  return { group: null, option: null }
}

function formatFallbackEffortLabel(effort?: string): string | null {
  const norm = normalizeEffortValue(effort)
  if (!norm) return null
  const known = EFFORT_META[norm as EffortTierId]
  return known ? known.label : effort!.trim()
}

function findMatchingTierOption(
  group: ModelGroupItem,
  tier: EffortTierId | null,
): ModelEffortOption | null {
  if (!tier) return null
  return group.efforts.find((opt) => opt.tier === tier) ?? null
}

function compareOpenCodeChannels(a: string, b: string): number {
  const ia = OPENCODE_CHANNEL_ORDER.indexOf(a)
  const ib = OPENCODE_CHANNEL_ORDER.indexOf(b)
  if (ia !== -1 && ib !== -1) return ia - ib
  if (ia !== -1) return -1
  if (ib !== -1) return 1
  if (a === '其他') return 1
  if (b === '其他') return -1
  return a.localeCompare(b)
}

export function SettingsModelPicker({
  provider,
  value,
  onChange,
  disabled = false,
  placeholder = '选择默认模型',
}: SettingsModelPickerProps) {
  const isOpenCode = provider.id === 'opencode'

  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [recentEntries, setRecentEntries] = useState<RecentProviderModelEntry[]>(() =>
    loadRecentProviderModels(provider.id),
  )
  const [hoveredEffortGroup, setHoveredEffortGroup] = useState<ModelGroupItem | null>(null)
  const [flyoutState, setFlyoutState] = useState<FlyoutState | null>(null)
  const [preferredTier, setPreferredTier] = useState<EffortTierId | null>(null)
  const [portalTarget, setPortalTarget] = useState<HTMLElement>(() => document.body)
  const [coords, setCoords] = useState<{
    top?: number
    bottom?: number
    left: number
    width: number
    maxHeight: number
  } | null>(null)

  const { starred, toggle: toggleStar } = useStarredKeys()

  const triggerRef = useRef<HTMLButtonElement>(null)
  const portalRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const flyoutRef = useRef<HTMLDivElement>(null)
  const closeTimerRef = useRef<number | null>(null)

  const groups = useMemo(
    () => buildModelGroups([provider], { restrictDriverId: provider.id, includeDisabled: true }),
    [provider],
  )

  const { group: selectedGroup, option: selectedOption } = useMemo(
    () => findGroupAndOption(groups, value.model, value.effort),
    [groups, value.model, value.effort],
  )

  const clearCloseTimer = useCallback(() => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current)
      closeTimerRef.current = null
    }
  }, [])

  const closeFlyoutNow = useCallback(() => {
    clearCloseTimer()
    setFlyoutState(null)
  }, [clearCloseTimer])

  const scheduleCloseFlyout = useCallback(() => {
    clearCloseTimer()
    closeTimerRef.current = window.setTimeout(() => {
      setFlyoutState(null)
      closeTimerRef.current = null
    }, FLYOUT_CLOSE_DELAY_MS)
  }, [clearCloseTimer])

  useEffect(() => () => clearCloseTimer(), [clearCloseTimer])

  // Sync recent models whenever provider changes or popover opens.
  useEffect(() => {
    setRecentEntries(loadRecentProviderModels(provider.id))
  }, [provider.id, open])

  const closeDropdown = useCallback(() => {
    closeFlyoutNow()
    setOpen(false)
    setQuery('')
    setHoveredEffortGroup(null)
  }, [closeFlyoutNow])

  const openDropdown = useCallback(() => {
    if (disabled) return
    const enclosingDialog = triggerRef.current?.closest('dialog[open]') as HTMLElement | null
    setPortalTarget(enclosingDialog || document.body)
    setRecentEntries(loadRecentProviderModels(provider.id))
    setPreferredTier(
      selectedGroup && selectedGroup.efforts.length >= 2 ? selectedOption?.tier ?? null : null,
    )
    setHoveredEffortGroup(null)
    setFlyoutState(null)
    setOpen(true)
  }, [disabled, provider.id, selectedGroup, selectedOption])

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current
    if (!trigger) return
    const scale = getViewportScale()
    const raw = trigger.getBoundingClientRect()
    const rect = {
      top: raw.top / scale,
      bottom: raw.bottom / scale,
      left: raw.left / scale,
      width: raw.width / scale,
    }
    const vw = window.innerWidth / scale
    const vh = window.innerHeight / scale
    const margin = 8
    const width = Math.min(440, Math.max(rect.width, Math.min(360, vw - 16)))
    const desiredMaxHeight = 460
    const spaceBelow = vh - rect.bottom - margin - 6
    const spaceAbove = rect.top - margin - 6
    const openAbove = spaceBelow < 260 && spaceAbove > spaceBelow
    const left = Math.max(margin, Math.min(vw - width - margin, rect.left))

    if (openAbove) {
      const bottom = Math.max(margin, vh - rect.top + 6)
      const maxHeight = Math.max(200, Math.min(desiredMaxHeight, vh - bottom - margin))
      setCoords({ bottom, left, width, maxHeight })
    } else {
      const top = Math.max(margin, Math.min(vh - margin - 200, rect.bottom + 6))
      const maxHeight = Math.max(200, Math.min(desiredMaxHeight, vh - top - margin))
      setCoords({ top, left, width, maxHeight })
    }
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    updatePosition()
  }, [open, updatePosition])

  useTopLayerPopover(portalRef, Boolean(open && coords))

  // Auto-focus search input when opening.
  useEffect(() => {
    if (!open) return
    const id = window.setTimeout(() => searchInputRef.current?.focus(), 0)
    return () => window.clearTimeout(id)
  }, [open])

  // Track open-above anchor height precisely after render if needed.
  useEffect(() => {
    if (!open) return
    const onResizeOrScroll = () => {
      closeFlyoutNow()
      updatePosition()
    }
    window.addEventListener('resize', onResizeOrScroll)
    window.addEventListener('scroll', onResizeOrScroll, true)

    const onPointerDown = (e: MouseEvent) => {
      const target = e.target as Element | null
      if (triggerRef.current?.contains(target)) return
      if (portalRef.current?.contains(target)) return
      if (target?.closest?.('[data-model-picker-portal="true"]')) return
      closeDropdown()
    }

    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      if (document.querySelector('[data-model-picker-flyout="true"]')) {
        e.preventDefault()
        e.stopPropagation()
        closeFlyoutNow()
        return
      }
      e.preventDefault()
      e.stopPropagation()
      closeDropdown()
      triggerRef.current?.focus()
    }

    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDownCapture, true)
    return () => {
      window.removeEventListener('resize', onResizeOrScroll)
      window.removeEventListener('scroll', onResizeOrScroll, true)
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDownCapture, true)
    }
  }, [open, updatePosition, closeDropdown, closeFlyoutNow])

  const lowerQuery = query.trim().toLowerCase()

  const filteredGroups = useMemo(() => {
    if (!lowerQuery) return groups
    return groups.filter((group) => {
      const meta = COMPANY_META[group.company]
      if (group.baseDisplayName.toLowerCase().includes(lowerQuery)) return true
      if (group.cleanDisplayName && group.cleanDisplayName.toLowerCase().includes(lowerQuery)) {
        return true
      }
      if (group.channelLabel && group.channelLabel.toLowerCase().includes(lowerQuery)) return true
      if (group.searchableModelIds.some((id) => id.toLowerCase().includes(lowerQuery))) return true
      if (
        group.efforts.some(
          (opt) =>
            opt.label.toLowerCase().includes(lowerQuery) ||
            (opt.hint && opt.hint.toLowerCase().includes(lowerQuery)),
        )
      ) {
        return true
      }
      if (meta.label.toLowerCase().includes(lowerQuery)) return true
      return meta.searchAliases.some((alias) => alias.toLowerCase().includes(lowerQuery))
    })
  }, [groups, lowerQuery])

  const recentRows = useMemo<MatchedRecentRow[]>(() => {
    if (lowerQuery) return []
    const out: MatchedRecentRow[] = []
    const seen = new Set<string>()
    for (const entry of recentEntries) {
      const { group, option } = findGroupAndOption(groups, entry.model, entry.effort)
      if (!group || !option) continue
      const dedupeKey = `${group.groupKey}::${option.key}`
      if (seen.has(dedupeKey)) continue
      seen.add(dedupeKey)
      out.push({ key: dedupeKey, group, option })
    }
    return out
  }, [lowerQuery, recentEntries, groups])

  const starredGroups = useMemo(
    () => filteredGroups.filter((group) => isGroupStarred(group, starred)),
    [filteredGroups, starred],
  )

  const mainSections = useMemo<PickerSection[]>(() => {
    if (isOpenCode) {
      const byChannel = new Map<string, ModelGroupItem[]>()
      for (const group of filteredGroups) {
        const ch = group.channelLabel || '其他'
        const list = byChannel.get(ch)
        if (list) list.push(group)
        else byChannel.set(ch, [group])
      }
      return Array.from(byChannel.entries())
        .sort(([a], [b]) => compareOpenCodeChannels(a, b))
        .map(([label, items]) => ({ id: `channel:${label}`, label, items }))
    }

    const byCompany = new Map<ProviderCompanyId, ModelGroupItem[]>()
    for (const group of filteredGroups) {
      const list = byCompany.get(group.company)
      if (list) list.push(group)
      else byCompany.set(group.company, [group])
    }

    const result: PickerSection[] = []
    for (const cid of COMPANY_ORDER) {
      const items = byCompany.get(cid)
      if (items && items.length > 0) {
        result.push({ id: `company:${cid}`, label: COMPANY_META[cid].label, items })
      }
    }
    return result
  }, [isOpenCode, filteredGroups])

  const firstEffortGroup = useMemo(
    () => groups.find((g) => g.efforts.length >= 2) ?? null,
    [groups],
  )

  const barGroup = useMemo<ModelGroupItem | null>(() => {
    if (hoveredEffortGroup && hoveredEffortGroup.efforts.length >= 2) return hoveredEffortGroup
    if (selectedGroup && selectedGroup.efforts.length >= 2) return selectedGroup
    return firstEffortGroup
  }, [hoveredEffortGroup, selectedGroup, firstEffortGroup])

  const activeBarTier: EffortTierId | null = useMemo(() => {
    if (preferredTier) return preferredTier
    if (selectedGroup && selectedGroup.efforts.length >= 2 && selectedOption) {
      return selectedOption.tier
    }
    return null
  }, [preferredTier, selectedGroup, selectedOption])

  const selectOption = useCallback(
    (group: ModelGroupItem, opt: ModelEffortOption, shouldClose: boolean) => {
      const nextEffort = opt.effort || ''
      onChange({ model: opt.modelId, effort: nextEffort })
      const nextRecent = recordRecentProviderModel(provider.id, {
        model: opt.modelId,
        effort: opt.effort,
      })
      setRecentEntries(nextRecent)
      if (group.efforts.length >= 2) {
        setPreferredTier(opt.tier)
      }
      if (shouldClose) {
        closeDropdown()
      }
    },
    [onChange, provider.id, closeDropdown],
  )

  const handleRowClick = useCallback(
    (group: ModelGroupItem) => {
      if (group.efforts.length >= 2) {
        const matched = findMatchingTierOption(group, activeBarTier) ?? group.defaultOption
        selectOption(group, matched, true)
      } else {
        selectOption(group, group.defaultOption, true)
      }
    },
    [activeBarTier, selectOption],
  )

  const handleRowMouseEnter = useCallback(
    (rowKey: string, group: ModelGroupItem, rowEl: HTMLElement | null) => {
      clearCloseTimer()
      if (group.efforts.length < 2 || !rowEl || !panelRef.current) {
        setFlyoutState(null)
        return
      }
      setHoveredEffortGroup(group)
      setFlyoutState({
        rowKey,
        group,
        rowRect: rowEl.getBoundingClientRect(),
        panelRect: panelRef.current.getBoundingClientRect(),
      })
    },
    [clearCloseTimer],
  )

  const flyoutStyle = useMemo<CSSProperties | null>(() => {
    if (!flyoutState) return null
    const { group, rowRect, panelRect } = flyoutState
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

    const top = Math.max(margin, Math.min(vh - estimatedHeight - margin, rowTop - 6))
    return {
      position: 'fixed',
      top,
      left,
      width: FLYOUT_WIDTH,
      maxHeight: vh - margin * 2,
      zIndex: 10000,
    }
  }, [flyoutState])

  useTopLayerPopover(flyoutRef, Boolean(flyoutState && flyoutStyle))

  // Closed trigger summary metadata (handles legacy/unknown IDs cleanly).
  const triggerMeta = useMemo(() => {
    const rawModel = (value.model || '').trim()
    if (!rawModel) {
      return {
        hasValue: false,
        company: 'other' as ProviderCompanyId,
        iconSlug: null as string | null,
        name: placeholder,
        effortLabel: null as string | null,
        channelLabel: undefined as string | undefined,
        isFree: false,
      }
    }

    if (selectedGroup && selectedOption) {
      const isGrouped = isEffortSuffixedGroup(selectedGroup)
      const showEffort = selectedOption.tier !== 'default' || isGrouped
      return {
        hasValue: true,
        company: selectedGroup.company,
        iconSlug: selectedGroup.iconSlug,
        name: getGroupDisplayName(selectedGroup),
        effortLabel: showEffort ? selectedOption.label : null,
        channelLabel: isOpenCode ? selectedGroup.channelLabel : undefined,
        isFree: isOpenCode && Boolean(selectedGroup.isFree),
      }
    }

    const company = inferModelCompany(rawModel, provider.id, provider.name)
    return {
      hasValue: true,
      company,
      iconSlug: inferModelIconSlug(rawModel, company, provider.id),
      name: formatModelDisplayName(rawModel, provider.model_labels),
      effortLabel: formatFallbackEffortLabel(value.effort),
      channelLabel: undefined as string | undefined,
      isFree: false,
    }
  }, [value.model, value.effort, placeholder, selectedGroup, selectedOption, isOpenCode, provider])

  const renderModelRow = (
    rowKey: string,
    group: ModelGroupItem,
    opts: {
      explicitOption?: ModelEffortOption
      showChannel?: boolean
      onSelectRow: () => void
    },
  ) => {
    const hasEfforts = group.efforts.length >= 2
    const isStarred = isGroupStarred(group, starred)
    const isFlyoutOpen = flyoutState?.rowKey === rowKey
    const isSelected = opts.explicitOption
      ? selectedOption?.key === opts.explicitOption.key
      : selectedGroup?.groupKey === group.groupKey

    let inlineEffortLabel: string | null = null
    if (opts.explicitOption) {
      if (opts.explicitOption.tier !== 'default' || hasEfforts) {
        inlineEffortLabel = opts.explicitOption.label
      }
    } else if (isSelected && selectedOption) {
      if (selectedOption.tier !== 'default' || isEffortSuffixedGroup(group)) {
        inlineEffortLabel = selectedOption.label
      }
    } else if (hasEfforts) {
      const matched = findMatchingTierOption(group, activeBarTier) ?? group.defaultOption
      if (matched.tier !== 'default') {
        inlineEffortLabel = matched.label
      }
    }

    const displayName = getGroupDisplayName(group)
    const showChannel = Boolean(opts.showChannel && isOpenCode && group.channelLabel)

    return (
      <div
        key={rowKey}
        role="option"
        tabIndex={0}
        aria-selected={isSelected}
        aria-haspopup={hasEfforts ? 'menu' : undefined}
        aria-expanded={hasEfforts ? isFlyoutOpen : undefined}
        onMouseEnter={(e) => handleRowMouseEnter(rowKey, group, e.currentTarget)}
        onFocus={(e) => {
          if (hasEfforts) handleRowMouseEnter(rowKey, group, e.currentTarget)
        }}
        onClick={opts.onSelectRow}
        onKeyDown={(e) => {
          if (e.key === 'ArrowRight' && hasEfforts) {
            e.preventDefault()
            handleRowMouseEnter(rowKey, group, e.currentTarget)
          } else if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            opts.onSelectRow()
          }
        }}
        title={
          opts.explicitOption
            ? opts.explicitOption.modelId
            : group.searchableModelIds[0] || displayName
        }
        className="group flex items-center gap-2 px-2.5 py-1.5 rounded-lg cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
        style={{
          background: isSelected || isFlyoutOpen ? 'var(--bg-hover)' : undefined,
        }}
      >
        <CompanyIcon company={group.company} iconSlug={group.iconSlug} size={16} monochrome />

        <div className="flex-1 min-w-0 flex items-center gap-1.5">
          <span
            className={`truncate text-[13px] ${isSelected ? 'font-semibold' : 'font-medium'}`}
            style={{ color: 'var(--text-primary)' }}
          >
            {displayName}
          </span>
          {inlineEffortLabel && (
            <span className="text-[12px] shrink-0" style={{ color: 'var(--text-muted)' }}>
              {inlineEffortLabel}
            </span>
          )}
          {showChannel && (
            <span className="text-[12px] truncate" style={{ color: 'var(--text-muted)' }}>
              · {group.channelLabel}
            </span>
          )}
          {isOpenCode && group.isFree && (
            <span className="text-[11px] font-medium shrink-0" style={{ color: 'var(--blue)' }}>
              免费
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation()
            toggleStar(group.groupKey)
          }}
          aria-label={isStarred ? `取消收藏 ${displayName}` : `收藏 ${displayName}`}
          title={isStarred ? '取消收藏' : '收藏'}
          className={`p-0.5 rounded shrink-0 cursor-pointer hover:bg-[var(--bg-chip)] transition-opacity ${
            isStarred
              ? 'opacity-100'
              : 'opacity-0 group-hover:opacity-60 focus-visible:opacity-100'
          }`}
          style={{ color: isStarred ? '#f59e0b' : 'var(--text-muted)' }}
        >
          <Star
            size={13}
            fill={isStarred ? '#f59e0b' : 'none'}
            stroke={isStarred ? '#f59e0b' : 'currentColor'}
          />
        </button>

        {isSelected && !hasEfforts && (
          <Check size={14} className="shrink-0" style={{ color: 'var(--text-primary)' }} />
        )}

        {hasEfforts && (
          <ChevronRight
            size={13}
            className="shrink-0 transition-opacity"
            style={{
              color: isFlyoutOpen ? 'var(--text-primary)' : 'var(--text-muted)',
              opacity: isFlyoutOpen ? 1 : 0.65,
            }}
          />
        )}
      </div>
    )
  }

  const flyoutNode =
    flyoutState && flyoutStyle
      ? createPortal(
          <div
            ref={flyoutRef}
            {...({ popover: 'manual' } as Record<string, string>)}
            data-model-picker-portal="true"
            data-model-picker-flyout="true"
            role="menu"
            aria-label={`${getGroupDisplayName(flyoutState.group)} 推理强度`}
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
                className="px-2 py-1 text-[11px] font-medium flex items-center justify-between gap-2"
                style={{ color: 'var(--text-muted)' }}
              >
                <span className="shrink-0">推理强度</span>
                <span className="truncate font-normal">
                  {getGroupDisplayName(flyoutState.group)}
                </span>
              </div>
              {flyoutState.group.efforts.map((opt) => {
                const selected = selectedOption?.key === opt.key
                return (
                  <button
                    key={opt.key}
                    type="button"
                    role="menuitemradio"
                    aria-checked={selected}
                    onClick={(e) => {
                      e.stopPropagation()
                      selectOption(flyoutState.group, opt, true)
                    }}
                    className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-left cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                    style={{
                      background: selected ? 'var(--bg-elevated)' : undefined,
                    }}
                  >
                    <span
                      className={`text-[12px] flex-1 truncate ${selected ? 'font-semibold' : 'font-medium'}`}
                      style={{ color: 'var(--text-primary)' }}
                    >
                      {opt.label}
                    </span>
                    {opt.hint && (
                      <span className="text-[11px] shrink-0" style={{ color: 'var(--text-muted)' }}>
                        {opt.hint}
                      </span>
                    )}
                    {selected && (
                      <Check
                        size={13}
                        className="shrink-0"
                        style={{ color: 'var(--text-primary)' }}
                      />
                    )}
                  </button>
                )
              })}
            </div>
          </div>,
          portalTarget,
        )
      : null

  const hasAnyRows =
    recentRows.length > 0 || starredGroups.length > 0 || mainSections.length > 0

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
              ...(coords.top !== undefined ? { top: coords.top } : {}),
              ...(coords.bottom !== undefined ? { bottom: coords.bottom } : {}),
              left: coords.left,
              width: coords.width,
              maxHeight: coords.maxHeight,
              zIndex: 9999,
              boxShadow: 'var(--shadow-md)',
              borderRadius: '12px',
            }}
          >
            <div
              ref={panelRef}
              onMouseLeave={scheduleCloseFlyout}
              className="flex flex-col rounded-xl border overflow-hidden"
              style={{
                maxHeight: coords.maxHeight,
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-strong)',
              }}
            >
              {/* Top search bar */}
              <div className="p-2 pb-1.5 shrink-0" onMouseEnter={scheduleCloseFlyout}>
                <div
                  className="flex items-center gap-2 px-2.5 h-[36px] rounded-lg border"
                  style={{
                    background: 'var(--bg-elevated)',
                    borderColor: 'var(--border-subtle)',
                  }}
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
                    placeholder="搜索模型"
                    aria-label="搜索模型"
                    className="flex-1 min-w-0 bg-transparent border-0 outline-none focus-visible:outline-none text-[13px]"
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
                </div>
              </div>

              {/* Scrollable list body */}
              <div
                role="listbox"
                aria-label={`${provider.name} 可用模型`}
                onScroll={closeFlyoutNow}
                className="flex-1 min-h-0 overflow-y-auto scroller px-1.5 pb-2"
              >
                {!hasAnyRows ? (
                  <div
                    className="py-10 px-4 text-center text-[12.5px] space-y-2"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    <div>{lowerQuery ? '未找到匹配的模型' : '暂无可用模型'}</div>
                    {lowerQuery && (
                      <button
                        type="button"
                        onClick={() => setQuery('')}
                        className="text-[12px] cursor-pointer hover:underline"
                        style={{ color: 'var(--text-secondary)' }}
                      >
                        清除搜索
                      </button>
                    )}
                  </div>
                ) : (
                  <>
                    {/* 最近 */}
                    {recentRows.length > 0 && (
                      <div className="space-y-0.5">
                        <div
                          className="sticky top-0 z-10 text-[11.5px] font-medium px-2.5 pt-2.5 pb-1"
                          style={{
                            color: 'var(--text-muted)',
                            background: 'var(--bg-surface)',
                          }}
                          onMouseEnter={scheduleCloseFlyout}
                        >
                          最近
                        </div>
                        {recentRows.map((row) =>
                          renderModelRow(`recent:${row.key}`, row.group, {
                            explicitOption: row.option,
                            showChannel: isOpenCode,
                            onSelectRow: () => selectOption(row.group, row.option, true),
                          }),
                        )}
                      </div>
                    )}

                    {/* 已收藏 */}
                    {starredGroups.length > 0 && (
                      <div className="space-y-0.5">
                        <div
                          className="sticky top-0 z-10 text-[11.5px] font-medium px-2.5 pt-2.5 pb-1"
                          style={{
                            color: 'var(--text-muted)',
                            background: 'var(--bg-surface)',
                          }}
                          onMouseEnter={scheduleCloseFlyout}
                        >
                          已收藏
                        </div>
                        {starredGroups.map((group) =>
                          renderModelRow(`starred:${group.groupKey}`, group, {
                            showChannel: isOpenCode,
                            onSelectRow: () => handleRowClick(group),
                          }),
                        )}
                      </div>
                    )}

                    {/* Main grouped sections */}
                    {mainSections.map((sec) => (
                      <div key={sec.id} className="space-y-0.5">
                        <div
                          className="sticky top-0 z-10 text-[11.5px] font-medium px-2.5 pt-2.5 pb-1"
                          style={{
                            color: 'var(--text-muted)',
                            background: 'var(--bg-surface)',
                          }}
                          onMouseEnter={scheduleCloseFlyout}
                        >
                          {sec.label}
                        </div>
                        {sec.items.map((group) =>
                          renderModelRow(`${sec.id}:${group.groupKey}`, group, {
                            showChannel: false,
                            onSelectRow: () => handleRowClick(group),
                          }),
                        )}
                      </div>
                    ))}
                  </>
                )}
              </div>

              {/* Sticky bottom effort tier bar */}
              {barGroup && barGroup.efforts.length >= 2 && (
                <div
                  onMouseEnter={closeFlyoutNow}
                  className="border-t px-2 py-2 flex items-center gap-1 overflow-x-auto scroller shrink-0"
                  style={{
                    borderColor: 'var(--border-subtle)',
                    background: 'var(--bg-surface)',
                  }}
                >
                  {barGroup.efforts.map((opt) => {
                    const isSelectedBarModel = selectedGroup?.groupKey === barGroup.groupKey
                    const isActive =
                      isSelectedBarModel && selectedOption
                        ? opt.key === selectedOption.key
                        : preferredTier && barGroup.efforts.some((e) => e.tier === preferredTier)
                          ? opt.tier === preferredTier
                          : opt.key === barGroup.defaultOption.key

                    return (
                      <button
                        key={opt.key}
                        type="button"
                        onClick={() => selectOption(barGroup, opt, false)}
                        title={opt.hint ? `${opt.label} · ${opt.hint}` : opt.label}
                        className={`flex-1 min-w-fit text-center px-2 py-1 rounded-lg text-[12px] cursor-pointer whitespace-nowrap transition-colors ${
                          isActive
                            ? 'bg-[var(--bg-elevated)] font-semibold text-[var(--text-primary)]'
                            : 'text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
                        }`}
                      >
                        {opt.label}
                      </button>
                    )
                  })}
                </div>
              )}
            </div>

            {flyoutNode}
          </div>,
          portalTarget,
        )
      : null

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={(e) => {
          e.stopPropagation()
          if (open) closeDropdown()
          else openDropdown()
        }}
        className="h-[40px] w-full min-w-0 flex items-center gap-2 px-3 rounded-xl border text-left cursor-pointer transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-50 disabled:cursor-not-allowed"
        style={{
          background: 'var(--bg-input)',
          borderColor: open ? 'var(--border-focus)' : 'var(--border-strong)',
        }}
      >
        {triggerMeta.hasValue && (
          <CompanyIcon
            company={triggerMeta.company}
            iconSlug={triggerMeta.iconSlug}
            size={17}
            monochrome
          />
        )}
        <span
          className="font-medium text-[13px] truncate"
          style={{
            color: triggerMeta.hasValue ? 'var(--text-primary)' : 'var(--text-muted)',
          }}
        >
          {triggerMeta.name}
        </span>
        {triggerMeta.effortLabel && (
          <span className="text-[12px] shrink-0" style={{ color: 'var(--text-muted)' }}>
            {triggerMeta.effortLabel}
          </span>
        )}
        {triggerMeta.channelLabel && (
          <span className="text-[12px] truncate" style={{ color: 'var(--text-muted)' }}>
            · {triggerMeta.channelLabel}
          </span>
        )}
        {triggerMeta.isFree && (
          <span className="text-[11px] font-medium shrink-0" style={{ color: 'var(--blue)' }}>
            免费
          </span>
        )}
        <ChevronDown
          size={15}
          className={`shrink-0 ml-auto transition-transform ${open ? 'rotate-180' : ''}`}
          style={{ color: 'var(--text-muted)' }}
        />
      </button>
      {popoverNode}
    </>
  )
}
