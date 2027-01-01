import { useMemo, useState } from 'react'
import { AlertTriangle, AtSign, ChevronDown, ChevronUp, RefreshCw, Scale, Zap } from 'lucide-react'
import type { ChatMessage, RoomMember, WorktreeConflict } from '../../types'

export interface PingBarProps {
  messages: ChatMessage[]
  lastReadSeq: number
  members?: RoomMember[]
  worktreeConflicts?: WorktreeConflict[]
  resolvedBlockerSeqs?: number[]
  checkingBlockers?: boolean
  onCheckBlockers?: () => Promise<void> | void
  onJumpToSeq: (seq: number) => void
}

type PingGroupKey = 'at_me' | 'milestone' | 'blocker_health' | 'challenge'

interface PingGroup {
  key: PingGroupKey
  label: string
  items: ChatMessage[]
  hasUnread: boolean
  highlighted?: boolean
  visible?: boolean
  liveCount?: number
  colorVar: string
  softVar: string
  Icon: typeof AtSign
}

const HUMAN_MENTION_TARGETS = new Set(['operator', '我', 'user', '人类'])
const HUMAN_MENTION_REGEX = /@(?:operator|user|我|人类)(?=$|[\s,;，；。！？!?()\[\]{}:：])/i
const RECOVERY_TEXT_RE = /自动恢复在线|已恢复调度|已平滑切换模型|状态已恢复/

function isMentioningHuman(msg: ChatMessage): boolean {
  if (msg.role === 'user' || msg.role === 'human') return false
  if (
    Array.isArray(msg.mentions) &&
    msg.mentions.some((m) => HUMAN_MENTION_TARGETS.has(String(m).trim().toLowerCase()))
  ) {
    return true
  }
  return HUMAN_MENTION_REGEX.test(msg.text || '')
}

export function PingBar({
  messages,
  lastReadSeq,
  members,
  worktreeConflicts,
  resolvedBlockerSeqs,
  checkingBlockers,
  onCheckBlockers,
  onJumpToSeq,
}: PingBarProps) {
  const [cursors, setCursors] = useState<Partial<Record<PingGroupKey, number>>>({})

  const groups = useMemo<PingGroup[]>(() => {
    const resolvedSet = new Set(resolvedBlockerSeqs || [])
    const memberMap = new Map((members || []).map((m) => [m.id, m]))
    const latestSuccessSeqByMember = new Map<string, number>()

    for (const msg of messages) {
      if (
        typeof msg.seq === 'number' &&
        msg.seq > 0 &&
        msg.member_id &&
        msg.role === 'assistant' &&
        msg.signal !== 'blocker' &&
        msg.kind !== 'error' &&
        msg.kind !== 'health'
      ) {
        const prevMax = latestSuccessSeqByMember.get(msg.member_id) || 0
        if (msg.seq > prevMax) {
          latestSuccessSeqByMember.set(msg.member_id, msg.seq)
        }
      }
    }

    const unhealthyMembers = (members || []).filter(
      (m) => !m.removed && (m.health_state === 'failing' || m.health_state === 'cooldown'),
    )
    const activeConflicts = (worktreeConflicts || []).length

    const atMe: ChatMessage[] = []
    const milestones: ChatMessage[] = []
    const blockers: ChatMessage[] = []
    const challenges: ChatMessage[] = []
    let hasHardBlocker = false

    for (const msg of messages) {
      if (typeof msg.seq !== 'number' || msg.seq <= 0) continue
      if (isMentioningHuman(msg)) atMe.push(msg)
      if (msg.signal === 'milestone') milestones.push(msg)
      if (msg.signal === 'blocker' || msg.signal === 'health') {
        let active = true
        if (resolvedSet.has(msg.seq)) active = false
        else if (msg.health_resolved === true) active = false
        else if (RECOVERY_TEXT_RE.test(msg.text || '')) active = false
        else if (msg.signal === 'health' && msg.member_id) {
          const mem = memberMap.get(msg.member_id)
          if (mem && (mem.removed || (mem.health_state || 'ok') === 'ok')) {
            active = false
          }
        } else if (msg.signal === 'blocker' && msg.member_id) {
          if ((latestSuccessSeqByMember.get(msg.member_id) || 0) > msg.seq) {
            active = false
          }
        }

        if (active) {
          blockers.push(msg)
          if (msg.signal === 'blocker') hasHardBlocker = true
        }
      }
      if (msg.role === 'challenge') challenges.push(msg)
    }

    const hasBlockerPill =
      blockers.length > 0 || unhealthyMembers.length > 0 || activeConflicts > 0
    const isBlockerSevere =
      hasHardBlocker ||
      activeConflicts > 0 ||
      unhealthyMembers.some((m) => m.health_state === 'failing')
    const blockerHasUnread = blockers.some((m) => m.seq > lastReadSeq)

    const defs: PingGroup[] = [
      {
        key: 'at_me',
        label: '@我',
        items: atMe,
        hasUnread: atMe.some((m) => m.seq > lastReadSeq),
        colorVar: 'var(--blue)',
        softVar: 'var(--blue-soft)',
        Icon: AtSign,
      },
      {
        key: 'milestone',
        label: '里程碑',
        items: milestones,
        hasUnread: milestones.some((m) => m.seq > lastReadSeq),
        colorVar: 'var(--accent)',
        softVar: 'var(--accent-soft)',
        Icon: Zap,
      },
      {
        key: 'blocker_health',
        label: '阻塞/异常',
        items: blockers,
        hasUnread: blockerHasUnread,
        highlighted: blockerHasUnread || unhealthyMembers.length > 0 || activeConflicts > 0,
        visible: hasBlockerPill,
        liveCount: unhealthyMembers.length + activeConflicts,
        colorVar: isBlockerSevere ? 'var(--red)' : 'var(--amber)',
        softVar: isBlockerSevere ? 'var(--red-soft)' : 'var(--amber-soft)',
        Icon: AlertTriangle,
      },
      {
        key: 'challenge',
        label: '盲审',
        items: challenges,
        hasUnread: challenges.some((m) => m.seq > lastReadSeq),
        colorVar: 'var(--violet)',
        softVar: 'var(--violet-soft)',
        Icon: Scale,
      },
    ]

    return defs.filter((g) => (g.visible !== undefined ? g.visible : g.items.length > 0))
  }, [messages, lastReadSeq, members, worktreeConflicts, resolvedBlockerSeqs])

  if (groups.length === 0) return null

  const jumpGroup = (group: PingGroup, delta: -1 | 1) => {
    const len = group.items.length
    if (len === 0) return
    const prev = cursors[group.key]
    let nextIdx: number
    if (prev === undefined || prev < 0 || prev >= len) {
      const firstUnread = group.items.findIndex((m) => m.seq > lastReadSeq)
      nextIdx = firstUnread >= 0 ? firstUnread : delta < 0 ? len - 1 : 0
    } else {
      nextIdx = (prev + delta + len) % len
    }
    setCursors((state) => ({ ...state, [group.key]: nextIdx }))
    const target = group.items[nextIdx]
    if (target) onJumpToSeq(target.seq)
  }

  return (
    <div className="shrink-0" style={{ background: 'var(--bg-app)' }}>
      <div
        className="mx-auto px-5 pt-2 pb-1.5 flex items-center flex-wrap gap-2"
        style={{ maxWidth: 'var(--chat-max-w)' }}
        role="toolbar"
        aria-label="关键信号跳转"
      >
        {groups.map((group) => {
          const { Icon, key, label, items, hasUnread, highlighted, liveCount, colorVar, softVar } =
            group
          const rawCursor = cursors[key]
          const activeIdx =
            rawCursor !== undefined && rawCursor >= 0 && rawCursor < items.length
              ? rawCursor
              : undefined
          const counterText =
            items.length > 0
              ? activeIdx !== undefined
                ? `${activeIdx + 1}/${items.length}`
                : String(items.length)
              : String(liveCount || 0)
          const isTinted = Boolean(highlighted ?? hasUnread)

          return (
            <div
              key={key}
              className="inline-flex items-center rounded-xl border overflow-hidden text-[13px] font-medium min-h-[34px] transition-colors duration-150"
              style={{
                background: isTinted ? softVar : 'var(--bg-elevated)',
                borderColor: isTinted ? 'transparent' : 'var(--border-subtle)',
                color: isTinted ? colorVar : 'var(--text-secondary)',
              }}
            >
              <button
                type="button"
                onClick={() => {
                  if (key === 'blocker_health' && items.length === 0) {
                    void onCheckBlockers?.()
                    return
                  }
                  jumpGroup(group, 1)
                }}
                title={
                  key === 'blocker_health' && items.length === 0
                    ? '当前存在活跃异常或冲突，点击检测'
                    : `跳转到${label}${hasUnread ? '（含未读）' : ''}`
                }
                className="inline-flex items-center gap-2 px-3.5 py-1.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
              >
                <Icon size={15} className="shrink-0" style={{ color: colorVar }} />
                <span>{label}</span>
                <span className="font-mono tabular-nums text-[12px] opacity-80">{counterText}</span>
                {hasUnread && (
                  <span
                    className="w-2 h-2 rounded-full shrink-0"
                    style={{ background: colorVar }}
                    aria-label="有未读"
                  />
                )}
              </button>

              {items.length > 1 && (
                <div
                  className="inline-flex items-center border-l"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <button
                    type="button"
                    onClick={() => jumpGroup(group, -1)}
                    aria-label={`上一条${label}`}
                    title={`上一条${label}`}
                    className="px-2 py-1.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <ChevronUp size={15} />
                  </button>
                  <button
                    type="button"
                    onClick={() => jumpGroup(group, 1)}
                    aria-label={`下一条${label}`}
                    title={`下一条${label}`}
                    className="px-2 py-1.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <ChevronDown size={15} />
                  </button>
                </div>
              )}

              {key === 'blocker_health' && onCheckBlockers && (
                <button
                  type="button"
                  disabled={checkingBlockers}
                  onClick={() => void onCheckBlockers()}
                  aria-label="检测阻塞或异常是否已解除"
                  title="检测阻塞或异常是否已解除，已解决将自动消失"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 border-l text-[12.5px] font-medium cursor-pointer hover:bg-[var(--bg-hover)] transition-colors disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap"
                  style={{ borderColor: 'var(--border-subtle)', color: 'var(--text-primary)' }}
                >
                  <RefreshCw size={13.5} className={checkingBlockers ? 'animate-spin shrink-0' : 'shrink-0'} />
                  <span>{checkingBlockers ? '检测中' : '检测'}</span>
                </button>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
