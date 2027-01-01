import { useMemo, useState } from 'react'
import { AlertTriangle, AtSign, ChevronDown, ChevronUp, Scale, Zap } from 'lucide-react'
import type { ChatMessage } from '../../types'

export interface PingBarProps {
  messages: ChatMessage[]
  lastReadSeq: number
  onJumpToSeq: (seq: number) => void
}

type PingGroupKey = 'at_me' | 'milestone' | 'blocker_health' | 'challenge'

interface PingGroup {
  key: PingGroupKey
  label: string
  items: ChatMessage[]
  hasUnread: boolean
  colorVar: string
  softVar: string
  Icon: typeof AtSign
}

const HUMAN_MENTION_TARGETS = new Set(['operator', '我', 'user', '人类'])
const HUMAN_MENTION_REGEX = /@(?:operator|user|我|人类)(?=$|[\s,;，；。！？!?()\[\]{}:：])/i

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

export function PingBar({ messages, lastReadSeq, onJumpToSeq }: PingBarProps) {
  const [cursors, setCursors] = useState<Partial<Record<PingGroupKey, number>>>({})

  const groups = useMemo<PingGroup[]>(() => {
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
        blockers.push(msg)
        if (msg.signal === 'blocker') hasHardBlocker = true
      }
      if (msg.role === 'challenge') challenges.push(msg)
    }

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
        hasUnread: blockers.some((m) => m.seq > lastReadSeq),
        colorVar: hasHardBlocker ? 'var(--red)' : 'var(--amber)',
        softVar: hasHardBlocker ? 'var(--red-soft)' : 'var(--amber-soft)',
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

    return defs.filter((g) => g.items.length > 0)
  }, [messages, lastReadSeq])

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
        className="max-w-[780px] mx-auto px-5 pt-2 pb-0.5 flex items-center flex-wrap gap-1.5"
        role="toolbar"
        aria-label="关键信号跳转"
      >
        {groups.map((group) => {
          const { Icon, key, label, items, hasUnread, colorVar, softVar } = group
          const rawCursor = cursors[key]
          const activeIdx =
            rawCursor !== undefined && rawCursor >= 0 && rawCursor < items.length
              ? rawCursor
              : undefined
          const counterText =
            activeIdx !== undefined ? `${activeIdx + 1}/${items.length}` : String(items.length)

          return (
            <div
              key={key}
              className="inline-flex items-center rounded-lg border overflow-hidden text-[11.5px] font-medium transition-colors duration-150"
              style={{
                background: hasUnread ? softVar : 'var(--bg-elevated)',
                borderColor: hasUnread ? 'transparent' : 'var(--border-subtle)',
                color: hasUnread ? colorVar : 'var(--text-secondary)',
              }}
            >
              <button
                type="button"
                onClick={() => jumpGroup(group, 1)}
                title={`跳转到${label}${hasUnread ? '（含未读）' : ''}`}
                className="inline-flex items-center gap-1.5 px-2.5 py-0.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
              >
                <Icon size={12} className="shrink-0" style={{ color: colorVar }} />
                <span>{label}</span>
                <span className="font-mono tabular-nums text-[10.5px] opacity-80">{counterText}</span>
                {hasUnread && (
                  <span
                    className="w-1.5 h-1.5 rounded-full shrink-0"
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
                    className="px-1 py-0.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <ChevronUp size={12} />
                  </button>
                  <button
                    type="button"
                    onClick={() => jumpGroup(group, 1)}
                    aria-label={`下一条${label}`}
                    title={`下一条${label}`}
                    className="px-1 py-0.5 cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <ChevronDown size={12} />
                  </button>
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
