import { useMemo, useState } from 'react'
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  Compass,
  HelpCircle,
  Send,
  Users,
} from 'lucide-react'
import type { BoardQuestion, RoomMember } from '../../types'

export interface QuestionDockProps {
  questions: BoardQuestion[]
  members: RoomMember[]
  paused?: boolean
  onAnswer: (
    qid: string,
    payload: { answer_options?: string[]; answer_text?: string },
  ) => Promise<void>
  onDismiss: (qid: string) => Promise<void>
  onInspectMember?: (member: RoomMember) => void
}

function formatQuestionBadge(id: string, fallbackIndex: number): string {
  const trimmed = (id || '').trim()
  if (/^q\d+$/i.test(trimmed)) return trimmed.toLowerCase()
  if (trimmed.length > 0 && trimmed.length <= 8) return trimmed
  return `q${fallbackIndex + 1}`
}

export function QuestionDock({
  questions,
  members,
  paused = false,
  onAnswer,
  onDismiss,
  onInspectMember,
}: QuestionDockProps) {
  const openQuestions = useMemo(
    () => questions.filter((q) => q.status === 'open' && q.audience === 'operator'),
    [questions],
  )

  const memberById = useMemo(() => {
    const map = new Map<string, RoomMember>()
    for (const m of members) {
      map.set(m.id, m)
    }
    return map
  }, [members])

  const [cursor, setCursor] = useState(0)
  const [selectedById, setSelectedById] = useState<Record<string, string[]>>({})
  const [textById, setTextById] = useState<Record<string, string>>({})
  const [busyAction, setBusyAction] = useState<'answer' | 'dismiss' | null>(null)
  const [errorText, setErrorText] = useState<string | null>(null)

  if (openQuestions.length === 0) return null

  const activeIdx = Math.min(Math.max(cursor, 0), openQuestions.length - 1)
  const current = openQuestions[activeIdx]
  const selected = selectedById[current.id] ?? []
  const answerText = textById[current.id] ?? ''
  const askerMember = current.asker_member_id ? memberById.get(current.asker_member_id) : undefined
  const askerLabel = askerMember
    ? (askerMember.handle || askerMember.name).replace(/^@/, '')
    : current.asker_kind === 'director'
      ? '主管'
      : '成员'
  const subscriberNames = (current.subscriber_member_ids || [])
    .map((id) => memberById.get(id)?.name || id)
    .join('、')

  const toggleOption = (label: string) => {
    setErrorText(null)
    setSelectedById((prev) => {
      const existing = prev[current.id] ?? []
      if (!current.multi_select) {
        const next = existing.length === 1 && existing[0] === label ? [] : [label]
        return { ...prev, [current.id]: next }
      }
      const next = existing.includes(label)
        ? existing.filter((item) => item !== label)
        : [...existing, label]
      return { ...prev, [current.id]: next }
    })
  }

  const updateText = (val: string) => {
    setErrorText(null)
    setTextById((prev) => ({ ...prev, [current.id]: val }))
  }

  const stepCursor = (delta: -1 | 1) => {
    setErrorText(null)
    const len = openQuestions.length
    setCursor((activeIdx + delta + len) % len)
  }

  const canSubmit = selected.length > 0 || answerText.trim().length > 0

  const handleSubmit = async () => {
    if (!canSubmit || busyAction) return
    setBusyAction('answer')
    setErrorText(null)
    try {
      const trimmed = answerText.trim()
      await onAnswer(current.id, {
        answer_options: selected.length > 0 ? selected : undefined,
        answer_text: trimmed || undefined,
      })
      setSelectedById((prev) => {
        const next = { ...prev }
        delete next[current.id]
        return next
      })
      setTextById((prev) => {
        const next = { ...prev }
        delete next[current.id]
        return next
      })
      setCursor((prev) => Math.max(0, Math.min(prev, openQuestions.length - 2)))
    } catch (err) {
      setErrorText(err instanceof Error ? err.message : '提交失败，请重试')
    } finally {
      setBusyAction(null)
    }
  }

  const handleDismiss = async () => {
    if (busyAction) return
    setBusyAction('dismiss')
    setErrorText(null)
    try {
      await onDismiss(current.id)
      setCursor((prev) => Math.max(0, Math.min(prev, openQuestions.length - 2)))
    } catch (err) {
      setErrorText(err instanceof Error ? err.message : '操作失败，请重试')
    } finally {
      setBusyAction(null)
    }
  }

  return (
    <div className="shrink-0 px-4 pt-2" style={{ background: 'var(--bg-surface)' }}>
      <div
        className="max-w-[920px] mx-auto rounded-xl border p-3 space-y-2.5"
        style={{
          background: 'var(--bg-elevated)',
          borderColor: 'var(--border-strong)',
          boxShadow: 'var(--shadow-sm)',
        }}
        role="region"
        aria-label="待回答问题"
      >
        {/* Header row */}
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            <HelpCircle size={13} style={{ color: 'var(--amber)' }} className="shrink-0" />
            <span
              className="font-mono text-[11px] font-semibold px-1.5 py-0.5 rounded"
              style={{ background: 'var(--amber-soft)', color: 'var(--amber)' }}
            >
              {formatQuestionBadge(current.id, activeIdx)}
            </span>

            {askerMember && onInspectMember ? (
              <button
                type="button"
                onClick={() => onInspectMember(askerMember)}
                className="text-[12px] font-medium px-1.5 py-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{ color: 'var(--blue)' }}
                title={`查看 ${askerMember.name}`}
              >
                @{askerLabel}
              </button>
            ) : (
              <span
                className="text-[12px] font-medium px-1"
                style={{ color: 'var(--text-secondary)' }}
              >
                @{askerLabel}
              </span>
            )}

            {current.subscriber_member_ids?.length > 0 && (
              <span
                className="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded-full"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                title={subscriberNames ? `订阅成员：${subscriberNames}` : undefined}
              >
                <Users size={10} />
                <span>+{current.subscriber_member_ids.length} 订阅</span>
              </span>
            )}

            {paused && (
              <span
                className="text-[10.5px] px-1.5 py-0.5 rounded-full"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-muted)' }}
              >
                无人值守已暂停
              </span>
            )}
          </div>

          {openQuestions.length > 1 && (
            <div
              className="inline-flex items-center gap-0.5 rounded-lg border px-1 py-0.5 shrink-0"
              style={{
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-subtle)',
              }}
            >
              <button
                type="button"
                onClick={() => stepCursor(-1)}
                aria-label="上一个问题"
                className="p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{ color: 'var(--text-secondary)' }}
              >
                <ChevronLeft size={13} />
              </button>
              <span
                className="font-mono text-[11px] px-1.5"
                style={{ color: 'var(--text-secondary)' }}
              >
                {activeIdx + 1} / {openQuestions.length}
              </span>
              <button
                type="button"
                onClick={() => stepCursor(1)}
                aria-label="下一个问题"
                className="p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{ color: 'var(--text-secondary)' }}
              >
                <ChevronRight size={13} />
              </button>
            </div>
          )}
        </div>

        {/* Title & body */}
        <div className="space-y-1">
          <div
            className="text-[13.5px] font-semibold leading-snug"
            style={{ color: 'var(--text-primary)' }}
          >
            {current.title}
          </div>
          {current.body && (
            <div
              className="text-[12.5px] leading-relaxed whitespace-pre-wrap"
              style={{ color: 'var(--text-secondary)' }}
            >
              {current.body}
            </div>
          )}
        </div>

        {/* Director note callout */}
        {current.director_note && (
          <div
            className="flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-[12px]"
            style={{
              background: 'var(--violet-soft)',
              borderColor: 'var(--border-strong)',
              color: 'var(--text-primary)',
            }}
          >
            <Compass size={13} className="shrink-0 mt-0.5" style={{ color: 'var(--violet)' }} />
            <div className="min-w-0">
              <span className="font-semibold mr-1" style={{ color: 'var(--violet)' }}>
                主管备注：
              </span>
              <span className="whitespace-pre-wrap">{current.director_note}</span>
            </div>
          </div>
        )}

        {/* Options */}
        {current.options && current.options.length > 0 && (
          <div
            className="grid gap-1.5"
            role={current.multi_select ? 'group' : 'radiogroup'}
            aria-label={current.multi_select ? '可多选答案' : '单选答案'}
          >
            {current.options.map((opt) => {
              const checked = selected.includes(opt.label)
              return (
                <button
                  key={opt.label}
                  type="button"
                  role={current.multi_select ? 'checkbox' : 'radio'}
                  aria-checked={checked}
                  disabled={busyAction !== null}
                  onClick={() => toggleOption(opt.label)}
                  className="w-full flex items-start gap-2 px-2.5 py-2 rounded-lg border text-left cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-60 transition-colors"
                  style={{
                    background: checked ? 'var(--bg-elevated)' : 'var(--bg-surface)',
                    borderColor: checked ? 'var(--ink)' : 'var(--border-subtle)',
                  }}
                >
                  <span
                    className={`mt-0.5 shrink-0 w-4 h-4 flex items-center justify-center border ${
                      current.multi_select ? 'rounded-[4px]' : 'rounded-full'
                    }`}
                    style={{
                      borderColor: checked ? 'var(--ink)' : 'var(--border-strong)',
                      background: checked && current.multi_select ? 'var(--ink)' : 'transparent',
                    }}
                  >
                    {checked &&
                      (current.multi_select ? (
                        <Check size={11} style={{ color: 'var(--ink-contrast)' }} strokeWidth={2.75} />
                      ) : (
                        <span
                          className="w-2 h-2 rounded-full"
                          style={{ background: 'var(--ink)' }}
                        />
                      ))}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span
                      className="block text-[12.5px] font-medium"
                      style={{ color: 'var(--text-primary)' }}
                    >
                      {opt.label}
                    </span>
                    {opt.description && (
                      <span
                        className="block text-[11.5px] mt-0.5"
                        style={{ color: 'var(--text-muted)' }}
                      >
                        {opt.description}
                      </span>
                    )}
                  </span>
                </button>
              )
            })}
          </div>
        )}

        {/* Custom answer input */}
        <textarea
          rows={1}
          value={answerText}
          disabled={busyAction !== null}
          onChange={(e) => updateText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
              e.preventDefault()
              void handleSubmit()
            }
          }}
          placeholder="补充说明或输入自定义回答...（Ctrl+Enter 提交）"
          aria-label="自定义回答"
          className="w-full rounded-lg border px-2.5 py-1.5 text-[12.5px] resize-none leading-relaxed"
          style={{
            background: 'var(--bg-input)',
            borderColor: 'var(--border-subtle)',
            color: 'var(--text-primary)',
          }}
        />

        {errorText && (
          <div className="text-[11.5px]" style={{ color: 'var(--red)' }}>
            {errorText}
          </div>
        )}

        {/* Footer row */}
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="min-w-0 flex-1">
            {current.fallback_action && (
              <div
                className="inline-flex items-center gap-1 text-[11px] truncate max-w-full"
                style={{ color: 'var(--text-muted)' }}
                title={`等待期间：${current.fallback_action}`}
              >
                <Clock size={11} className="shrink-0" />
                <span className="truncate">等待期间：{current.fallback_action}</span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => void handleDismiss()}
              className="council-btn-surface px-2.5 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
            >
              {busyAction === 'dismiss' ? '处理中...' : '忽略'}
            </button>
            <button
              type="button"
              disabled={!canSubmit || busyAction !== null}
              onClick={() => void handleSubmit()}
              className="council-btn-primary inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-[12px] font-semibold cursor-pointer"
            >
              <Send size={11} />
              <span>{busyAction === 'answer' ? '提交中...' : '提交回答'}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
