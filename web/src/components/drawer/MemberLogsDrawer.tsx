import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  Brain,
  ChevronDown,
  ChevronRight,
  Code2,
  FileCode2,
  Globe,
  Loader2,
  RefreshCw,
  Terminal,
} from 'lucide-react'
import { api } from '../../api'
import type { MemberHealthState, MemberLogEntry, RoomMember, TurnStep } from '../../types'
import { AgentAvatar } from '../ui/Avatar'
import { formatDuration, formatTokens } from '../../utils'

export interface MemberLogsDrawerProps {
  roomId: string
  member: RoomMember
  onBack: () => void
}

function StepIcon({ kind }: { kind?: string }) {
  if (kind === 'thinking') return <Brain size={12} style={{ color: 'var(--violet)' }} />
  if (kind === 'write') return <FileCode2 size={12} style={{ color: 'var(--amber)' }} />
  if (kind === 'cmd') return <Terminal size={12} style={{ color: 'var(--blue)' }} />
  if (kind === 'web') return <Globe size={12} style={{ color: 'var(--accent)' }} />
  return <FileCode2 size={12} style={{ color: 'var(--text-secondary)' }} />
}

function formatLogTime(ts?: number): { short: string; full: string } {
  if (typeof ts !== 'number' || Number.isNaN(ts)) return { short: '—', full: '' }
  const d = new Date(ts < 1e12 ? ts * 1000 : ts)
  if (Number.isNaN(d.getTime())) return { short: '—', full: '' }
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  const timePart = d.toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
  const datePart = d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
  return {
    short: sameDay ? timePart : `${datePart} ${timePart}`,
    full: d.toLocaleString('zh-CN', { hour12: false }),
  }
}

function healthBadgeStyle(state?: MemberHealthState): {
  label: string
  bg: string
  color: string
} {
  if (state === 'failing') {
    return { label: '故障', bg: 'var(--red-soft)', color: 'var(--red)' }
  }
  if (state === 'cooldown') {
    return { label: '冷却', bg: 'var(--amber-soft)', color: 'var(--amber)' }
  }
  return { label: '正常', bg: 'var(--accent-soft)', color: 'var(--accent)' }
}

function statusBadgeStyle(status: string): { bg: string; color: string } {
  const s = (status || '').toLowerCase()
  if (s === 'error' || s === 'failed') {
    return { bg: 'var(--red-soft)', color: 'var(--red)' }
  }
  if (s === 'cancelled' || s === 'stopped' || s === 'cooldown') {
    return { bg: 'var(--amber-soft)', color: 'var(--amber)' }
  }
  if (s === 'running' || s === 'streaming') {
    return { bg: 'var(--blue-soft)', color: 'var(--blue)' }
  }
  return { bg: 'var(--accent-soft)', color: 'var(--accent)' }
}

function CollapsibleSection({
  title,
  badge,
  defaultOpen = false,
  children,
}: {
  title: string
  badge?: string
  defaultOpen?: boolean
  children: React.ReactNode
}) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div
      className="rounded-lg border overflow-hidden"
      style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface)' }}
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full px-2.5 py-1.5 flex items-center gap-1.5 text-[11px] font-medium cursor-pointer hover:bg-[var(--bg-hover)] text-left"
        style={{ color: 'var(--text-secondary)' }}
      >
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        <span>{title}</span>
        {badge && (
          <span className="ml-auto font-mono tabular-nums text-[10px]" style={{ color: 'var(--text-muted)' }}>
            {badge}
          </span>
        )}
      </button>
      {open && (
        <div
          className="px-2.5 py-2 border-t"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          {children}
        </div>
      )}
    </div>
  )
}

function LogStepRow({ step }: { step: TurnStep }) {
  const stepStatus =
    step.status ?? (step.state === 'run' ? 'running' : step.state === 'no' ? 'error' : 'done')
  const detail = step.command || step.detail || step.text
  return (
    <div className="flex items-start gap-2 text-[11px]">
      <div className="mt-0.5 shrink-0">
        {stepStatus === 'running' ? (
          <Loader2 size={12} className="animate-spin" style={{ color: 'var(--accent)' }} />
        ) : stepStatus === 'error' ? (
          <AlertCircle size={12} style={{ color: 'var(--red)' }} />
        ) : (
          <StepIcon kind={step.kind} />
        )}
      </div>
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex items-center flex-wrap gap-1.5">
          <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
            {step.label || step.tool || step.kind || '步骤'}
          </span>
          {step.path && (
            <code
              className="text-[10px] px-1 py-[1px] rounded break-all"
              style={{ background: 'var(--bg-code)', color: 'var(--text-secondary)' }}
            >
              {step.path}
            </code>
          )}
          {typeof step.exit_code === 'number' && (
            <span
              className="text-[10px] px-1 py-[1px] rounded font-mono tabular-nums"
              style={{
                background: step.exit_code === 0 ? 'var(--accent-soft)' : 'var(--red-soft)',
                color: step.exit_code === 0 ? 'var(--accent)' : 'var(--red)',
              }}
            >
              exit {step.exit_code}
            </span>
          )}
          {typeof step.duration_ms === 'number' && step.duration_ms > 0 && (
            <span className="text-[10px] font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
              {formatDuration(step.duration_ms)}
            </span>
          )}
        </div>
        {detail && (
          <div
            className="font-mono text-[10px] break-all whitespace-pre-wrap px-1.5 py-1 rounded"
            style={{ background: 'var(--bg-code)', color: 'var(--text-muted)' }}
          >
            {detail}
          </div>
        )}
      </div>
    </div>
  )
}

function LogEntryCard({ entry }: { entry: MemberLogEntry }) {
  const time = formatLogTime(entry.at)
  const statusStyle = statusBadgeStyle(entry.status)
  const durationMs =
    entry.usage?.duration_ms ??
    (typeof entry.seconds === 'number' ? entry.seconds * 1000 : undefined)
  const durationText = formatDuration(durationMs)
  const totalTokens =
    entry.usage?.total_tokens ||
    (entry.usage?.input_tokens || 0) + (entry.usage?.output_tokens || 0)
  const tokenText = formatTokens(totalTokens)
  const stepList = entry.steps || []
  const hasAction = Boolean(entry.action_parsed && Object.keys(entry.action_parsed).length > 0)

  return (
    <article
      className="rounded-xl border p-2.5 space-y-2 transition-[border-color,box-shadow] duration-150"
      style={{
        background: 'var(--bg-elevated)',
        borderColor:
          entry.status === 'error' || entry.status === 'failed'
            ? 'var(--red)'
            : 'var(--border-subtle)',
        boxShadow: 'var(--surface-highlight), var(--shadow-xs)',
      }}
    >
      {/* Card header */}
      <div className="flex items-center flex-wrap gap-1.5 text-[10.5px]">
        <span className="font-mono tabular-nums" style={{ color: 'var(--text-muted)' }} title={time.full}>
          {time.short}
        </span>
        {typeof entry.seq === 'number' && (
          <span
            className="px-1.5 py-[1px] rounded font-mono tabular-nums"
            style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
          >
            #{entry.seq}
          </span>
        )}
        {entry.wake_reason && (
          <span
            className="px-1.5 py-[1px] rounded font-medium"
            style={{ background: 'var(--blue-soft)', color: 'var(--blue)' }}
          >
            {entry.wake_reason}
          </span>
        )}
        <span
          className="px-1.5 py-[1px] rounded font-medium"
          style={{ background: statusStyle.bg, color: statusStyle.color }}
        >
          {entry.status}
        </span>
        {(durationText || tokenText) && (
          <span className="ml-auto font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
            {[durationText, tokenText && `${tokenText} tok`].filter(Boolean).join(' · ')}
          </span>
        )}
      </div>

      {entry.error && (
        <div
          className="rounded-lg px-2 py-1.5 text-[11px] break-words"
          style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
        >
          {entry.error}
        </div>
      )}

      {entry.thinking?.trim() && (
        <CollapsibleSection title="思考过程" badge={`${entry.thinking.length} 字`}>
          <pre
            className="m-0 whitespace-pre-wrap break-words font-mono text-[10.5px] leading-relaxed max-h-[220px] overflow-y-auto scroller p-2 rounded"
            style={{ background: 'var(--bg-code)', color: 'var(--text-secondary)' }}
          >
            {entry.thinking}
          </pre>
        </CollapsibleSection>
      )}

      {stepList.length > 0 && (
        <div
          className="rounded-lg border p-2 space-y-2"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-surface)' }}
        >
          <div className="text-[11px] font-medium tabular-nums" style={{ color: 'var(--text-secondary)' }}>
            工具步骤 ({stepList.length})
          </div>
          <div className="space-y-1.5">
            {stepList.map((st, idx) => (
              <LogStepRow key={st.id || idx} step={st} />
            ))}
          </div>
        </div>
      )}

      {hasAction && (
        <div
          className="rounded-lg border overflow-hidden"
          style={{ borderColor: 'var(--violet)', background: 'var(--bg-surface)' }}
        >
          <div
            className="px-2 py-1 flex items-center gap-1.5 text-[10.5px] font-semibold"
            style={{ background: 'var(--violet-soft)', color: 'var(--violet)' }}
          >
            <Code2 size={11} />
            <span>council-action</span>
          </div>
          <pre
            className="m-0 p-2 font-mono text-[10.5px] leading-relaxed overflow-x-auto scroller max-h-[200px]"
            style={{ background: 'var(--bg-code)', color: 'var(--text-primary)' }}
          >
            {JSON.stringify(entry.action_parsed, null, 2)}
          </pre>
        </div>
      )}

      {entry.raw_text?.trim() && (
        <CollapsibleSection title="原始回复文本" badge={`${entry.raw_text.length} 字`}>
          <pre
            className="m-0 whitespace-pre-wrap break-words font-mono text-[10.5px] leading-relaxed max-h-[240px] overflow-y-auto scroller p-2 rounded"
            style={{ background: 'var(--bg-code)', color: 'var(--text-primary)' }}
          >
            {entry.raw_text}
          </pre>
        </CollapsibleSection>
      )}
    </article>
  )
}

export function MemberLogsDrawer({ roomId, member, onBack }: MemberLogsDrawerProps) {
  const [logs, setLogs] = useState<MemberLogEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const fetchLogs = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await api.getMemberLogs(roomId, member.id, 50)
      return Array.isArray(res.logs) ? res.logs : []
    } catch (err) {
      throw err instanceof Error ? err : new Error('加载日志失败')
    }
  }, [roomId, member.id])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    api
      .getMemberLogs(roomId, member.id, 50)
      .then((res) => {
        if (!active) return
        setLogs(Array.isArray(res.logs) ? res.logs : [])
      })
      .catch((err) => {
        if (!active) return
        setError(err instanceof Error ? err.message : '加载日志失败')
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [roomId, member.id])

  const handleRefresh = async () => {
    try {
      const next = await fetchLogs()
      setLogs(next)
    } catch (err) {
      setError(err instanceof Error ? err.message : '加载日志失败')
    } finally {
      setLoading(false)
    }
  }

  const orderedLogs = useMemo(() => {
    return [...logs].sort((a, b) => (b.at || 0) - (a.at || 0))
  }, [logs])

  const health = healthBadgeStyle(member.health_state)
  const healthTitle =
    member.health_state === 'cooldown' && member.cooldown_until
      ? `冷却至 ${formatLogTime(member.cooldown_until).full}`
      : member.consecutive_failures
        ? `连续失败 ${member.consecutive_failures} 次`
        : undefined
  const statusLine = (member.status_line || '').slice(0, 140)

  return (
    <div className="space-y-3">
      {/* Header */}
      <div
        className="rounded-xl border p-3 space-y-2.5"
        style={{
          background: 'var(--bg-elevated)',
          borderColor: 'var(--border-subtle)',
          boxShadow: 'var(--surface-highlight), var(--shadow-xs)',
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            onClick={onBack}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[12px] font-medium cursor-pointer hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-secondary)' }}
          >
            <ArrowLeft size={13} />
            <span>返回成员</span>
          </button>

          <button
            type="button"
            onClick={handleRefresh}
            disabled={loading}
            aria-label="刷新日志"
            title="刷新日志"
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-50"
            style={{ borderColor: 'var(--border-subtle)', color: 'var(--text-secondary)' }}
          >
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
            <span>刷新</span>
          </button>
        </div>

        <div className="flex items-start gap-2.5">
          <AgentAvatar
            name={member.name}
            color={member.avatar_color}
            driverId={member.driver_id}
            model={member.model}
            size={36}
            showBadge
            working={member.status === 'working'}
            muted={member.muted}
            removed={member.removed}
          />
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex items-center flex-wrap gap-1.5">
              <span className="text-[13px] font-semibold truncate">{member.name}</span>
              {member.handle && (
                <span className="text-[11px] font-mono" style={{ color: 'var(--text-muted)' }}>
                  @{member.handle}
                </span>
              )}
            </div>
            <div className="flex items-center flex-wrap gap-1.5">
              <span
                className="px-1.5 py-[1px] rounded text-[10.5px] font-mono truncate max-w-[180px]"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
              >
                {member.model || member.driver_id}
              </span>
              <span
                className="px-1.5 py-[1px] rounded text-[10.5px] font-medium"
                style={{ background: health.bg, color: health.color }}
                title={healthTitle}
              >
                {health.label}
              </span>
            </div>
          </div>
        </div>

        {statusLine && (
          <div
            className="rounded-lg px-2.5 py-1.5 text-[11.5px] leading-snug break-words"
            style={{ background: 'var(--bg-code)', color: 'var(--text-secondary)' }}
          >
            {statusLine}
          </div>
        )}
      </div>

      {/* Body states */}
      {loading && logs.length === 0 ? (
        <div
          className="py-10 flex flex-col items-center gap-2 text-[12px]"
          style={{ color: 'var(--text-muted)' }}
        >
          <Loader2 size={18} className="animate-spin" style={{ color: 'var(--accent)' }} />
          <span>正在加载私密日志...</span>
        </div>
      ) : error ? (
        <div
          className="rounded-xl border p-3 text-[12px] space-y-2"
          style={{
            background: 'var(--red-soft)',
            borderColor: 'var(--red)',
            color: 'var(--red)',
            boxShadow: 'var(--shadow-xs)',
          }}
        >
          <div className="flex items-center gap-1.5 font-medium">
            <AlertCircle size={14} />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={handleRefresh}
            className="px-2.5 py-1 rounded-lg border text-[11.5px] cursor-pointer"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--red)',
              color: 'var(--red)',
            }}
          >
            重试
          </button>
        </div>
      ) : orderedLogs.length === 0 ? (
        <div
          className="rounded-xl border py-10 px-4 text-center text-[12px]"
          style={{
            background: 'var(--bg-elevated)',
            borderColor: 'var(--border-subtle)',
            color: 'var(--text-muted)',
            boxShadow: 'var(--surface-highlight), var(--shadow-xs)',
          }}
        >
          暂无回合日志
        </div>
      ) : (
        <div className="space-y-2.5">
          {orderedLogs.map((entry) => (
            <LogEntryCard key={entry.id} entry={entry} />
          ))}
        </div>
      )}
    </div>
  )
}
