import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeftRight,
  ChevronDown,
  Clock,
  Columns2,
  Compass,
  HelpCircle,
  Pause,
  Play,
  RefreshCw,
  Square,
  Timer,
  Users,
} from 'lucide-react'
import type { MemberHealthState, ProviderSpec, RoomDetail, RoomMember } from '../../types'
import { formatCost, formatTokens } from '../../utils'
import { AgentAvatar } from '../ui/Avatar'
import { ModelPickerPopover } from '../ui/ModelPicker'

export interface SwarmDockProps {
  detail: RoomDetail
  providers: ProviderSpec[]
  splitView: boolean
  questionsShown: boolean
  onToggleSplitView: () => void
  onToggleQuestions: () => void
  onControlUnattended: (payload: Record<string, unknown>) => Promise<void>
  onInspectMember: (member: RoomMember) => void
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onSwitchMemberModel?: (
    memberId: string,
    payload: { driver_id?: string; model: string; effort?: string; interrupt?: boolean },
  ) => Promise<void>
}

type PopoverKey = 'unattended' | 'checkin' | 'members' | null

const TIME_LIMIT_OPTIONS: Array<{ label: string; minutes: number | null }> = [
  { label: '30 分钟', minutes: 30 },
  { label: '1 小时', minutes: 60 },
  { label: '2 小时', minutes: 120 },
  { label: '不限时间', minutes: null },
]

const CHECKIN_INTERVAL_OPTIONS: Array<{ label: string; seconds: number }> = [
  { label: '15m', seconds: 900 },
  { label: '30m', seconds: 1800 },
  { label: '1h', seconds: 3600 },
]

function toEpochSec(ts?: number | null): number | null {
  if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return null
  return ts > 1e12 ? ts / 1000 : ts
}

function formatCountdown(remainingSec: number): string {
  const clamped = Math.max(0, Math.floor(remainingSec))
  const hours = Math.floor(clamped / 3600)
  const mins = Math.floor((clamped % 3600) / 60)
  const secs = clamped % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  if (hours > 0) {
    return `${hours}:${pad(mins)}:${pad(secs)}`
  }
  return `${pad(mins)}:${pad(secs)}`
}

function formatClockTime(ts?: number | null): string | null {
  const sec = toEpochSec(ts)
  if (sec === null) return null
  return new Date(sec * 1000).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

function formatHealthDetail(m: RoomMember): string | null {
  if (m.health_state === 'cooldown') {
    const until = formatClockTime(m.cooldown_until)
    if (until) return `冷却至 ${until}${m.last_error_kind ? ` · ${m.last_error_kind}` : ''}`
    return m.last_error_kind ? `冷却中 · ${m.last_error_kind}` : '冷却中'
  }
  if (m.health_state === 'failing') {
    const parts = ['异常']
    if (m.last_error_kind) parts.push(m.last_error_kind)
    else if (m.consecutive_failures) parts.push(`${m.consecutive_failures} 次失败`)
    return parts.join(' · ')
  }
  return null
}

function healthMeta(state?: MemberHealthState): { color: string; label: string } {
  if (state === 'failing') return { color: 'var(--red)', label: '异常' }
  if (state === 'cooldown') return { color: 'var(--amber)', label: '冷却中' }
  return { color: 'var(--accent)', label: '正常' }
}

function memberHandle(m: RoomMember): string {
  const raw = (m.handle || m.name || '').trim()
  return raw.startsWith('@') ? raw : `@${raw}`
}

export function SwarmDock({
  detail,
  providers,
  splitView,
  questionsShown,
  onToggleSplitView,
  onToggleQuestions,
  onControlUnattended,
  onInspectMember,
  onOpenSettings,
  onRefreshProviders,
  onSwitchMemberModel,
}: SwarmDockProps) {
  const dockRef = useRef<HTMLDivElement>(null)
  const [openPopover, setOpenPopover] = useState<PopoverKey>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000)
  const [switchingMemberId, setSwitchingMemberId] = useState<string | null>(null)
  const [switchDriverId, setSwitchDriverId] = useState('')
  const [switchModel, setSwitchModel] = useState('')
  const [switchEffort, setSwitchEffort] = useState('')
  const [switchInterrupt, setSwitchInterrupt] = useState(false)
  const [switchBusy, setSwitchBusy] = useState(false)

  const unattended = detail.unattended ?? detail.room.unattended
  const status = unattended?.status ?? 'idle'
  const isRunning = status === 'running'
  const isPaused = status === 'paused'

  useEffect(() => {
    if (!isRunning) return
    setNowSec(Date.now() / 1000)
    const id = window.setInterval(() => {
      setNowSec(Date.now() / 1000)
    }, 5000)
    return () => window.clearInterval(id)
  }, [isRunning])

  useEffect(() => {
    if (!openPopover) return
    const handlePointerDown = (ev: MouseEvent) => {
      const targetEl = ev.target as Element | null
      if (targetEl?.closest?.('[data-model-picker-portal="true"]')) return
      if (dockRef.current && !dockRef.current.contains(ev.target as Node)) {
        setOpenPopover(null)
        setSwitchingMemberId(null)
      }
    }
    const handleKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        if (document.querySelector('[data-model-picker-portal="true"]')) return
        setOpenPopover(null)
        setSwitchingMemberId(null)
      }
    }
    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [openPopover])

  const openOperatorQuestions = useMemo(() => {
    if (Array.isArray(detail.questions)) {
      return detail.questions.filter((q) => q.status === 'open' && q.audience === 'operator').length
    }
    return detail.room.open_operator_questions ?? 0
  }, [detail.questions, detail.room.open_operator_questions])

  const memberSummary = useMemo(() => {
    const activeMembers = detail.members.filter((m) => !m.removed)
    const workingSet = new Set<string>()
    for (const turn of detail.active_turns || []) {
      if (turn.member_id) workingSet.add(turn.member_id)
    }
    for (const mid of detail.room.working_members || []) {
      if (mid) workingSet.add(mid)
    }
    let workingCount = 0
    let issueCount = 0
    for (const m of activeMembers) {
      if (workingSet.has(m.id) || m.status === 'working') {
        workingSet.add(m.id)
        workingCount += 1
      }
      if (m.health_state === 'cooldown' || m.health_state === 'failing') {
        issueCount += 1
      }
    }
    const idleCount = Math.max(0, activeMembers.length - workingCount)
    return { activeMembers, workingSet, workingCount, idleCount, issueCount }
  }, [detail.members, detail.active_turns, detail.room.working_members])

  const runAction = async (
    actionKey: string,
    payload: Record<string, unknown>,
    closeOnSuccess = true,
  ) => {
    if (busyAction) return
    setBusyAction(actionKey)
    try {
      await onControlUnattended(payload)
      if (closeOnSuccess) setOpenPopover(null)
    } finally {
      setBusyAction(null)
    }
  }

  const endsAtSec = toEpochSec(unattended?.ends_at)
  const nextCheckinSec = toEpochSec(unattended?.next_checkin_at)
  const checkinIntervalSec = unattended?.checkin_interval_sec || 1800
  const checkinPaused = Boolean(unattended?.checkin_paused)
  const remainingSec = endsAtSec !== null ? endsAtSec - nowSec : null
  const checkinRemainingSec = nextCheckinSec !== null ? nextCheckinSec - nowSec : null

  const togglePopover = (key: Exclude<PopoverKey, null>) => {
    setOpenPopover((prev) => {
      const next = prev === key ? null : key
      if (next !== 'members') setSwitchingMemberId(null)
      return next
    })
  }

  const openSwitcher = (m: RoomMember) => {
    if (switchingMemberId === m.id) {
      setSwitchingMemberId(null)
      return
    }
    const initialDriver = m.pending_model_switch?.driver_id || m.driver_id || providers[0]?.id || ''
    const matchedProvider = providers.find((p) => p.id === initialDriver)
    const initialModel =
      m.pending_model_switch?.model ||
      m.model ||
      matchedProvider?.default_model ||
      matchedProvider?.models?.[0] ||
      ''
    const initialEffort = m.pending_model_switch?.effort ?? m.effort ?? ''
    setSwitchingMemberId(m.id)
    setSwitchDriverId(initialDriver)
    setSwitchModel(initialModel)
    setSwitchEffort(initialEffort)
    setSwitchInterrupt(false)
  }

  const handleConfirmSwitch = async (m: RoomMember, isWorking: boolean) => {
    if (!onSwitchMemberModel || !switchModel.trim() || switchBusy) return
    setSwitchBusy(true)
    try {
      await onSwitchMemberModel(m.id, {
        driver_id: switchDriverId || undefined,
        model: switchModel.trim(),
        effort: switchEffort || undefined,
        interrupt: isWorking ? switchInterrupt : false,
      })
      setSwitchingMemberId(null)
    } catch {
      // error toast handled by caller; keep selector open
    } finally {
      setSwitchBusy(false)
    }
  }

  const usageTotals = detail.usage_totals
  const totalTokens =
    usageTotals?.total_tokens ||
    (usageTotals?.input_tokens || 0) + (usageTotals?.output_tokens || 0)
  const totalCredits = usageTotals?.credits || 0
  const totalCostUsd = usageTotals?.cost_usd || 0
  const usageTokenText = formatTokens(totalTokens)
  const usageCostText = formatCost(totalCredits, totalCostUsd)
  const showUsageBadge = totalTokens > 0 || totalCredits > 0 || totalCostUsd > 0

  return (
    <div
      ref={dockRef}
      className="shrink-0 relative z-20 border-b px-4 py-1"
      style={{
        background: 'var(--bg-app)',
        borderColor: 'var(--border-subtle)',
      }}
      role="toolbar"
      aria-label="协作控制栏"
    >
      <div className="flex items-center justify-between gap-2 flex-wrap min-h-[28px]">
        {/* Left cluster */}
        <div className="flex items-center gap-1 flex-wrap min-w-0">
          {/* Unattended mode control */}
          {!isRunning && !isPaused && (
            <div className="relative">
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => togglePopover('unattended')}
                aria-expanded={openPopover === 'unattended'}
                title={unattended?.stop_reason ? `上次结束：${unattended.stop_reason}` : '按时长开启无人值守协作'}
                className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer transition-colors disabled:opacity-60 whitespace-nowrap ${
                  openPopover === 'unattended'
                    ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                    : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Timer size={12.5} className="shrink-0 opacity-75" />
                <span>无人值守</span>
                <ChevronDown size={12} className="shrink-0 opacity-60" />
              </button>

              {openPopover === 'unattended' && (
                <div
                  className="absolute left-0 top-full mt-1.5 z-30 w-[180px] rounded-xl border p-1.5"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                    boxShadow: 'var(--shadow-md)',
                  }}
                >
                  <div
                    className="px-2 py-1 text-[10.5px] font-medium"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    选择运行时限
                  </div>
                  {TIME_LIMIT_OPTIONS.map((opt) => (
                    <button
                      key={opt.label}
                      type="button"
                      disabled={busyAction !== null}
                      onClick={() =>
                        void runAction(`start-${opt.label}`, {
                          action: 'start',
                          time_limit_minutes: opt.minutes,
                        })
                      }
                      className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 text-left"
                      style={{ color: 'var(--text-primary)' }}
                    >
                      <span>{opt.label}</span>
                      <Play size={11} style={{ color: 'var(--text-muted)' }} />
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {isRunning && (
            <div className="relative">
              <button
                type="button"
                onClick={() => togglePopover('unattended')}
                aria-expanded={openPopover === 'unattended'}
                className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer hover:brightness-95 transition-[filter] whitespace-nowrap"
                style={{
                  background: 'var(--accent-soft)',
                  color: 'var(--accent)',
                }}
              >
                <span
                  className="w-1.5 h-1.5 rounded-full dot-live shrink-0"
                  style={{ background: 'var(--accent)' }}
                />
                <span className="tabular-nums">
                  无人值守 ·{' '}
                  {remainingSec !== null
                    ? remainingSec > 0
                      ? `剩余 ${formatCountdown(remainingSec)}`
                      : '即将结束'
                    : '不限时间'}
                </span>
                <ChevronDown size={12} className="opacity-75" />
              </button>

              {openPopover === 'unattended' && (
                <div
                  className="absolute left-0 top-full mt-1.5 z-30 w-[188px] rounded-xl border p-1.5 space-y-1"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                    boxShadow: 'var(--shadow-md)',
                  }}
                >
                  <div
                    className="px-2 pt-0.5 text-[10.5px] font-medium"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    延长时长
                  </div>
                  <div className="grid grid-cols-2 gap-1 px-1">
                    <button
                      type="button"
                      disabled={busyAction !== null}
                      onClick={() =>
                        void runAction('extend-30', { action: 'extend', add_minutes: 30 })
                      }
                      className="council-btn-surface px-2 py-1 rounded-md text-[11.5px] font-medium cursor-pointer disabled:opacity-60"
                    >
                      +30m
                    </button>
                    <button
                      type="button"
                      disabled={busyAction !== null}
                      onClick={() =>
                        void runAction('extend-60', { action: 'extend', add_minutes: 60 })
                      }
                      className="council-btn-surface px-2 py-1 rounded-md text-[11.5px] font-medium cursor-pointer disabled:opacity-60"
                    >
                      +1h
                    </button>
                  </div>

                  <div className="border-t my-1" style={{ borderColor: 'var(--border-subtle)' }} />

                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => void runAction('pause', { action: 'pause' })}
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 text-left"
                    style={{ color: 'var(--text-primary)' }}
                  >
                    <Pause size={12} style={{ color: 'var(--amber)' }} />
                    <span>暂停</span>
                  </button>
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => void runAction('stop', { action: 'stop' })}
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 text-left"
                    style={{ color: 'var(--red)' }}
                  >
                    <Square size={11} fill="currentColor" />
                    <span>停止</span>
                  </button>
                </div>
              )}
            </div>
          )}

          {isPaused && (
            <div
              className="inline-flex items-center rounded-md overflow-hidden text-[12px] font-medium"
              style={{
                background: 'var(--amber-soft)',
              }}
            >
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => void runAction('resume', { action: 'resume' })}
                className="inline-flex items-center gap-1.5 px-2 py-1 cursor-pointer hover:brightness-95 disabled:opacity-60 whitespace-nowrap"
                style={{ color: 'var(--amber)' }}
              >
                <Play size={11} fill="currentColor" />
                <span>已暂停 · 继续</span>
              </button>
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => void runAction('stop', { action: 'stop' })}
                className="inline-flex items-center gap-1 px-2 py-1 border-l cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 whitespace-nowrap"
                style={{
                  borderColor: 'var(--border-subtle)',
                  color: 'var(--red)',
                }}
              >
                <Square size={10} fill="currentColor" />
                <span>停止</span>
              </button>
            </div>
          )}

          {/* Director check-in countdown (visible when running) */}
          {isRunning && (
            <div className="relative">
              <button
                type="button"
                onClick={() => togglePopover('checkin')}
                aria-expanded={openPopover === 'checkin'}
                className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                  openPopover === 'checkin'
                    ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                    : checkinPaused
                      ? 'text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                      : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Compass size={12.5} style={{ color: checkinPaused ? 'var(--text-muted)' : 'var(--violet)' }} />
                <span className="font-mono tabular-nums text-[11.5px]">
                  {checkinPaused
                    ? '巡检已暂停'
                    : checkinRemainingSec !== null
                      ? `巡检 ${formatCountdown(checkinRemainingSec)}`
                      : `巡检 ${Math.round(checkinIntervalSec / 60)}m`}
                </span>
                <ChevronDown size={11} className="opacity-60" />
              </button>

              {openPopover === 'checkin' && (
                <div
                  className="absolute left-0 top-full mt-1.5 z-30 w-[204px] rounded-xl border p-1.5 space-y-1"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                    boxShadow: 'var(--shadow-md)',
                  }}
                >
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() => void runAction('checkin-now', { action: 'checkin_now' })}
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 text-left"
                    style={{ color: 'var(--text-primary)' }}
                  >
                    <RefreshCw size={12} style={{ color: 'var(--violet)' }} />
                    <span>立刻巡检</span>
                  </button>
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={() =>
                      void runAction('checkin-pause', {
                        action: checkinPaused ? 'resume_checkin' : 'pause_checkin',
                      })
                    }
                    className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 text-left"
                    style={{ color: 'var(--text-primary)' }}
                  >
                    {checkinPaused ? (
                      <Play size={12} style={{ color: 'var(--accent)' }} />
                    ) : (
                      <Pause size={12} style={{ color: 'var(--amber)' }} />
                    )}
                    <span>{checkinPaused ? '恢复定时' : '暂停定时'}</span>
                  </button>

                  <div className="border-t my-1" style={{ borderColor: 'var(--border-subtle)' }} />

                  <div
                    className="flex items-center gap-1 px-2 text-[10.5px] font-medium"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    <Clock size={10} />
                    <span>巡检间隔</span>
                  </div>
                  <div className="grid grid-cols-3 gap-1 px-1 pb-0.5">
                    {CHECKIN_INTERVAL_OPTIONS.map((opt) => {
                      const active = checkinIntervalSec === opt.seconds
                      return (
                        <button
                          key={opt.label}
                          type="button"
                          disabled={busyAction !== null}
                          onClick={() =>
                            void runAction(`interval-${opt.label}`, {
                              action: 'set_checkin_interval',
                              checkin_interval_sec: opt.seconds,
                            })
                          }
                          className={`px-2 py-1 rounded-md border text-[11px] font-medium font-mono tabular-nums cursor-pointer transition-colors disabled:opacity-60 ${
                            active
                              ? 'bg-[var(--bg-elevated)] border-[var(--border-strong)] text-[var(--text-primary)]'
                              : 'bg-transparent border-[var(--border-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
                          }`}
                        >
                          {opt.label}
                        </button>
                      )
                    })}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Open operator questions toggle */}
          {openOperatorQuestions > 0 && (
            <button
              type="button"
              onClick={onToggleQuestions}
              aria-pressed={questionsShown}
              className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                questionsShown
                  ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                  : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
              }`}
            >
              <HelpCircle size={12.5} style={{ color: 'var(--amber)' }} />
              <span className="tabular-nums">待答 ({openOperatorQuestions})</span>
            </button>
          )}
        </div>

        {/* Right cluster */}
        <div className="flex items-center gap-1 shrink-0">
          {/* Passive read-only usage observation text */}
          {showUsageBadge && (
            <span
              className="inline-flex items-center px-1.5 py-1 text-[11px] font-mono tabular-nums whitespace-nowrap"
              style={{ color: 'var(--text-muted)' }}
              title="累计用量观察（只读）"
            >
              {[usageTokenText && `${usageTokenText} tok`, usageCostText]
                .filter(Boolean)
                .join(' · ')}
            </span>
          )}

          {/* Member status summary trigger */}
          <div className="relative">
            <button
              type="button"
              onClick={() => togglePopover('members')}
              aria-expanded={openPopover === 'members'}
              className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
                openPopover === 'members'
                  ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                  : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
              }`}
            >
              {memberSummary.workingCount > 0 ? (
                <span
                  className="w-1.5 h-1.5 rounded-full dot-live shrink-0"
                  style={{ background: 'var(--accent)' }}
                />
              ) : (
                <Users size={12.5} className="shrink-0 opacity-75" />
              )}
              <span className="tabular-nums" style={{ color: memberSummary.workingCount > 0 ? 'var(--accent)' : undefined }}>
                {memberSummary.workingCount} 工作中
              </span>
              <span className="opacity-50">·</span>
              <span className="tabular-nums">{memberSummary.idleCount} 空闲</span>
              {memberSummary.issueCount > 0 && (
                <>
                  <span className="opacity-50">·</span>
                  <span className="tabular-nums" style={{ color: 'var(--amber)' }}>
                    {memberSummary.issueCount} 异常
                  </span>
                </>
              )}
            </button>

            {openPopover === 'members' && (
              <div
                className="absolute right-0 top-full mt-1.5 z-30 w-[336px] max-w-[90vw] rounded-xl border p-1.5"
                style={{
                  background: 'var(--bg-surface)',
                  borderColor: 'var(--border-strong)',
                  boxShadow: 'var(--shadow-md)',
                }}
              >
                <div
                  className="px-2 py-1 text-[10.5px] font-medium flex items-center justify-between"
                  style={{ color: 'var(--text-muted)' }}
                >
                  <span className="tabular-nums">成员状态 ({memberSummary.activeMembers.length})</span>
                  <span>点击查看详情</span>
                </div>
                <div className="max-h-[340px] overflow-y-auto scroller space-y-1">
                  {memberSummary.activeMembers.length === 0 ? (
                    <div
                      className="px-2.5 py-3 text-[12px] text-center"
                      style={{ color: 'var(--text-muted)' }}
                    >
                      暂无在席成员
                    </div>
                  ) : (
                    memberSummary.activeMembers.map((m) => {
                      const isWorking = memberSummary.workingSet.has(m.id)
                      const health = healthMeta(m.health_state)
                      const healthDetail = formatHealthDetail(m)
                      const hasIssue = m.health_state === 'cooldown' || m.health_state === 'failing'
                      const isSwitching = switchingMemberId === m.id
                      const subtitle =
                        m.status_line ||
                        (isWorking ? '工作中...' : m.muted ? '已静音' : '待命')

                      return (
                        <div
                          key={m.id}
                          className="rounded-lg transition-colors"
                          style={{
                            background: isSwitching ? 'var(--bg-elevated)' : 'transparent',
                            border: isSwitching
                              ? '1px solid var(--border-subtle)'
                              : '1px solid transparent',
                          }}
                        >
                          <div className="flex items-start gap-2 px-2 py-1.5 rounded-lg hover:bg-[var(--bg-hover)]">
                            <button
                              type="button"
                              onClick={() => {
                                setOpenPopover(null)
                                setSwitchingMemberId(null)
                                onInspectMember(m)
                              }}
                              className="flex items-center gap-2.5 min-w-0 flex-1 text-left cursor-pointer"
                            >
                              <AgentAvatar
                                name={m.name}
                                color={m.avatar_color}
                                driverId={m.driver_id}
                                model={m.model}
                                size={24}
                                working={isWorking}
                                muted={m.muted}
                              />
                              <div className="min-w-0 flex-1 space-y-0.5">
                                <div className="flex items-center gap-1.5 min-w-0">
                                  <span
                                    className="text-[12px] font-medium truncate"
                                    style={{ color: 'var(--text-primary)' }}
                                  >
                                    {memberHandle(m)}
                                  </span>
                                  <span
                                    className="w-1.5 h-1.5 rounded-full shrink-0"
                                    style={{ background: health.color }}
                                    title={`健康状态：${healthDetail || health.label}`}
                                  />
                                  {m.is_lead && (
                                    <span
                                      className="text-[10px] px-1 rounded shrink-0"
                                      style={{
                                        background: 'var(--bg-chip)',
                                        color: 'var(--text-secondary)',
                                      }}
                                    >
                                      主理
                                    </span>
                                  )}
                                </div>
                                <div
                                  className="text-[11px] truncate"
                                  style={{ color: 'var(--text-muted)' }}
                                >
                                  {subtitle}
                                </div>
                                {healthDetail && (
                                  <div
                                    className="text-[10.5px] truncate font-medium"
                                    style={{
                                      color:
                                        m.health_state === 'failing'
                                          ? 'var(--red)'
                                          : 'var(--amber)',
                                    }}
                                  >
                                    {healthDetail}
                                  </div>
                                )}
                                {m.pending_model_switch && (
                                  <div
                                    className="inline-flex items-center max-w-full px-1.5 py-[1px] rounded text-[10px] font-mono truncate"
                                    style={{
                                      background: 'var(--amber-soft)',
                                      color: 'var(--amber)',
                                    }}
                                    title={`待切模型：${m.pending_model_switch.driver_id}/${m.pending_model_switch.model}`}
                                  >
                                    待切模型 → {m.pending_model_switch.model}
                                  </div>
                                )}
                              </div>
                            </button>

                            {onSwitchMemberModel && (
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation()
                                  openSwitcher(m)
                                }}
                                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border text-[10.5px] font-medium shrink-0 cursor-pointer hover:brightness-95 mt-0.5"
                                style={{
                                  background:
                                    m.health_state === 'failing'
                                      ? 'var(--red-soft)'
                                      : m.health_state === 'cooldown'
                                        ? 'var(--amber-soft)'
                                        : 'var(--bg-surface)',
                                  borderColor:
                                    m.health_state === 'failing'
                                      ? 'var(--red)'
                                      : m.health_state === 'cooldown'
                                        ? 'var(--amber)'
                                        : 'var(--border-subtle)',
                                  color: hasIssue
                                    ? m.health_state === 'failing'
                                      ? 'var(--red)'
                                      : 'var(--amber)'
                                    : 'var(--text-secondary)',
                                }}
                              >
                                <ArrowLeftRight size={10} />
                                <span>换模型</span>
                              </button>
                            )}
                          </div>

                          {isSwitching && (
                            <div
                              onClick={(e) => e.stopPropagation()}
                              className="px-2 pb-2 pt-1.5 space-y-1.5 border-t"
                              style={{ borderColor: 'var(--border-subtle)' }}
                            >
                              <ModelPickerPopover
                                mode="single"
                                compact
                                align="right"
                                className="w-full"
                                providers={providers}
                                value={
                                  switchDriverId
                                    ? {
                                        driverId: switchDriverId,
                                        model: switchModel,
                                        effort: switchEffort,
                                      }
                                    : undefined
                                }
                                onSelect={(item) => {
                                  setSwitchDriverId(item.driverId)
                                  setSwitchModel(item.model)
                                  setSwitchEffort(item.effort || '')
                                }}
                                onOpenSettings={
                                  onOpenSettings
                                    ? () => {
                                        setOpenPopover(null)
                                        setSwitchingMemberId(null)
                                        onOpenSettings()
                                      }
                                    : undefined
                                }
                                onRefreshProviders={onRefreshProviders}
                                placeholder="选择目标模型..."
                                ariaLabel="选择切换目标模型"
                              />

                              {isWorking && (
                                <label
                                  className="inline-flex items-center gap-1.5 text-[11px] cursor-pointer"
                                  style={{ color: 'var(--text-secondary)' }}
                                >
                                  <input
                                    type="checkbox"
                                    checked={switchInterrupt}
                                    onChange={(e) => setSwitchInterrupt(e.target.checked)}
                                    className="accent-[var(--ink)]"
                                  />
                                  <span>立即中断切换</span>
                                </label>
                              )}

                              <div className="flex justify-end gap-1.5">
                                <button
                                  type="button"
                                  disabled={switchBusy}
                                  onClick={() => setSwitchingMemberId(null)}
                                  className="council-btn-surface px-2 py-0.5 rounded-md text-[11px] font-medium cursor-pointer disabled:opacity-60"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  disabled={switchBusy || !switchModel.trim()}
                                  onClick={() => void handleConfirmSwitch(m, isWorking)}
                                  className="council-btn-primary px-2.5 py-0.5 rounded-md text-[11px] font-medium cursor-pointer disabled:opacity-60"
                                >
                                  {switchBusy ? '切换中...' : '确认'}
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      )
                    })
                  )}
                </div>
              </div>
            )}
          </div>

          {/* Split-view toggle */}
          <button
            type="button"
            onClick={onToggleSplitView}
            aria-pressed={splitView}
            title={splitView ? '关闭主管分屏' : '打开主管控制台分屏'}
            className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[12px] font-medium cursor-pointer transition-colors whitespace-nowrap ${
              splitView
                ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
            }`}
          >
            <Columns2 size={12.5} className="shrink-0 opacity-80" />
            <span>分屏主管</span>
          </button>
        </div>
      </div>
    </div>
  )
}
