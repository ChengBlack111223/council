import { useEffect, useMemo, useRef, useState } from 'react'
import { ClipboardCheck, Compass, Send, Sparkles, X } from 'lucide-react'
import type { ChatMessage, RoomDetail } from '../../types'
import { formatShortTime } from '../../utils'
import { Markdown } from '../ui/Markdown'

export interface DirectorSplitPaneProps {
  detail: RoomDetail
  onSendDirectorMessage: (text: string) => Promise<void>
  onClose: () => void
}

const DEFAULT_WIDTH = 360
const MIN_WIDTH = 280
const MAX_WIDTH = 480

function clampWidth(w: number): number {
  return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, w))
}

function renderScorecardMeta(scorecard: Record<string, unknown>) {
  const entries = Object.entries(scorecard).filter(
    ([, val]) =>
      val !== null &&
      val !== undefined &&
      (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean'),
  )
  if (entries.length === 0) return null
  return (
    <div className="flex flex-wrap gap-1.5 mb-1.5">
      {entries.slice(0, 6).map(([key, val]) => (
        <span
          key={key}
          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[11px] font-mono"
          style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
        >
          <span style={{ color: 'var(--text-muted)' }}>{key}:</span>
          <span style={{ color: 'var(--text-primary)' }}>{String(val)}</span>
        </span>
      ))}
    </div>
  )
}

export function DirectorSplitPane({
  detail,
  onSendDirectorMessage,
  onClose,
}: DirectorSplitPaneProps) {
  const [width, setWidth] = useState(DEFAULT_WIDTH)
  const [dragging, setDragging] = useState(false)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [errorText, setErrorText] = useState<string | null>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const stickToBottomRef = useRef(true)

  const directorMember = useMemo(() => {
    const dirId = detail.unattended?.director_member_id ?? detail.room.unattended?.director_member_id
    if (dirId) {
      const found = detail.members.find((m) => m.id === dirId)
      if (found) return found
    }
    return detail.members.find((m) => m.is_lead && !m.removed) ?? null
  }, [detail.members, detail.unattended?.director_member_id, detail.room.unattended?.director_member_id])

  const directorMessages = useMemo<ChatMessage[]>(() => {
    return (detail.messages || [])
      .filter((m) => m.channel === 'director' || m.signal === 'steer' || m.kind === 'scorecard')
      .slice()
      .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
  }, [detail.messages])

  const activeDirectorTurns = useMemo(() => {
    return (detail.active_turns || []).filter((t) => t.channel === 'director')
  }, [detail.active_turns])

  const streamDigest = activeDirectorTurns.map((t) => `${t.member_id}:${(t.text || '').length}`).join('|')

  useEffect(() => {
    if (!stickToBottomRef.current) return
    const el = scrollRef.current
    if (el) {
      el.scrollTop = el.scrollHeight
    }
  }, [directorMessages.length, streamDigest])

  useEffect(() => {
    if (!dragging) return
    const handleMove = (ev: PointerEvent) => {
      const pane = scrollRef.current?.closest('aside')
      if (!pane) return
      const rect = pane.getBoundingClientRect()
      setWidth(clampWidth(ev.clientX - rect.left))
    }
    const handleUp = () => setDragging(false)
    window.addEventListener('pointermove', handleMove)
    window.addEventListener('pointerup', handleUp)
    return () => {
      window.removeEventListener('pointermove', handleMove)
      window.removeEventListener('pointerup', handleUp)
    }
  }, [dragging])

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64
  }

  const handleSend = async () => {
    const trimmed = draft.trim()
    if (!trimmed || sending) return
    setSending(true)
    setErrorText(null)
    try {
      await onSendDirectorMessage(trimmed)
      setDraft('')
      stickToBottomRef.current = true
    } catch (err) {
      setErrorText(err instanceof Error ? err.message : '发送失败，请重试')
    } finally {
      setSending(false)
    }
  }

  const directorBadgeText = directorMember
    ? (directorMember.handle || directorMember.name).replace(/^@/, '')
    : null

  return (
    <aside
      className="shrink-0 relative flex flex-col h-full border-r min-w-[280px] max-w-[480px]"
      style={{
        width,
        background: 'var(--bg-elevated)',
        borderColor: 'var(--border-subtle)',
      }}
      aria-label="主管控制台"
    >
      {/* Header */}
      <div
        className="h-[46px] px-3.5 border-b flex items-center justify-between gap-2 shrink-0"
        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
      >
        <div className="flex items-center gap-2 min-w-0">
          <Compass size={15} style={{ color: 'var(--violet)' }} className="shrink-0" />
          <span
            className="text-[13px] font-semibold truncate"
            style={{ color: 'var(--text-primary)' }}
          >
            主管控制台
          </span>
          {directorBadgeText && (
            <span
              className="text-[11px] font-mono px-1.5 py-0.5 rounded-md truncate max-w-[120px]"
              style={{ background: 'var(--violet-soft)', color: 'var(--violet)' }}
              title={directorMember?.name}
            >
              @{directorBadgeText}
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭分屏"
          title="关闭主管分屏"
          className="p-1 rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer shrink-0"
          style={{ color: 'var(--text-secondary)' }}
        >
          <X size={15} />
        </button>
      </div>

      {/* Body */}
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="flex-1 min-h-0 overflow-y-auto scroller px-3 py-3 space-y-2.5"
      >
        {directorMessages.length === 0 && activeDirectorTurns.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center px-4 gap-2">
            <div
              className="w-9 h-9 rounded-full flex items-center justify-center"
              style={{ background: 'var(--violet-soft)', color: 'var(--violet)' }}
            >
              <Compass size={18} />
            </div>
            <div className="text-[12.5px] font-medium" style={{ color: 'var(--text-secondary)' }}>
              暂无主管记录
            </div>
            <div className="text-[11.5px] leading-relaxed" style={{ color: 'var(--text-muted)' }}>
              可在下方直接给主管发送指示，或开启无人值守等待定期巡检与汇报。
            </div>
          </div>
        ) : (
          <>
            {directorMessages.map((msg, idx) => {
              const isUser = msg.role === 'user' || msg.role === 'human'
              const isScorecard = msg.kind === 'scorecard'
              const isSteer = msg.signal === 'steer'
              const timeText = formatShortTime(msg.ts ?? msg.at)
              const author = msg.member_name || msg.author_name || (isUser ? '你' : '主管')

              if (isUser) {
                return (
                  <div key={msg.id || `${msg.seq}-${idx}`} className="flex flex-col items-end gap-1">
                    <div
                      className="max-w-[90%] rounded-xl rounded-tr-sm px-3 py-2 text-[12.5px] leading-relaxed whitespace-pre-wrap"
                      style={{
                        background: 'var(--bg-user-bubble)',
                        color: 'var(--text-user-bubble)',
                      }}
                    >
                      {msg.text}
                    </div>
                    {timeText && (
                      <span className="text-[10.5px] px-1" style={{ color: 'var(--text-muted)' }}>
                        {timeText}
                      </span>
                    )}
                  </div>
                )
              }

              return (
                <div
                  key={msg.id || `${msg.seq}-${idx}`}
                  className="rounded-xl border px-3 py-2 space-y-1.5"
                  style={{
                    background: isSteer ? 'var(--violet-soft)' : 'var(--bg-surface)',
                    borderColor: isScorecard || isSteer
                      ? 'var(--border-strong)'
                      : 'var(--border-subtle)',
                  }}
                >
                  <div className="flex items-center justify-between gap-2 text-[11px]">
                    <div className="flex items-center gap-1.5 min-w-0">
                      {isScorecard ? (
                        <ClipboardCheck size={12} style={{ color: 'var(--accent)' }} />
                      ) : isSteer ? (
                        <Sparkles size={12} style={{ color: 'var(--violet)' }} />
                      ) : (
                        <Compass size={12} style={{ color: 'var(--violet)' }} />
                      )}
                      <span
                        className="font-semibold truncate"
                        style={{ color: 'var(--text-primary)' }}
                      >
                        {author}
                      </span>
                      {isScorecard && (
                        <span
                          className="px-1.5 py-0.2 rounded text-[10px] font-medium shrink-0"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          评估卡
                        </span>
                      )}
                      {isSteer && !isScorecard && (
                        <span
                          className="px-1.5 py-0.2 rounded text-[10px] font-medium shrink-0"
                          style={{ background: 'var(--bg-surface)', color: 'var(--violet)' }}
                        >
                          调度
                        </span>
                      )}
                    </div>
                    <div
                      className="flex items-center gap-1.5 shrink-0 font-mono text-[10.5px]"
                      style={{ color: 'var(--text-muted)' }}
                    >
                      {msg.seq > 0 && <span>#{msg.seq}</span>}
                      {timeText && <span>{timeText}</span>}
                    </div>
                  </div>

                  {isScorecard && msg.scorecard && renderScorecardMeta(msg.scorecard)}

                  <div className="text-[12.5px]">
                    <Markdown content={msg.text} />
                  </div>
                </div>
              )
            })}

            {activeDirectorTurns.map((turn, idx) => {
              const member = detail.members.find((m) => m.id === turn.member_id)
              const label = member?.name || '主管'
              return (
                <div
                  key={turn.turn_id || `${turn.member_id}-${idx}`}
                  className="rounded-xl border px-3 py-2 space-y-1.5"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                  }}
                >
                  <div className="flex items-center gap-1.5 text-[11px]">
                    <span
                      className="w-1.5 h-1.5 rounded-full dot-live shrink-0"
                      style={{ background: 'var(--violet)' }}
                    />
                    <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>
                      {label}
                    </span>
                    <span style={{ color: 'var(--text-muted)' }}>思考 / 输出中...</span>
                  </div>
                  {turn.text ? (
                    <div className="text-[12.5px]">
                      <Markdown content={turn.text} />
                      <span className="stream-caret" />
                    </div>
                  ) : (
                    <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                      正在分析最新进展...
                      <span className="stream-caret" />
                    </div>
                  )}
                </div>
              )
            })}
          </>
        )}
      </div>

      {/* Footer input */}
      <div
        className="shrink-0 border-t p-2.5 space-y-1.5"
        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
      >
        {errorText && (
          <div className="text-[11px] px-1" style={{ color: 'var(--red)' }}>
            {errorText}
          </div>
        )}
        <div
          className="flex items-end gap-1.5 rounded-xl border p-1.5"
          style={{
            background: 'var(--bg-input)',
            borderColor: 'var(--border-subtle)',
          }}
        >
          <textarea
            rows={2}
            value={draft}
            disabled={sending}
            onChange={(e) => {
              setDraft(e.target.value)
              if (errorText) setErrorText(null)
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                void handleSend()
              }
            }}
            placeholder="给主管发指示..."
            aria-label="给主管发指示"
            className="flex-1 min-w-0 bg-transparent text-[12.5px] leading-snug resize-none px-1.5 py-0.5 focus:outline-none"
            style={{ color: 'var(--text-primary)' }}
          />
          <button
            type="button"
            disabled={!draft.trim() || sending}
            onClick={() => void handleSend()}
            aria-label="发送给主管"
            title="发送（Enter）"
            className="council-btn-primary shrink-0 p-2 rounded-lg cursor-pointer"
          >
            <Send size={13} />
          </button>
        </div>
      </div>

      {/* Right-edge resize handle */}
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="调整主管控制台宽度"
        data-dragging={dragging}
        onPointerDown={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        className="resize-handle absolute top-0 right-[-2px] h-full z-10"
      />
    </aside>
  )
}
