import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
} from 'react'
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  BookmarkPlus,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Columns3,
  Compass,
  Copy,
  FileCode2,
  FileDiff,
  Flag,
  GitFork,
  GitMerge,
  Globe,
  HelpCircle,
  List,
  Loader2,
  MessageSquareQuote,
  Paperclip,
  Pencil,
  RefreshCw,
  Reply,
  RotateCcw,
  Scale,
  Search,
  Square,
  Terminal,
  Trophy,
  X,
} from 'lucide-react'
import { buildAttachmentUrl, getAuth } from '../api'
import {
  normalizeRoutingMode,
  type ActiveTurn,
  type AttachmentChip,
  type BoardQuestion,
  type ChatMessage,
  type HandoffStep,
  type MessageSignal,
  type RoomDetail,
  type RoomMember,
  type TurnStep,
  type UiPreferences,
} from '../types'
import { AgentAvatar } from './ui/Avatar'
import { Markdown } from './ui/Markdown'
import { ContextRing } from './ui/ContextRing'
import { Modal } from './ui/Modal'
import { ApprovalGateCard } from './cards/ApprovalGateCard'
import { WorktreeCard } from './cards/WorktreeCard'
import { FixDispatchCard } from './cards/FixDispatchCard'
import { ChallengeCard } from './cards/ChallengeCard'
import { formatCost, formatDuration, formatShortTime, formatTokens } from '../utils'

type SignalFilter = 'all' | 'milestone' | 'blocker' | 'steer' | 'error' | 'challenge' | 'judge'
type CompareViewMode = 'columns' | 'list'

const SIGNAL_FILTER_OPTIONS: Array<{ id: SignalFilter; label: string }> = [
  { id: 'all', label: '全部' },
  { id: 'milestone', label: '里程碑' },
  { id: 'blocker', label: '阻塞' },
  { id: 'steer', label: '纠偏' },
  { id: 'error', label: '报错' },
  { id: 'challenge', label: '盲审' },
  { id: 'judge', label: '裁判' },
]

interface CssHighlightRegistryLike {
  set: (name: string, highlight: unknown) => void
  delete: (name: string) => void
}

interface HighlightConstructorLike {
  new (...ranges: AbstractRange[]): { priority?: number }
}

function getCssHighlightApi(): {
  highlights: CssHighlightRegistryLike
  HighlightCtor: HighlightConstructorLike
} | null {
  if (typeof CSS === 'undefined' || typeof window === 'undefined') return null
  const cssAny = CSS as unknown as { highlights?: CssHighlightRegistryLike }
  const ctor = (window as unknown as { Highlight?: HighlightConstructorLike }).Highlight
  if (!cssAny.highlights || typeof ctor !== 'function') return null
  return { highlights: cssAny.highlights, HighlightCtor: ctor }
}

function resolveAttachmentImageUrl(
  roomId: string | undefined,
  att: AttachmentChip,
): string | null {
  if (att.kind !== 'image') return null
  if (att.url) {
    if (/^(https?:|data:|blob:)/i.test(att.url)) return att.url
    if (att.url.startsWith('/')) {
      const { apiBase } = getAuth()
      return `${apiBase}${att.url}`
    }
    return att.url
  }
  if (att.id && roomId) {
    return buildAttachmentUrl(roomId, att.id)
  }
  return null
}

function isChallengeMessage(msg: ChatMessage): boolean {
  return (
    msg.role === 'challenge' ||
    msg.type === 'challenge' ||
    msg.kind === 'challenge' ||
    Boolean(msg.challenge_meta)
  )
}

function isJudgeMessage(msg: ChatMessage): boolean {
  return msg.kind === 'judge' || msg.type === 'judge'
}

function isErrorMessage(msg: ChatMessage): boolean {
  return msg.status === 'error' || msg.status === 'failed' || Boolean(msg.error)
}

function matchesSignalFilter(msg: ChatMessage, filter: SignalFilter): boolean {
  if (filter === 'all') return true
  if (filter === 'milestone') return msg.signal === 'milestone'
  if (filter === 'blocker') return msg.signal === 'blocker'
  if (filter === 'steer') return msg.signal === 'steer'
  if (filter === 'error') return isErrorMessage(msg)
  if (filter === 'challenge') return isChallengeMessage(msg)
  if (filter === 'judge') return isJudgeMessage(msg)
  return true
}

function matchesMemberFilter(msg: ChatMessage, memberFilter: string): boolean {
  if (memberFilter === 'all') return true
  if (memberFilter === 'user') return msg.role === 'user' || msg.role === 'human'
  return msg.member_id === memberFilter
}

interface MessageTimelineProps {
  detail: RoomDetail
  activeChannel: string
  onChallengeMessage: (msg: ChatMessage) => void
  onStopMember: (memberId: string) => void
  onApprove: (payload: {
    action: 'approve' | 'revise' | 'edit_handoffs'
    handoffs: HandoffStep[]
    plan_content: string
    message: string
    parallel_worktrees: boolean
  }) => Promise<void>
  onResolveWorktree: (
    stepIndex: number,
    strategy: 'ours' | 'theirs' | 'abort' | 'continue_manual',
  ) => Promise<void>
  onDispatchFix: (payload: { handoffs: HandoffStep[]; message?: string }) => Promise<void>
  onContinueDiscussion: (rounds?: number) => Promise<void>
  onReplyMessage?: (msg: ChatMessage) => void
  onInspectMember?: (member: RoomMember) => void
  onMarkRead?: (seq: number) => void
  onOpenQuestions?: () => void
  onOpenChatMenu?: (
    pos: { x: number; y: number },
    ctx?: { message?: ChatMessage; selectedText?: string },
  ) => void
  jumpTarget?: { seq: number; nonce: number } | null
  uiPrefs?: UiPreferences
  searchOpen?: boolean
  onCloseSearch?: () => void
  onRetryMessage?: (msg: ChatMessage) => Promise<void> | void
  onEditResendMessage?: (msg: ChatMessage, newText: string) => Promise<void> | void
  onForkFromMessage?: (msg: ChatMessage) => Promise<void> | void
  onJudgeRound?: (promptSeq?: number | null) => void
  onSaveJudgeToMemory?: (text: string) => Promise<void> | void
  onMergeMember?: (memberId: string) => Promise<void>
  onOpenMemberDiff?: (memberId: string) => void
  onFollowUpMember?: (member: RoomMember, replyToMsg?: ChatMessage) => void
}

function getMessageAuthor(msg: ChatMessage, memberMap: Map<string, RoomMember>): string {
  if (msg.role === 'user' || msg.role === 'human') return '你'
  const member = msg.member_id ? memberMap.get(msg.member_id) : undefined
  return msg.member_name || msg.author_name || member?.name || msg.member_id || '系统'
}

function summarizeSnippet(text: string, maxLen = 58): string {
  const clean = (text || '').replace(/\s+/g, ' ').trim()
  if (!clean) return '（无文本）'
  return clean.length > maxLen ? `${clean.slice(0, maxLen)}…` : clean
}

function getSignalStyle(signal?: MessageSignal | null) {
  if (signal === 'milestone') {
    return {
      label: '里程碑',
      icon: Flag,
      borderLeft: '3px solid var(--accent)',
      bg: 'var(--bg-surface)',
      borderColor: 'var(--border-subtle)',
      badgeBg: 'var(--accent-soft)',
      badgeColor: 'var(--accent)',
    }
  }
  if (signal === 'blocker') {
    return {
      label: '阻塞求助',
      icon: AlertTriangle,
      borderLeft: '3px solid var(--red)',
      bg: 'var(--bg-surface)',
      borderColor: 'var(--border-subtle)',
      badgeBg: 'var(--red-soft)',
      badgeColor: 'var(--red)',
    }
  }
  if (signal === 'steer') {
    return {
      label: '主管纠偏',
      icon: Compass,
      borderLeft: '3px solid light-dark(#0d9488, #2dd4bf)',
      bg: 'light-dark(rgba(13, 148, 136, 0.06), rgba(45, 212, 191, 0.08))',
      borderColor: 'light-dark(rgba(13, 148, 136, 0.35), rgba(45, 212, 191, 0.35))',
      badgeBg: 'light-dark(rgba(13, 148, 136, 0.14), rgba(45, 212, 191, 0.18))',
      badgeColor: 'light-dark(#0f766e, #5eead4)',
    }
  }
  return null
}

function QuoteChip({
  targetSeq,
  author,
  text,
  alignRight,
  onJump,
}: {
  targetSeq: number
  author: string
  text: string
  alignRight?: boolean
  onJump: (seq: number) => void
}) {
  return (
    <button
      type="button"
      data-search-ignore="true"
      onClick={() => onJump(targetSeq)}
      className={`mb-1 inline-flex items-center gap-1.5 max-w-full px-2 py-0.5 rounded-lg border text-[11px] cursor-pointer hover:bg-[var(--bg-hover)] transition-colors ${alignRight ? 'self-end' : ''}`}
      style={{
        background: 'var(--bg-elevated)',
        borderColor: 'var(--border-subtle)',
        color: 'var(--text-secondary)',
      }}
      title={`跳转到 #${targetSeq}`}
    >
      <Reply size={10.5} className="shrink-0 opacity-75" />
      <span className="font-medium shrink-0" style={{ color: 'var(--text-primary)' }}>
        @{author}：
      </span>
      <span className="truncate max-w-[340px]">{summarizeSnippet(text)}</span>
    </button>
  )
}

function StepIcon({ kind }: { kind?: string }) {
  if (kind === 'thinking') return <Brain size={12} style={{ color: 'var(--violet)' }} />
  if (kind === 'write') return <FileCode2 size={12} style={{ color: 'var(--amber)' }} />
  if (kind === 'cmd') return <Terminal size={12} style={{ color: 'var(--blue)' }} />
  if (kind === 'web') return <Globe size={12} style={{ color: 'var(--accent)' }} />
  return <FileCode2 size={12} style={{ color: 'var(--text-secondary)' }} />
}

function ToolAccordion({
  thinking,
  steps,
  streaming,
  defaultExpanded = false,
}: {
  thinking?: string
  steps?: TurnStep[]
  streaming?: boolean
  defaultExpanded?: boolean
}) {
  const stepList = useMemo(() => {
    const raw = steps || []
    const out: TurnStep[] = []
    const indexById = new Map<string, number>()
    for (const st of raw) {
      const hasId = st.id !== undefined && st.id !== null && String(st.id) !== ''
      if (hasId) {
        const key = String(st.id)
        const existingIdx = indexById.get(key)
        if (existingIdx !== undefined) {
          const prev = out[existingIdx]
          const merged: TurnStep = { ...prev, ...st }
          if (!merged.text && prev.text) merged.text = prev.text
          if (!merged.detail && prev.detail) merged.detail = prev.detail
          if (!merged.command && prev.command) merged.command = prev.command
          out[existingIdx] = merged
          continue
        }
        indexById.set(key, out.length)
      }
      out.push(st)
    }
    return out
  }, [steps])
  const hasContent = Boolean(thinking?.trim()) || stepList.length > 0
  const [open, setOpen] = useState(Boolean(streaming || defaultExpanded))

  useEffect(() => {
    if (streaming) setOpen(true)
  }, [streaming])

  useEffect(() => {
    setOpen(Boolean(defaultExpanded || streaming))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [defaultExpanded])

  if (!hasContent) return null

  const resolveStepStatus = (st: TurnStep) => {
    const rawStatus =
      st.status ??
      (st.state === 'run' ? 'running' : st.state === 'no' ? 'error' : 'done')
    return !streaming && rawStatus === 'running' ? 'done' : rawStatus
  }

  const runningCount = stepList.filter((s) => resolveStepStatus(s) === 'running').length
  const summaryParts: string[] = []
  if (thinking?.trim()) summaryParts.push('思考过程')
  if (stepList.length > 0) summaryParts.push(`${stepList.length} 个工具步骤`)

  return (
    <div
      data-search-ignore="true"
      className="mb-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] overflow-hidden transition-colors"
    >
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full px-2.5 py-1 flex items-center gap-2 text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)] text-left transition-colors"
        style={{ color: 'var(--text-secondary)' }}
        aria-expanded={open}
      >
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        {runningCount > 0 ? (
          <Loader2 size={12} className="animate-spin" style={{ color: 'var(--accent)' }} />
        ) : (
          <Brain size={12} style={{ color: 'var(--text-muted)' }} />
        )}
        <span className="font-medium tabular-nums">{summaryParts.join(' · ')}</span>
        {runningCount > 0 && (
          <span className="ml-auto text-[11px] font-medium" style={{ color: 'var(--accent)' }}>
            执行中...
          </span>
        )}
      </button>

      {open && (
        <div
          className="px-3 py-2 border-t space-y-1.5 text-[11.5px]"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          {thinking?.trim() && (
            <div
              className="whitespace-pre-wrap leading-relaxed max-h-[180px] overflow-y-auto scroller font-mono text-[11px] p-2.5 rounded-lg border"
              style={{
                background: 'var(--bg-code)',
                borderColor: 'var(--border-subtle)',
                color: 'var(--text-secondary)',
              }}
            >
              {thinking}
            </div>
          )}

          {stepList.map((st, idx) => {
            const stepStatus = resolveStepStatus(st)
            const stepDetail = st.command || st.detail || st.text
            return (
              <div key={st.id || idx} className="flex items-start gap-2">
                <div className="mt-0.5 shrink-0">
                  {stepStatus === 'running' ? (
                    <Loader2 size={12} className="animate-spin" style={{ color: 'var(--accent)' }} />
                  ) : stepStatus === 'error' ? (
                    <AlertCircle size={12} style={{ color: 'var(--red)' }} />
                  ) : (
                    <StepIcon kind={st.kind} />
                  )}
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
                      {st.label || st.tool || st.kind || '步骤'}
                    </span>
                    {st.path && (
                      <code
                        className="text-[10.5px] px-1.5 py-[1px] rounded truncate max-w-[320px]"
                        style={{ background: 'var(--bg-code)', color: 'var(--text-secondary)' }}
                      >
                        {st.path}
                      </code>
                    )}
                    {typeof st.exit_code === 'number' && (
                      <span
                        className="text-[10.5px] px-1.5 py-[1px] rounded font-mono tabular-nums"
                        style={{
                          background: st.exit_code === 0 ? 'var(--accent-soft)' : 'var(--red-soft)',
                          color: st.exit_code === 0 ? 'var(--accent)' : 'var(--red)',
                        }}
                      >
                        exit {st.exit_code}
                      </span>
                    )}
                  </div>
                  {stepDetail && (
                    <div
                      className="font-mono text-[10.5px] truncate mt-0.5"
                      style={{ color: 'var(--text-muted)' }}
                    >
                      {stepDetail}
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

function JudgeVerdictCard({
  message,
  highlighted,
  saved,
  onSaveToMemory,
  onCopy,
  onContextMenu,
}: {
  message: ChatMessage
  highlighted?: boolean
  saved?: boolean
  onSaveToMemory?: (text: string) => Promise<void> | void
  onCopy: (text: string) => void
  onContextMenu?: (e: MouseEvent<HTMLElement>) => void
}) {
  const [saving, setSaving] = useState(false)
  const [copied, setCopied] = useState(false)
  const alreadySaved = Boolean(saved || message.judge_meta?.save_to_memory)

  const handleSave = async () => {
    if (!onSaveToMemory || saving || alreadySaved) return
    setSaving(true)
    try {
      await onSaveToMemory(message.text || '')
    } finally {
      setSaving(false)
    }
  }

  const handleCopy = () => {
    onCopy(message.text || '')
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1400)
  }

  return (
    <div
      data-msg-seq={message.seq > 0 ? message.seq : undefined}
      onContextMenu={onContextMenu}
      style={{ marginBlock: 'var(--msg-gap)' }}
    >
      <article
        className="w-full rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] overflow-hidden transition-shadow duration-300"
        style={
          highlighted
            ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
            : { boxShadow: 'var(--shadow-xs)' }
        }
      >
        <div
          data-search-ignore="true"
          className="flex items-center flex-wrap gap-2 px-4 py-2.5 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[12.5px]"
        >
          <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
            <Scale size={14} className="text-[var(--text-secondary)]" />
            <span>AI 裁判 · 共识总结</span>
          </span>
          {alreadySaved && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-secondary)]">
              <Check size={10.5} />
              <span>已写入记忆</span>
            </span>
          )}
          {(message.ts ?? message.at) && (
            <span className="ml-auto text-[11px] tabular-nums text-[var(--text-muted)]">
              {formatShortTime(message.ts ?? message.at)}
            </span>
          )}
        </div>

        <div className="px-4 py-3.5">
          <Markdown content={message.text || ''} />
        </div>

        <div
          data-search-ignore="true"
          className="flex items-center justify-between gap-2 px-4 py-2.5 border-t border-[var(--border-subtle)]"
        >
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11.5px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            {copied ? <Check size={12} /> : <Copy size={12} />}
            <span>{copied ? '已复制' : '复制总结'}</span>
          </button>

          {onSaveToMemory && (
            <button
              type="button"
              disabled={saving || alreadySaved || !message.text?.trim()}
              onClick={() => void handleSave()}
              className="council-btn-surface inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
            >
              {saving ? (
                <Loader2 size={12} className="animate-spin" />
              ) : alreadySaved ? (
                <Check size={12} />
              ) : (
                <BookmarkPlus size={12} />
              )}
              <span>{alreadySaved ? '已写入记忆' : saving ? '写入中...' : '写入项目记忆'}</span>
            </button>
          )}
        </div>
      </article>
    </div>
  )
}

function AgentBubble({
  message,
  member,
  streaming,
  highlighted,
  defaultExpanded,
  showTelemetry = true,
  replyTarget,
  replyAuthor,
  onJumpToSeq,
  onCopy,
  onReply,
  onRetry,
  onFork,
  onChallenge,
  onStop,
  onInspectMember,
  onContextMenu,
}: {
  message: ChatMessage
  member?: RoomMember
  streaming?: boolean
  highlighted?: boolean
  defaultExpanded?: boolean
  showTelemetry?: boolean
  replyTarget?: ChatMessage
  replyAuthor?: string
  onJumpToSeq?: (seq: number) => void
  onCopy: (text: string) => void
  onReply?: () => void
  onRetry?: () => void
  onFork?: () => void
  onChallenge?: () => void
  onStop?: () => void
  onInspectMember?: (member: RoomMember) => void
  onContextMenu?: (e: MouseEvent<HTMLElement>) => void
}) {
  const [copied, setCopied] = useState(false)
  const name = message.member_name || message.author_name || member?.name || message.member_id || 'Agent'
  const color = message.avatar_color || member?.avatar_color
  const driverId = message.driver_id || member?.driver_id
  const model = message.model || member?.model
  const roleLabel =
    message.author_role ||
    (member?.is_lead ? '群主' : member?.read_only ? '只读顾问' : undefined)

  const durationMs =
    message.usage?.duration_ms ??
    (typeof message.seconds === 'number' ? message.seconds * 1000 : undefined)
  const duration = formatDuration(durationMs)
  const totalTokens =
    message.usage?.total_tokens ||
    (message.usage?.input_tokens || 0) + (message.usage?.output_tokens || 0)
  const tokenText = formatTokens(totalTokens)
  const costText = formatCost(message.usage?.credits, message.usage?.cost_usd)

  const signalStyle = getSignalStyle(message.signal)
  const SignalIcon = signalStyle?.icon
  const isError = message.status === 'error' || message.status === 'failed'
  const isCallout = Boolean(signalStyle || isError)
  const canInspect = Boolean(member && onInspectMember)

  const handleCopy = () => {
    onCopy(message.text || '')
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1400)
  }

  return (
    <article
      data-msg-seq={message.seq > 0 ? message.seq : undefined}
      onContextMenu={onContextMenu}
      className="group flex items-start gap-3 rounded-xl p-1 -m-1 transition-shadow duration-300"
      style={{
        marginBlock: 'var(--msg-gap)',
        ...(highlighted
          ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
          : undefined),
      }}
    >
      {canInspect && member ? (
        <button
          type="button"
          data-search-ignore="true"
          onClick={() => onInspectMember!(member)}
          title={`查看 ${name} 的私有工作日志`}
          className="rounded-full shrink-0 cursor-pointer mt-0.5 transition-opacity hover:opacity-85"
        >
          <AgentAvatar
            name={name}
            color={color}
            driverId={driverId}
            model={model}
            size={32}
            showBadge
            working={streaming}
            removed={member?.removed}
          />
        </button>
      ) : (
        <div className="shrink-0 mt-0.5" data-search-ignore="true">
          <AgentAvatar
            name={name}
            color={color}
            driverId={driverId}
            model={model}
            size={32}
            showBadge
            working={streaming}
            removed={member?.removed}
          />
        </div>
      )}

      <div className="min-w-0 flex-1">
        {/* Single crisp header line with inline right-aligned hover actions */}
        <div data-search-ignore="true" className="flex items-center gap-2 mb-0.5 min-w-0">
          <div className="flex items-center gap-1.5 min-w-0 flex-1 overflow-hidden">
            {canInspect && member ? (
              <button
                type="button"
                onClick={() => onInspectMember!(member)}
                title={`查看 ${name} 的私有工作日志`}
                className="text-[13.5px] font-semibold cursor-pointer hover:underline text-left shrink-0 text-[var(--text-primary)]"
              >
                {name}
              </button>
            ) : (
              <span className="text-[13.5px] font-semibold shrink-0 text-[var(--text-primary)]">
                {name}
              </span>
            )}
            {roleLabel && (
              <span className="text-[11px] text-[var(--text-muted)] shrink-0">
                {roleLabel}
              </span>
            )}
            {signalStyle && SignalIcon && (
              <span
                className="inline-flex items-center gap-1 px-1.5 py-[1px] rounded-full text-[10.5px] font-medium shrink-0"
                style={{ background: signalStyle.badgeBg, color: signalStyle.badgeColor }}
              >
                <SignalIcon size={10} />
                <span>{signalStyle.label}</span>
              </span>
            )}
            {model && (
              <span className="text-[11.5px] font-mono text-[var(--text-muted)] truncate min-w-0">
                {model}
              </span>
            )}
            {member?.removed && (
              <span className="text-[11px] text-[var(--text-muted)] shrink-0">
                已移出
              </span>
            )}
            {(message.ts ?? message.at) && (
              <span className="text-[11px] tabular-nums text-[var(--text-muted)] shrink-0">
                {formatShortTime(message.ts ?? message.at)}
              </span>
            )}
          </div>

          {!streaming && (
            <div className="council-hover-actions ml-auto flex items-center gap-0.5 shrink-0">
              <button
                type="button"
                onClick={handleCopy}
                title="复制内容"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
                style={{ color: copied ? 'var(--text-primary)' : 'var(--text-muted)' }}
              >
                {copied ? <Check size={11} /> : <Copy size={11} />}
                <span>{copied ? '已复制' : '复制'}</span>
              </button>
              {onReply && message.seq > 0 && (
                <button
                  type="button"
                  onClick={onReply}
                  title="引用回复此条"
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <Reply size={11} />
                  <span>回复</span>
                </button>
              )}
              {onRetry && message.seq > 0 && (
                <button
                  type="button"
                  onClick={onRetry}
                  title="重新生成此条回复"
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <RotateCcw size={11} />
                  <span>重试</span>
                </button>
              )}
              {onChallenge && message.seq > 0 && (
                <button
                  type="button"
                  onClick={onChallenge}
                  title="质疑此条 (独立盲审检查)"
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--violet)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <Scale size={11} />
                  <span>质疑</span>
                </button>
              )}
              {onFork && message.seq > 0 && (
                <button
                  type="button"
                  onClick={onFork}
                  title="从此条分叉新群聊"
                  aria-label="从此条分叉新群聊"
                  className="inline-flex items-center p-1 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <GitFork size={11} />
                </button>
              )}
            </div>
          )}
        </div>

        {/* Reply quote header */}
        {replyTarget && onJumpToSeq && (
          <QuoteChip
            targetSeq={replyTarget.seq}
            author={replyAuthor || '成员'}
            text={replyTarget.text}
            onJump={onJumpToSeq}
          />
        )}

        {/* Body: open editorial canvas for normal replies; subtle callout for error/signal */}
        <div
          className={isCallout ? 'rounded-xl border px-3.5 py-2.5 mt-1' : 'pt-0.5'}
          style={
            isCallout
              ? {
                  background: signalStyle ? signalStyle.bg : 'var(--bg-surface)',
                  borderColor: isError ? 'var(--red)' : signalStyle?.borderColor,
                  borderLeft: isError ? undefined : signalStyle?.borderLeft,
                }
              : undefined
          }
        >
          {signalStyle && message.signal_summary && (
            <div
              className="mb-2 px-2.5 py-1 rounded-lg text-[11.5px] font-medium flex items-center gap-1.5"
              style={{ background: signalStyle.badgeBg, color: signalStyle.badgeColor }}
            >
              {SignalIcon && <SignalIcon size={12} className="shrink-0" />}
              <span className="break-words">{message.signal_summary}</span>
            </div>
          )}

          <ToolAccordion
            thinking={message.thinking}
            steps={message.steps}
            streaming={streaming}
            defaultExpanded={defaultExpanded}
          />

          {message.text ? (
            <div className="relative">
              <Markdown content={message.text} />
              {streaming && <span className="stream-caret" aria-hidden="true" />}
            </div>
          ) : streaming ? (
            <div
              data-search-ignore="true"
              className="flex items-center gap-2 text-[13px]"
              style={{ color: 'var(--text-secondary)' }}
            >
              <Loader2 size={14} className="animate-spin" style={{ color: 'var(--text-muted)' }} />
              <span>正在思考与生成...</span>
            </div>
          ) : message.error ? (
            <div className="space-y-2">
              <div className="text-[13px]" style={{ color: 'var(--red)' }}>
                {message.error}
              </div>
              {onRetry && message.seq > 0 && (
                <button
                  type="button"
                  data-search-ignore="true"
                  onClick={onRetry}
                  className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
                >
                  <RotateCcw size={12} />
                  <span>重试</span>
                </button>
              )}
            </div>
          ) : (
            <div
              data-search-ignore="true"
              className="text-[12.5px]"
              style={{ color: 'var(--text-muted)' }}
            >
              {message.status === 'cancelled' ? '（已停止生成）' : '（无文本输出）'}
            </div>
          )}

          {message.error && message.text && (
            <div
              className="mt-2 pt-2 border-t flex items-start justify-between gap-2 text-[12px]"
              style={{ borderColor: 'var(--border-subtle)', color: 'var(--red)' }}
            >
              <span className="min-w-0 break-words">错误：{message.error}</span>
              {onRetry && message.seq > 0 && (
                <button
                  type="button"
                  data-search-ignore="true"
                  onClick={onRetry}
                  className="council-btn-surface inline-flex items-center gap-1 px-2.5 py-0.5 rounded-lg text-[11.5px] font-medium cursor-pointer shrink-0 text-[var(--text-primary)]"
                >
                  <RotateCcw size={11.5} />
                  <span>重试</span>
                </button>
              )}
            </div>
          )}
        </div>

        {/* Footer telemetry */}
        {(streaming && onStop) || (showTelemetry && (duration || tokenText || costText || message.usage?.context_used)) ? (
          <div
            data-search-ignore="true"
            className="mt-1.5 flex items-center flex-wrap gap-2.5 text-[11px] tabular-nums text-[var(--text-muted)]"
          >
            {streaming && onStop ? (
              <button
                type="button"
                onClick={onStop}
                className="inline-flex items-center gap-1 font-medium cursor-pointer hover:underline"
                style={{ color: 'var(--red)' }}
              >
                <Square size={9} fill="currentColor" />
                停止此成员
              </button>
            ) : null}
            {showTelemetry && duration && <span>耗时 {duration}</span>}
            {showTelemetry && tokenText && <span>{tokenText} tokens</span>}
            {showTelemetry && costText && <span>{costText}</span>}
            {showTelemetry && (
              <ContextRing
                used={message.usage?.context_used}
                windowSize={message.usage?.context_window || member?.capabilities?.context_window}
              />
            )}
          </div>
        ) : null}
      </div>
    </article>
  )
}

function CompareModelCard({
  message,
  member,
  streaming,
  highlighted,
  hasWorkspace,
  defaultExpanded,
  showTelemetry = true,
  merging,
  onCopy,
  onStop,
  onOpenMemberDiff,
  onMergeMember,
  onFollowUp,
  onRetry,
  onInspectMember,
  onContextMenu,
}: {
  message: ChatMessage
  member?: RoomMember
  streaming?: boolean
  highlighted?: boolean
  hasWorkspace: boolean
  defaultExpanded?: boolean
  showTelemetry?: boolean
  merging?: boolean
  onCopy: (text: string) => void
  onStop?: () => void
  onOpenMemberDiff?: () => void
  onMergeMember?: () => void
  onFollowUp?: () => void
  onRetry?: () => void
  onInspectMember?: (member: RoomMember) => void
  onContextMenu?: (e: MouseEvent<HTMLElement>) => void
}) {
  const [copied, setCopied] = useState(false)
  const name = message.member_name || message.author_name || member?.name || message.member_id || 'Agent'
  const color = message.avatar_color || member?.avatar_color
  const driverId = message.driver_id || member?.driver_id
  const model = message.model || member?.model

  const durationMs =
    message.usage?.duration_ms ??
    (typeof message.seconds === 'number' ? message.seconds * 1000 : undefined)
  const duration = formatDuration(durationMs)
  const totalTokens =
    message.usage?.total_tokens ||
    (message.usage?.input_tokens || 0) + (message.usage?.output_tokens || 0)
  const tokenText = formatTokens(totalTokens)
  const isError = message.status === 'error' || message.status === 'failed'
  const canWorktreeActions = Boolean(
    !streaming && hasWorkspace && member && (member.worktree_branch || member.compare_dir),
  )

  const handleCopy = () => {
    onCopy(message.text || '')
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1400)
  }

  return (
    <article
      data-msg-seq={message.seq > 0 ? message.seq : undefined}
      onContextMenu={onContextMenu}
      className="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl flex flex-col min-w-0 overflow-hidden transition-shadow duration-300"
      style={{
        borderColor: isError ? 'var(--red)' : 'var(--border-subtle)',
        ...(highlighted
          ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
          : undefined),
      }}
    >
      {/* Compact Header */}
      <div
        data-search-ignore="true"
        className="flex items-center gap-2 px-3 py-2 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] min-w-0"
      >
        {member && onInspectMember ? (
          <button
            type="button"
            onClick={() => onInspectMember(member)}
            className="rounded-full shrink-0 cursor-pointer hover:opacity-85"
            title={`查看 ${name} 的私有工作日志`}
          >
            <AgentAvatar
              name={name}
              color={color}
              driverId={driverId}
              model={model}
              size={24}
              showBadge
              working={streaming}
              removed={member?.removed}
            />
          </button>
        ) : (
          <div className="shrink-0">
            <AgentAvatar
              name={name}
              color={color}
              driverId={driverId}
              model={model}
              size={24}
              showBadge
              working={streaming}
              removed={member?.removed}
            />
          </div>
        )}
        <div className="min-w-0 flex-1">
          <div className="text-[12.5px] font-semibold truncate text-[var(--text-primary)] leading-tight">
            {name}
          </div>
          {model && (
            <div className="text-[10.5px] font-mono truncate text-[var(--text-muted)] leading-tight">
              {model}
            </div>
          )}
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {showTelemetry && (duration || tokenText) && (
            <span className="text-[10.5px] tabular-nums text-[var(--text-muted)] whitespace-nowrap">
              {[duration, tokenText ? `${tokenText} tok` : ''].filter(Boolean).join(' · ')}
            </span>
          )}
          {streaming ? (
            <div className="flex items-center gap-1">
              <Loader2 size={12} className="animate-spin text-[var(--accent)]" />
              {onStop && (
                <button
                  type="button"
                  onClick={onStop}
                  title="停止此成员"
                  className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded text-[10.5px] font-medium cursor-pointer"
                  style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                >
                  <Square size={8.5} fill="currentColor" />
                  <span>停</span>
                </button>
              )}
            </div>
          ) : (
            <button
              type="button"
              onClick={handleCopy}
              title="复制内容"
              aria-label="复制内容"
              className="p-1 rounded-md cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
            >
              {copied ? <Check size={12} /> : <Copy size={12} />}
            </button>
          )}
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 p-3.5 min-w-0">
        <ToolAccordion
          thinking={message.thinking}
          steps={message.steps}
          streaming={streaming}
          defaultExpanded={defaultExpanded}
        />

        {message.text ? (
          <div className="relative">
            <Markdown content={message.text} />
            {streaming && <span className="stream-caret" aria-hidden="true" />}
          </div>
        ) : streaming ? (
          <div
            data-search-ignore="true"
            className="flex items-center gap-2 text-[12.5px] text-[var(--text-secondary)]"
          >
            <Loader2 size={13} className="animate-spin text-[var(--text-muted)]" />
            <span>正在生成对比方案...</span>
          </div>
        ) : message.error ? (
          <div className="space-y-2 rounded-lg border border-[var(--red)] bg-[var(--red-soft)] p-2.5">
            <div className="text-[12.5px] break-words" style={{ color: 'var(--red)' }}>
              {message.error}
            </div>
            {onRetry && message.seq > 0 && (
              <button
                type="button"
                data-search-ignore="true"
                onClick={onRetry}
                className="council-btn-surface inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer text-[var(--text-primary)]"
              >
                <RotateCcw size={11.5} />
                <span>重试</span>
              </button>
            )}
          </div>
        ) : (
          <div data-search-ignore="true" className="text-[12px] text-[var(--text-muted)]">
            {message.status === 'cancelled' ? '（已停止生成）' : '（无文本输出）'}
          </div>
        )}

        {message.error && message.text && (
          <div
            className="mt-2 pt-2 border-t flex items-start justify-between gap-2 text-[11.5px]"
            style={{ borderColor: 'var(--border-subtle)', color: 'var(--red)' }}
          >
            <span className="min-w-0 break-words">错误：{message.error}</span>
            {onRetry && message.seq > 0 && (
              <button
                type="button"
                data-search-ignore="true"
                onClick={onRetry}
                className="council-btn-surface inline-flex items-center gap-1 px-2 py-0.5 rounded-lg text-[11px] font-medium cursor-pointer shrink-0 text-[var(--text-primary)]"
              >
                <RotateCcw size={11} />
                <span>重试</span>
              </button>
            )}
          </div>
        )}
      </div>

      {/* Quiet bottom action bar */}
      <div
        data-search-ignore="true"
        className="border-t border-[var(--border-subtle)] px-3 py-2 flex items-center flex-wrap gap-1.5"
      >
        {canWorktreeActions && onOpenMemberDiff && (
          <button
            type="button"
            onClick={onOpenMemberDiff}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11.5px] font-medium cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            <FileDiff size={12} />
            <span>查看改动</span>
          </button>
        )}
        {canWorktreeActions && onMergeMember && (
          <button
            type="button"
            disabled={merging}
            onClick={onMergeMember}
            className="council-btn-surface inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11.5px] font-medium cursor-pointer"
          >
            {merging ? <Loader2 size={11.5} className="animate-spin" /> : <GitMerge size={12} />}
            <span>{merging ? '采纳中...' : '采纳方案'}</span>
          </button>
        )}
        <div className="ml-auto flex items-center gap-1">
          {onFollowUp && !streaming && (
            <button
              type="button"
              onClick={onFollowUp}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11.5px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
            >
              <Reply size={11.5} />
              <span>追问</span>
            </button>
          )}
          {onRetry && !streaming && message.seq > 0 && (
            <button
              type="button"
              onClick={onRetry}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11.5px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
            >
              <RotateCcw size={11.5} />
              <span>重试</span>
            </button>
          )}
        </div>
      </div>
    </article>
  )
}

function UserBubble({
  message,
  roomId,
  highlighted,
  replyTarget,
  replyAuthor,
  centered,
  onJumpToSeq,
  onReply,
  onRetry,
  onEditResend,
  onFork,
  onPreviewImage,
  onContextMenu,
}: {
  message: ChatMessage
  roomId: string
  highlighted?: boolean
  replyTarget?: ChatMessage
  replyAuthor?: string
  centered?: boolean
  onJumpToSeq?: (seq: number) => void
  onReply?: () => void
  onRetry?: () => void
  onEditResend?: (newText: string) => Promise<void> | void
  onFork?: () => void
  onPreviewImage?: (url: string, label: string) => void
  onContextMenu?: (e: MouseEvent<HTMLElement>) => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(message.text || '')
  const [saving, setSaving] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (!editing) {
      setDraft(message.text || '')
    }
  }, [message.text, editing])

  useEffect(() => {
    if (!editing) return
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 260)}px`
  }, [draft, editing])

  const startEdit = () => {
    setDraft(message.text || '')
    setEditing(true)
    requestAnimationFrame(() => {
      const el = textareaRef.current
      if (!el) return
      el.focus()
      el.setSelectionRange(el.value.length, el.value.length)
    })
  }

  const submitEdit = async () => {
    const trimmed = draft.trim()
    if (!trimmed || !onEditResend || saving) return
    setSaving(true)
    try {
      await onEditResend(trimmed)
      setEditing(false)
    } finally {
      setSaving(false)
    }
  }

  const imageAttachments = useMemo(() => {
    const list: Array<{ url: string; label: string; path: string }> = []
    for (const att of message.attachments || []) {
      const url = resolveAttachmentImageUrl(roomId, att)
      if (url) {
        list.push({ url, label: att.label || att.path || '图片附件', path: att.path })
      }
    }
    return list
  }, [message.attachments, roomId])

  const fileAttachments = useMemo(
    () => (message.attachments || []).filter((att) => !resolveAttachmentImageUrl(roomId, att)),
    [message.attachments, roomId],
  )

  return (
    <div
      data-msg-seq={message.seq > 0 ? message.seq : undefined}
      onContextMenu={onContextMenu}
      className={`group flex ${centered ? 'justify-center' : 'justify-end'}`}
      style={{ marginBlock: centered ? '0' : 'var(--msg-gap)' }}
    >
      <div
        className={`${editing ? 'w-full max-w-[680px]' : centered ? 'w-full' : 'max-w-[78%]'} flex flex-col ${centered ? 'items-start' : 'items-end'} rounded-2xl p-1 -m-1 transition-shadow duration-300`}
        style={
          highlighted
            ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
            : undefined
        }
      >
        {replyTarget && onJumpToSeq && (
          <QuoteChip
            targetSeq={replyTarget.seq}
            author={replyAuthor || '成员'}
            text={replyTarget.text}
            alignRight={!centered}
            onJump={onJumpToSeq}
          />
        )}

        {editing ? (
          <div
            data-search-ignore="true"
            className="w-full rounded-2xl border p-3 space-y-2.5"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--border-focus)',
              boxShadow: 'var(--shadow-sm)',
            }}
          >
            <textarea
              ref={textareaRef}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') {
                  e.preventDefault()
                  setEditing(false)
                }
                if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  void submitEdit()
                }
              }}
              rows={2}
              className="w-full bg-transparent border-0 outline-none resize-none scroller"
              style={{
                color: 'var(--text-primary)',
                fontSize: 'var(--msg-font-size)',
                lineHeight: 'var(--msg-line-height)',
              }}
            />
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={saving}
                onClick={() => setEditing(false)}
                className="council-btn-surface px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                disabled={saving || !draft.trim()}
                onClick={() => void submitEdit()}
                className="council-btn-primary inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
              >
                {saving && <Loader2 size={12} className="animate-spin" />}
                <span>保存并重发</span>
              </button>
            </div>
          </div>
        ) : (
          <div className={`flex items-center gap-1.5 ${centered ? 'w-full' : ''}`}>
            {!centered && message.seq > 0 && (
              <div
                data-search-ignore="true"
                className="council-hover-actions flex items-center gap-0.5 shrink-0"
              >
                {onReply && (
                  <button
                    type="button"
                    onClick={onReply}
                    title="引用回复此条"
                    aria-label="引用回复"
                    className="inline-flex items-center p-1 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <Reply size={12} />
                  </button>
                )}
                {onEditResend && (
                  <button
                    type="button"
                    onClick={startEdit}
                    title="编辑并重发"
                    aria-label="编辑并重发"
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <Pencil size={11} />
                    <span>编辑</span>
                  </button>
                )}
                {onRetry && (
                  <button
                    type="button"
                    onClick={onRetry}
                    title="重新发送此条消息"
                    aria-label="重试"
                    className="inline-flex items-center p-1 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <RotateCcw size={11.5} />
                  </button>
                )}
                {onFork && (
                  <button
                    type="button"
                    onClick={onFork}
                    title="从此条分叉新群聊"
                    aria-label="分叉新群聊"
                    className="inline-flex items-center p-1 rounded-md text-[11px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    <GitFork size={11.5} />
                  </button>
                )}
              </div>
            )}

            <div
              className={`rounded-2xl px-4 py-2.5 whitespace-pre-wrap break-words ${centered ? 'w-full' : ''}`}
              style={{
                background: 'var(--bg-user-bubble)',
                color: 'var(--text-user-bubble)',
                border: '1px solid var(--border-subtle)',
                fontSize: 'var(--msg-font-size)',
                lineHeight: 'var(--msg-line-height)',
              }}
            >
              {message.text}
            </div>
          </div>
        )}

        {/* Image attachment thumbnails */}
        {imageAttachments.length > 0 && (
          <div
            data-search-ignore="true"
            className={`mt-2 flex flex-wrap gap-2 ${centered ? 'justify-start' : 'justify-end'}`}
          >
            {imageAttachments.map((img, i) => (
              <button
                key={`img-${i}-${img.url}`}
                type="button"
                onClick={() => onPreviewImage?.(img.url, img.label)}
                title={`点击放大预览：${img.label}`}
                className="p-0 bg-transparent border-0 rounded-lg overflow-hidden cursor-zoom-in focus-visible:outline-2"
              >
                <img
                  src={img.url}
                  alt={img.label}
                  className="max-h-[220px] max-w-[320px] w-auto object-cover rounded-lg border hover:opacity-95 transition-opacity block"
                  style={{ borderColor: 'var(--border-subtle)' }}
                />
              </button>
            ))}
          </div>
        )}

        {(fileAttachments.length > 0 ||
          (message.line_comments && message.line_comments.length > 0)) && (
          <div
            data-search-ignore="true"
            className={`mt-1.5 flex flex-wrap gap-1.5 ${centered ? 'justify-start' : 'justify-end'}`}
          >
            {fileAttachments.map((a, i) => (
              <span
                key={`att-${i}`}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[11px] font-mono"
                style={{
                  background: 'var(--bg-surface)',
                  borderColor: 'var(--border-subtle)',
                  color: 'var(--text-secondary)',
                }}
                title={a.path}
              >
                <Paperclip size={11} />
                {a.label || a.path}
              </span>
            ))}
            {message.line_comments?.map((lc, i) => (
              <span
                key={`lc-${i}`}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[11px]"
                style={{
                  background: 'var(--blue-soft)',
                  borderColor: 'var(--blue)',
                  color: 'var(--text-primary)',
                }}
              >
                <MessageSquareQuote size={11} style={{ color: 'var(--blue)' }} />
                <code className="font-mono text-[10.5px]">
                  {lc.file}:{lc.start_line}
                  {lc.end_line !== lc.start_line ? `-${lc.end_line}` : ''}
                </code>
                <span className="max-w-[180px] truncate">{lc.comment}</span>
              </span>
            ))}
          </div>
        )}

        {!centered && (message.ts ?? message.at) && (
          <span
            data-search-ignore="true"
            className="text-[10.5px] mt-1 px-1 tabular-nums"
            style={{ color: 'var(--text-muted)' }}
          >
            {formatShortTime(message.ts ?? message.at)}
          </span>
        )}
      </div>
    </div>
  )
}

interface CompareRound {
  id: string
  user?: ChatMessage
  replies: ChatMessage[]
  liveTurns: ActiveTurn[]
  judges: ChatMessage[]
}

type CompareStreamItem =
  | { kind: 'round'; round: CompareRound }
  | { kind: 'standalone'; message: ChatMessage }

export function MessageTimeline({
  detail,
  activeChannel,
  onChallengeMessage,
  onStopMember,
  onApprove,
  onResolveWorktree,
  onDispatchFix,
  onContinueDiscussion,
  onReplyMessage,
  onInspectMember,
  onMarkRead,
  onOpenQuestions,
  onOpenChatMenu,
  jumpTarget,
  uiPrefs,
  searchOpen = false,
  onCloseSearch,
  onRetryMessage,
  onEditResendMessage,
  onForkFromMessage,
  onJudgeRound,
  onSaveJudgeToMemory,
  onMergeMember,
  onOpenMemberDiff,
  onFollowUpMember,
}: MessageTimelineProps) {
  const {
    room,
    members,
    messages,
    active_turns,
    handoffs,
    plan_content,
    workflow_state,
    worktree_conflicts,
    questions,
  } = detail

  const scrollerRef = useRef<HTMLDivElement>(null)
  const searchInputRef = useRef<HTMLInputElement>(null)
  const highlightTimerRef = useRef<number | null>(null)
  const matchRangesRef = useRef<Array<{ range?: Range; seq: number }>>([])

  const [atBottom, setAtBottom] = useState(true)
  const [continuing, setContinuing] = useState(false)
  const [highlightedSeq, setHighlightedSeq] = useState<number | null>(null)
  const [compareView, setCompareView] = useState<CompareViewMode>('columns')
  const [mergingMemberId, setMergingMemberId] = useState<string | null>(null)
  const [savedJudgeSeqs, setSavedJudgeSeqs] = useState<Record<number, boolean>>({})
  const [lightboxImage, setLightboxImage] = useState<{ url: string; label: string } | null>(null)

  // Search & Filter state
  const [searchQuery, setSearchQuery] = useState('')
  const [memberFilter, setMemberFilter] = useState('all')
  const [signalFilter, setSignalFilter] = useState<SignalFilter>('all')
  const [matchCount, setMatchCount] = useState(0)
  const [activeMatchIdx, setActiveMatchIdx] = useState(0)
  const [searchNavTick, setSearchNavTick] = useState(0)

  const defaultExpandThinking = Boolean(uiPrefs?.default_expand_thinking)
  const showTelemetry = uiPrefs?.show_telemetry ?? true
  const autoScrollEnabled = uiPrefs?.auto_scroll ?? true
  const normalizedMode = normalizeRoutingMode(room.routing_mode)

  const memberMap = useMemo(() => {
    const map = new Map<string, RoomMember>()
    for (const m of members) map.set(m.id, m)
    return map
  }, [members])

  const messageBySeq = useMemo(() => {
    const map = new Map<number, ChatMessage>()
    for (const m of messages) {
      if (m.seq > 0) map.set(m.seq, m)
    }
    return map
  }, [messages])

  const questionById = useMemo(() => {
    const map = new Map<string, BoardQuestion>()
    for (const q of questions || []) {
      map.set(q.id, q)
    }
    return map
  }, [questions])

  const filteredMessages = useMemo(() => {
    if (!activeChannel || activeChannel === 'all') {
      if (normalizedMode === 'board') {
        return messages.filter((m) => m.channel !== 'director')
      }
      return messages
    }
    return messages.filter((m) => (m.channel || 'group') === activeChannel || m.role === 'system')
  }, [messages, activeChannel, normalizedMode])

  const filteredTurns = useMemo(() => {
    const turns = active_turns || []
    if (!activeChannel || activeChannel === 'all') {
      if (normalizedMode === 'board') {
        return turns.filter((t) => t.channel !== 'director')
      }
      return turns
    }
    return turns.filter((t) => (t.channel || 'group') === activeChannel)
  }, [active_turns, activeChannel, normalizedMode])

  const hasFilterCriteria = memberFilter !== 'all' || signalFilter !== 'all'
  const showSearchBar = Boolean(searchOpen || searchQuery.trim() || hasFilterCriteria)

  const visibleMessages = useMemo(() => {
    if (!hasFilterCriteria) return filteredMessages
    return filteredMessages.filter(
      (msg) => matchesMemberFilter(msg, memberFilter) && matchesSignalFilter(msg, signalFilter),
    )
  }, [filteredMessages, hasFilterCriteria, memberFilter, signalFilter])

  const visibleTurns = useMemo(() => {
    if (signalFilter !== 'all') return []
    if (memberFilter === 'user') return []
    if (memberFilter !== 'all') {
      return filteredTurns.filter((t) => t.member_id === memberFilter)
    }
    return filteredTurns
  }, [filteredTurns, memberFilter, signalFilter])

  const userLastReadSeq = room.user_last_read_seq || 0
  const firstUnreadSeq = useMemo(() => {
    if (userLastReadSeq <= 0) return null
    const found = visibleMessages.find(
      (m) => m.seq > userLastReadSeq && m.role !== 'user' && m.role !== 'human',
    )
    return found ? found.seq : null
  }, [visibleMessages, userLastReadSeq])

  const latestSeq = useMemo(() => {
    let max = 0
    for (const m of messages) {
      if (m.seq > max) max = m.seq
    }
    return max
  }, [messages])

  const scrollAndHighlight = useCallback((seq: number) => {
    const container = scrollerRef.current
    if (!container || !seq) return
    const targetEl = container.querySelector<HTMLElement>(`[data-msg-seq="${seq}"]`)
    if (!targetEl) return
    setAtBottom(false)
    targetEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setHighlightedSeq(seq)
    if (highlightTimerRef.current !== null) {
      window.clearTimeout(highlightTimerRef.current)
    }
    highlightTimerRef.current = window.setTimeout(() => {
      setHighlightedSeq((prev) => (prev === seq ? null : prev))
      highlightTimerRef.current = null
    }, 1800)
  }, [])

  useEffect(() => {
    return () => {
      if (highlightTimerRef.current !== null) {
        window.clearTimeout(highlightTimerRef.current)
      }
      const api = getCssHighlightApi()
      if (api) {
        api.highlights.delete('council-search')
        api.highlights.delete('council-search-active')
      }
    }
  }, [])

  // Focus search input when searchOpen opens
  useEffect(() => {
    if (!searchOpen) return
    requestAnimationFrame(() => {
      searchInputRef.current?.focus()
      searchInputRef.current?.select()
    })
  }, [searchOpen])

  useEffect(() => {
    if (!jumpTarget || !jumpTarget.seq) return
    scrollAndHighlight(jumpTarget.seq)
  }, [jumpTarget, scrollAndHighlight])

  // Reset search match index on query/filter/room/view change
  const trimmedSearch = searchQuery.trim()
  useEffect(() => {
    setActiveMatchIdx(0)
    if (trimmedSearch) {
      setSearchNavTick((t) => t + 1)
    }
  }, [trimmedSearch, memberFilter, signalFilter, room.id, compareView, normalizedMode])

  // Collect search matches & apply CSS Custom Highlight API
  const streamDigest = filteredTurns
    .map((t) => `${t.member_id}:${(t.text || '').length}:${(t.steps || []).length}`)
    .join('|')

  useEffect(() => {
    const api = getCssHighlightApi()
    const container = scrollerRef.current

    if (!trimmedSearch || !container) {
      matchRangesRef.current = []
      setMatchCount(0)
      if (api) {
        api.highlights.delete('council-search')
        api.highlights.delete('council-search-active')
      }
      return
    }

    const qLower = trimmedSearch.toLowerCase()
    const qLen = qLower.length
    const maxMatches = 2000

    if (api) {
      const entries: Array<{ range: Range; seq: number }> = []
      const msgEls = container.querySelectorAll<HTMLElement>('[data-msg-seq]')
      for (const msgEl of Array.from(msgEls)) {
        if (entries.length >= maxMatches) break
        const seqAttr = Number(msgEl.getAttribute('data-msg-seq') || '0')
        const walker = document.createTreeWalker(msgEl, NodeFilter.SHOW_TEXT, {
          acceptNode(node) {
            const parent = node.parentElement
            if (!parent) return NodeFilter.FILTER_REJECT
            if (
              parent.closest(
                '[data-search-ignore="true"], .council-hover-actions, button, input, textarea, select',
              )
            ) {
              return NodeFilter.FILTER_REJECT
            }
            if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT
            return NodeFilter.FILTER_ACCEPT
          },
        })

        let textNode = walker.nextNode()
        while (textNode && entries.length < maxMatches) {
          const text = textNode.nodeValue || ''
          const lower = text.toLowerCase()
          let from = 0
          let pos = lower.indexOf(qLower, from)
          while (pos !== -1 && entries.length < maxMatches) {
            const range = new Range()
            range.setStart(textNode, pos)
            range.setEnd(textNode, pos + qLen)
            entries.push({ range, seq: seqAttr })
            from = pos + qLen
            pos = lower.indexOf(qLower, from)
          }
          textNode = walker.nextNode()
        }
      }

      matchRangesRef.current = entries
      setMatchCount(entries.length)
      const clampedIdx = entries.length > 0 ? Math.min(activeMatchIdx, entries.length - 1) : 0
      if (clampedIdx !== activeMatchIdx) setActiveMatchIdx(clampedIdx)

      api.highlights.delete('council-search')
      api.highlights.delete('council-search-active')

      if (entries.length > 0) {
        const allHighlight = new api.HighlightCtor(...entries.map((e) => e.range))
        allHighlight.priority = 0
        api.highlights.set('council-search', allHighlight)

        const activeEntry = entries[clampedIdx]
        const activeHighlight = new api.HighlightCtor(activeEntry.range)
        activeHighlight.priority = 1
        api.highlights.set('council-search-active', activeHighlight)
      }
    } else {
      // Fallback when CSS.highlights is unavailable: scan message text so counter & jumping still work
      const entries: Array<{ seq: number }> = []
      for (const msg of visibleMessages) {
        if (entries.length >= maxMatches) break
        const haystack = `${msg.text || ''}\n${msg.error || ''}`.toLowerCase()
        let pos = haystack.indexOf(qLower, 0)
        while (pos !== -1 && entries.length < maxMatches) {
          if (msg.seq > 0) entries.push({ seq: msg.seq })
          pos = haystack.indexOf(qLower, pos + qLen)
        }
      }
      matchRangesRef.current = entries
      setMatchCount(entries.length)
      const clampedIdx = entries.length > 0 ? Math.min(activeMatchIdx, entries.length - 1) : 0
      if (clampedIdx !== activeMatchIdx) setActiveMatchIdx(clampedIdx)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trimmedSearch, visibleMessages, streamDigest, compareView, normalizedMode])

  // Update active match highlight in O(1) without re-walking DOM
  useEffect(() => {
    const api = getCssHighlightApi()
    if (!api) return
    api.highlights.delete('council-search-active')
    if (!trimmedSearch) return
    const entries = matchRangesRef.current
    if (entries.length === 0) return
    const clampedIdx = Math.min(activeMatchIdx, entries.length - 1)
    const activeEntry = entries[clampedIdx]
    if (!activeEntry?.range) return
    const activeHighlight = new api.HighlightCtor(activeEntry.range)
    activeHighlight.priority = 1
    api.highlights.set('council-search-active', activeHighlight)
  }, [trimmedSearch, activeMatchIdx, matchCount])

  // Scroll to active match only when user navigates or changes query
  useEffect(() => {
    if (!trimmedSearch || searchNavTick === 0) return
    const entries = matchRangesRef.current
    if (entries.length === 0) return
    const idx = Math.min(activeMatchIdx, entries.length - 1)
    const entry = entries[idx]
    if (!entry) return

    const api = getCssHighlightApi()
    if (api && entry.range) {
      try {
        const el =
          entry.range.startContainer.nodeType === Node.ELEMENT_NODE
            ? (entry.range.startContainer as HTMLElement)
            : entry.range.startContainer.parentElement
        if (el) {
          setAtBottom(false)
          el.scrollIntoView({ behavior: 'smooth', block: 'center' })
        }
      } catch {
        if (entry.seq > 0) scrollAndHighlight(entry.seq)
      }
    } else if (entry.seq > 0) {
      scrollAndHighlight(entry.seq)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchNavTick, activeMatchIdx])

  const stepSearchMatch = (delta: number) => {
    if (matchCount === 0) return
    setActiveMatchIdx((prev) => (prev + delta + matchCount) % matchCount)
    setSearchNavTick((t) => t + 1)
  }

  const handleCloseSearch = () => {
    setSearchQuery('')
    setActiveMatchIdx(0)
    onCloseSearch?.()
  }

  // Auto-scroll when near bottom
  useEffect(() => {
    const el = scrollerRef.current
    if (!el || !atBottom || !autoScrollEnabled) return
    el.scrollTo({ top: el.scrollHeight, behavior: 'auto' })
  }, [filteredMessages.length, streamDigest, room.id, atBottom, autoScrollEnabled])

  // Reset to bottom when switching rooms
  useEffect(() => {
    setAtBottom(true)
    setHighlightedSeq(null)
    setSearchQuery('')
    setMemberFilter('all')
    setSignalFilter('all')
    setActiveMatchIdx(0)
    setSavedJudgeSeqs({})
    const el = scrollerRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [room.id])

  const handleScroll = () => {
    const el = scrollerRef.current
    if (!el) return
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight
    setAtBottom(distance < 100)
  }

  const jumpToBottom = () => {
    const el = scrollerRef.current
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    setAtBottom(true)
  }

  const copyText = (text: string) => {
    void navigator.clipboard.writeText(text).catch(() => {})
  }

  const getSelectedText = () =>
    typeof window !== 'undefined' ? window.getSelection()?.toString().trim() || '' : ''

  const handleBubbleContextMenu = (msg: ChatMessage) => (e: MouseEvent<HTMLElement>) => {
    if (!onOpenChatMenu) return
    const target = e.target as HTMLElement | null
    if (target?.closest('input, textarea, [contenteditable="true"]')) return
    e.stopPropagation()
    e.preventDefault()
    onOpenChatMenu(
      { x: e.clientX, y: e.clientY },
      { message: msg, selectedText: getSelectedText() },
    )
  }

  const handleSaveJudge = async (msg: ChatMessage) => {
    if (!onSaveJudgeToMemory || !msg.text?.trim()) return
    await onSaveJudgeToMemory(msg.text)
    if (msg.seq > 0) {
      setSavedJudgeSeqs((prev) => ({ ...prev, [msg.seq]: true }))
    }
  }

  const handleMerge = async (memberId: string) => {
    if (!onMergeMember || mergingMemberId) return
    setMergingMemberId(memberId)
    try {
      await onMergeMember(memberId)
    } finally {
      setMergingMemberId((prev) => (prev === memberId ? null : prev))
    }
  }

  const activeMembers = useMemo(() => members.filter((m) => !m.removed), [members])
  const sortedFilterMembers = useMemo(() => {
    const active = members.filter((m) => !m.removed)
    const removed = members.filter((m) => m.removed)
    return [...active, ...removed]
  }, [members])

  // Compare round grouping
  const compareItems = useMemo<CompareStreamItem[]>(() => {
    if (normalizedMode !== 'compare' || compareView !== 'columns') return []
    const items: CompareStreamItem[] = []
    const roundByUserSeq = new Map<number, CompareRound>()
    let currentRound: CompareRound | null = null
    let lastUserRound: CompareRound | null = null

    for (const msg of visibleMessages) {
      const isSpecialStandalone =
        msg.kind === 'scorecard' ||
        msg.type === 'scorecard' ||
        msg.kind === 'question' ||
        msg.type === 'question' ||
        msg.signal === 'health' ||
        msg.role === 'system' ||
        msg.type === 'system' ||
        isChallengeMessage(msg)

      if (msg.role === 'user' || msg.role === 'human') {
        const round: CompareRound = {
          id: `round-u-${msg.seq}-${msg.id || ''}`,
          user: msg,
          replies: [],
          liveTurns: [],
          judges: [],
        }
        items.push({ kind: 'round', round })
        if (msg.seq > 0) roundByUserSeq.set(msg.seq, round)
        currentRound = round
        lastUserRound = round
        continue
      }

      if (isJudgeMessage(msg)) {
        const pSeq = msg.judge_meta?.prompt_seq
        const target = (pSeq && roundByUserSeq.get(pSeq)) || currentRound
        if (target) {
          target.judges.push(msg)
        } else {
          items.push({ kind: 'standalone', message: msg })
        }
        continue
      }

      if (isSpecialStandalone) {
        items.push({ kind: 'standalone', message: msg })
        continue
      }

      // Assistant reply
      const targetByReply =
        msg.reply_to_seq && msg.reply_to_seq > 0 ? roundByUserSeq.get(msg.reply_to_seq) : undefined
      if (targetByReply) {
        targetByReply.replies.push(msg)
      } else if (currentRound) {
        currentRound.replies.push(msg)
      } else {
        const orphan: CompareRound = {
          id: `round-orphan-${msg.seq}-${msg.id || ''}`,
          replies: [msg],
          liveTurns: [],
          judges: [],
        }
        items.push({ kind: 'round', round: orphan })
        currentRound = orphan
      }
    }

    if (visibleTurns.length > 0) {
      if (lastUserRound) {
        lastUserRound.liveTurns.push(...visibleTurns)
      } else if (currentRound) {
        currentRound.liveTurns.push(...visibleTurns)
      } else {
        items.push({
          kind: 'round',
          round: {
            id: 'round-live',
            replies: [],
            liveTurns: [...visibleTurns],
            judges: [],
          },
        })
      }
    }

    return items
  }, [normalizedMode, compareView, visibleMessages, visibleTurns])

  const isLegacyStaged =
    String(room.routing_mode) === 'staged' || (detail.channels && detail.channels.length > 1)
  const isAwaitingApproval = Boolean(
    room.awaiting_approval ||
      workflow_state?.awaiting_approval ||
      (workflow_state?.phase || room.phase || '').toLowerCase() === 'awaiting_approval',
  )
  const pendingHandoffs = workflow_state?.pending_handoffs || handoffs || []
  const worktreeSteps =
    workflow_state?.worktree_steps ||
    handoffs.filter((h) => h.branch || h.worktree_branch || h.status)
  const showFixCard =
    isLegacyStaged &&
    ((workflow_state?.phase || room.phase || '').toLowerCase() === 'review' ||
      activeChannel === 'group:review' ||
      activeChannel === 'review')

  const hasAssistantReply = messages.some((m) => m.role === 'assistant' && Boolean(m.text?.trim()))
  const canContinue =
    (active_turns || []).length === 0 &&
    room.status !== 'running' &&
    hasAssistantReply &&
    normalizedMode === 'board'

  const renderSpecialOrStandardMessage = (msg: ChatMessage) => {
    const showNewDivider = firstUnreadSeq !== null && msg.seq === firstUnreadSeq
    const replyTarget =
      msg.reply_to_seq && msg.reply_to_seq > 0 ? messageBySeq.get(msg.reply_to_seq) : undefined
    const replyAuthor = replyTarget ? getMessageAuthor(replyTarget, memberMap) : undefined
    const isHighlighted = msg.seq > 0 && highlightedSeq === msg.seq

    const newDividerNode = showNewDivider ? (
      <div
        data-search-ignore="true"
        className="my-4 flex items-center gap-3"
        role="separator"
        aria-label="未读消息分界线"
      >
        <div className="flex-1 h-px" style={{ background: 'var(--red)', opacity: 0.7 }} />
        <button
          type="button"
          onClick={() => {
            if (latestSeq > 0) onMarkRead?.(latestSeq)
          }}
          className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[10.5px] font-semibold border cursor-pointer transition-opacity hover:opacity-85 shrink-0"
          style={{
            background: 'var(--red-soft)',
            borderColor: 'var(--red)',
            color: 'var(--red)',
          }}
          title="点击将当前全部消息标为已读"
        >
          <span>NEW</span>
          <span>·</span>
          <span>标为已读</span>
        </button>
        <div className="flex-1 h-px" style={{ background: 'var(--red)', opacity: 0.7 }} />
      </div>
    ) : null

    if (isJudgeMessage(msg)) {
      return (
        <div key={`judge-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <JudgeVerdictCard
            message={msg}
            highlighted={isHighlighted}
            saved={msg.seq > 0 ? Boolean(savedJudgeSeqs[msg.seq]) : false}
            onSaveToMemory={onSaveJudgeToMemory ? () => handleSaveJudge(msg) : undefined}
            onCopy={copyText}
            onContextMenu={handleBubbleContextMenu(msg)}
          />
        </div>
      )
    }

    if (msg.kind === 'scorecard' || msg.type === 'scorecard') {
      const sc = msg.scorecard as Record<string, unknown> | undefined
      const scSummary =
        typeof sc?.summary === 'string' && sc.summary.trim() ? sc.summary.trim() : null
      const scReason =
        typeof sc?.reason === 'string' && sc.reason.trim() ? sc.reason.trim() : null
      const scOutcome =
        typeof sc?.outcome === 'string' && sc.outcome.trim()
          ? sc.outcome.trim()
          : typeof sc?.status === 'string' && sc.status.trim()
            ? sc.status.trim()
            : null
      return (
        <div key={`sc-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <div
            data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
            className="my-3.5 flex justify-center"
          >
            <article
              className="w-full rounded-2xl border overflow-hidden transition-shadow duration-300"
              style={{
                maxWidth: 'var(--chat-max-w)',
                background: 'var(--bg-surface)',
                borderColor: 'light-dark(#0d9488, #2dd4bf)',
                boxShadow: isHighlighted
                  ? '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)'
                  : 'var(--shadow-sm)',
              }}
            >
              <div
                data-search-ignore="true"
                className="flex items-center flex-wrap gap-2 px-4 py-2.5 border-b text-[12.5px]"
                style={{
                  background: 'light-dark(rgba(13, 148, 136, 0.10), rgba(45, 212, 191, 0.14))',
                  borderColor: 'light-dark(rgba(13, 148, 136, 0.25), rgba(45, 212, 191, 0.25))',
                }}
              >
                <span
                  className="inline-flex items-center gap-1.5 font-semibold"
                  style={{ color: 'light-dark(#0f766e, #5eead4)' }}
                >
                  <Trophy size={14} />
                  <span>最终验收成绩单</span>
                </span>
                {scOutcome && (
                  <span
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-semibold"
                    style={{
                      background:
                        'light-dark(rgba(16, 185, 129, 0.16), rgba(52, 211, 153, 0.2))',
                      color: 'light-dark(#047857, #6ee7b7)',
                    }}
                  >
                    <CheckCircle2 size={10.5} />
                    <span>{scOutcome}</span>
                  </span>
                )}
                {(msg.ts ?? msg.at) && (
                  <span
                    className="ml-auto text-[11px] tabular-nums"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    {formatShortTime(msg.ts ?? msg.at)}
                  </span>
                )}
              </div>

              <div className="px-4 py-3 space-y-2.5">
                <Markdown content={msg.text || ''} />
                {(scSummary || scReason) && (
                  <div
                    className="flex flex-wrap gap-1.5 pt-1 border-t"
                    style={{ borderColor: 'var(--border-subtle)' }}
                  >
                    {scSummary && (
                      <span
                        className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium"
                        style={{
                          background:
                            'light-dark(rgba(13, 148, 136, 0.10), rgba(45, 212, 191, 0.14))',
                          color: 'light-dark(#0f766e, #5eead4)',
                        }}
                      >
                        摘要：{scSummary}
                      </span>
                    )}
                    {scReason && (
                      <span
                        className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium"
                        style={{
                          background: 'var(--bg-elevated)',
                          color: 'var(--text-secondary)',
                        }}
                      >
                        原因：{scReason}
                      </span>
                    )}
                  </div>
                )}
              </div>
            </article>
          </div>
        </div>
      )
    }

    if (msg.kind === 'question' || msg.type === 'question') {
      const qid =
        msg.question_id ||
        (typeof msg.meta?.question_id === 'string' ? msg.meta.question_id : undefined)
      const linkedQuestion = qid ? questionById.get(qid) : undefined
      const isOpenOperator = Boolean(
        linkedQuestion && linkedQuestion.status === 'open' && linkedQuestion.audience === 'operator',
      )
      const qText =
        msg.signal_summary ||
        msg.text ||
        linkedQuestion?.title ||
        linkedQuestion?.body ||
        '待确认问题'
      return (
        <div key={`q-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <div
            data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
            className="my-2.5 flex justify-center"
          >
            <div
              className="inline-flex items-center flex-wrap gap-2 px-3.5 py-2 rounded-xl border text-[12px] leading-snug max-w-[88%] transition-shadow duration-300"
              style={{
                background: 'var(--amber-soft)',
                borderColor: 'var(--amber)',
                color: 'var(--text-primary)',
                boxShadow: isHighlighted
                  ? '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)'
                  : undefined,
              }}
            >
              <HelpCircle size={13.5} className="shrink-0" style={{ color: 'var(--amber)' }} />
              {qid && (
                <span
                  data-search-ignore="true"
                  className="px-1.5 py-0.5 rounded font-mono text-[10.5px] font-semibold shrink-0"
                  style={{ background: 'var(--bg-surface)', color: 'var(--amber)' }}
                >
                  {qid}
                </span>
              )}
              <span className="break-words max-w-[520px]">{summarizeSnippet(qText, 120)}</span>
              {linkedQuestion && linkedQuestion.status !== 'open' && (
                <span
                  data-search-ignore="true"
                  className="px-1.5 py-0.5 rounded-full text-[10.5px] shrink-0"
                  style={{ background: 'var(--bg-surface)', color: 'var(--text-muted)' }}
                >
                  {linkedQuestion.status === 'answered' ? '已回答' : '已忽略'}
                </span>
              )}
              {isOpenOperator && onOpenQuestions && (
                <button
                  type="button"
                  data-search-ignore="true"
                  onClick={onOpenQuestions}
                  className="px-2 py-0.5 rounded-lg text-[11px] font-semibold cursor-pointer shrink-0 hover:opacity-90"
                  style={{ background: 'var(--amber)', color: '#fff' }}
                >
                  查看待答
                </button>
              )}
            </div>
          </div>
        </div>
      )
    }

    if (msg.signal === 'health') {
      const recovered = /恢复|已恢复|正常|healthy|recovered|\bok\b/i.test(
        `${msg.signal_summary || ''} ${msg.text || ''}`,
      )
      const accentColor = recovered ? 'var(--accent)' : 'var(--amber)'
      const softBg = recovered ? 'var(--accent-soft)' : 'var(--amber-soft)'
      return (
        <div key={`health-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <div
            data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
            className="my-3 flex justify-center"
          >
            <div
              className="inline-flex items-start gap-2 px-3.5 py-2 rounded-xl border text-[12px] leading-snug max-w-[85%] transition-shadow duration-300"
              style={{
                background: softBg,
                borderColor: accentColor,
                color: 'var(--text-primary)',
                boxShadow: isHighlighted
                  ? '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)'
                  : undefined,
              }}
            >
              <Activity size={14} className="shrink-0 mt-0.5" style={{ color: accentColor }} />
              <div className="min-w-0">
                {msg.signal_summary && (
                  <span className="font-semibold mr-1.5" style={{ color: accentColor }}>
                    {msg.signal_summary}
                  </span>
                )}
                <span style={{ color: 'var(--text-secondary)' }}>{msg.text}</span>
              </div>
            </div>
          </div>
        </div>
      )
    }

    if (msg.role === 'system' || msg.type === 'system') {
      if (msg.kind === 'compact') {
        return (
          <div key={`sys-${msg.seq}-${msg.id || ''}`}>
            {newDividerNode}
            <div
              data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
              className="my-3 flex justify-center"
            >
              <span
                className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-[11.5px] leading-snug text-center max-w-[85%] border border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[var(--text-secondary)] transition-shadow duration-300"
                style={
                  isHighlighted
                    ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
                    : undefined
                }
              >
                <RefreshCw size={11.5} className="shrink-0 text-[var(--text-muted)]" />
                <span>{msg.text}</span>
              </span>
            </div>
          </div>
        )
      }
      return (
        <div key={`sys-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <div
            data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
            className="my-3 flex justify-center"
          >
            <span
              className="px-3 py-1 rounded-full text-[11.5px] leading-snug text-center max-w-[85%] transition-shadow duration-300"
              style={{
                background: 'var(--bg-chip)',
                color: 'var(--text-secondary)',
                boxShadow: isHighlighted
                  ? '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)'
                  : undefined,
              }}
            >
              {msg.text}
            </span>
          </div>
        </div>
      )
    }

    if (isChallengeMessage(msg)) {
      return (
        <div key={`ch-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <div
            data-msg-seq={msg.seq > 0 ? msg.seq : undefined}
            className="rounded-2xl transition-shadow duration-300"
            style={
              isHighlighted
                ? { boxShadow: '0 0 0 2px var(--blue), 0 0 0 5px var(--blue-soft)' }
                : undefined
            }
          >
            <ChallengeCard message={msg} />
          </div>
        </div>
      )
    }

    if (msg.role === 'user' || msg.role === 'human') {
      return (
        <div key={`u-${msg.seq}-${msg.id || ''}`}>
          {newDividerNode}
          <UserBubble
            message={msg}
            roomId={room.id}
            highlighted={isHighlighted}
            replyTarget={replyTarget}
            replyAuthor={replyAuthor}
            onJumpToSeq={scrollAndHighlight}
            onReply={onReplyMessage ? () => onReplyMessage(msg) : undefined}
            onRetry={onRetryMessage ? () => void onRetryMessage(msg) : undefined}
            onEditResend={
              onEditResendMessage ? (newText) => onEditResendMessage(msg, newText) : undefined
            }
            onFork={onForkFromMessage ? () => void onForkFromMessage(msg) : undefined}
            onPreviewImage={(url, label) => setLightboxImage({ url, label })}
            onContextMenu={handleBubbleContextMenu(msg)}
          />
        </div>
      )
    }

    return (
      <div key={`a-${msg.seq}-${msg.id || ''}`}>
        {newDividerNode}
        <AgentBubble
          message={msg}
          member={msg.member_id ? memberMap.get(msg.member_id) : undefined}
          streaming={Boolean(msg.streaming)}
          highlighted={isHighlighted}
          defaultExpanded={defaultExpandThinking}
          showTelemetry={showTelemetry}
          replyTarget={replyTarget}
          replyAuthor={replyAuthor}
          onJumpToSeq={scrollAndHighlight}
          onCopy={copyText}
          onReply={onReplyMessage ? () => onReplyMessage(msg) : undefined}
          onRetry={onRetryMessage ? () => void onRetryMessage(msg) : undefined}
          onFork={onForkFromMessage ? () => void onForkFromMessage(msg) : undefined}
          onChallenge={() => onChallengeMessage(msg)}
          onInspectMember={onInspectMember}
          onContextMenu={handleBubbleContextMenu(msg)}
        />
      </div>
    )
  }

  return (
    <div className="relative flex-1 min-h-0 flex flex-col">
      {/* Sticky In-room Search & Filter Bar */}
      {showSearchBar && (
        <div
          data-search-ignore="true"
          className="shrink-0 z-20 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2 space-y-2"
        >
          <div className="flex items-center gap-2 flex-wrap">
            <div className="flex-1 min-w-[200px] flex items-center gap-2 h-8 px-2.5 rounded-lg border border-[var(--border-subtle)] focus-within:border-[var(--border-focus)] bg-[var(--bg-input)]">
              <Search size={13.5} className="shrink-0 text-[var(--text-muted)]" />
              <input
                ref={searchInputRef}
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    stepSearchMatch(e.shiftKey ? -1 : 1)
                  } else if (e.key === 'Escape') {
                    e.preventDefault()
                    handleCloseSearch()
                  }
                }}
                placeholder="在当前群聊中搜索..."
                aria-label="在当前群聊中搜索"
                className="flex-1 min-w-0 bg-transparent border-0 outline-none text-[12.5px]"
              />
              {trimmedSearch && (
                <span className="text-[11px] font-mono tabular-nums text-[var(--text-muted)] shrink-0">
                  {matchCount > 0 ? `${Math.min(activeMatchIdx + 1, matchCount)}/${matchCount}` : '0/0'}
                </span>
              )}
            </div>

            <div className="flex items-center gap-0.5 shrink-0">
              <button
                type="button"
                disabled={matchCount === 0}
                onClick={() => stepSearchMatch(-1)}
                title="上一处 (Shift+Enter)"
                aria-label="上一处匹配"
                className="p-1.5 rounded-md cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] disabled:opacity-35"
              >
                <ChevronUp size={14} />
              </button>
              <button
                type="button"
                disabled={matchCount === 0}
                onClick={() => stepSearchMatch(1)}
                title="下一处 (Enter)"
                aria-label="下一处匹配"
                className="p-1.5 rounded-md cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] disabled:opacity-35"
              >
                <ChevronDown size={14} />
              </button>
            </div>

            <select
              value={memberFilter}
              onChange={(e) => setMemberFilter(e.target.value)}
              aria-label="按成员筛选"
              className="h-8 px-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-input)] text-[12px] cursor-pointer outline-none focus:border-[var(--border-focus)]"
            >
              <option value="all">全部成员</option>
              <option value="user">你</option>
              {sortedFilterMembers.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                  {m.removed ? '（已移出）' : ''}
                </option>
              ))}
            </select>

            <button
              type="button"
              onClick={handleCloseSearch}
              title="关闭搜索 (Esc)"
              aria-label="关闭搜索栏"
              className="p-1.5 rounded-md cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-muted)] hover:text-[var(--text-primary)] shrink-0"
            >
              <X size={14} />
            </button>
          </div>

          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-1 flex-wrap" role="group" aria-label="消息类型筛选">
              {SIGNAL_FILTER_OPTIONS.map((opt) => {
                const active = signalFilter === opt.id
                return (
                  <button
                    key={opt.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setSignalFilter(opt.id)}
                    className={`px-2 py-0.5 rounded-full text-[11px] font-medium cursor-pointer transition-colors border ${
                      active
                        ? 'bg-[var(--ink)] text-[var(--ink-contrast)] border-transparent'
                        : 'bg-transparent text-[var(--text-secondary)] border-[var(--border-subtle)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                    }`}
                  >
                    {opt.label}
                  </button>
                )
              })}
            </div>

            {hasFilterCriteria && (
              <button
                type="button"
                onClick={() => {
                  setMemberFilter('all')
                  setSignalFilter('all')
                }}
                className="text-[11px] text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:underline cursor-pointer shrink-0"
              >
                重置筛选（{visibleMessages.length}/{filteredMessages.length}）
              </button>
            )}
          </div>
        </div>
      )}

      {/* Slim Compare Mode Bar */}
      {normalizedMode === 'compare' && (
        <div
          data-search-ignore="true"
          className="shrink-0 z-10 border-b border-[var(--border-subtle)] bg-[var(--bg-app)] px-5 py-1.5 flex items-center justify-between gap-2"
        >
          <div
            role="group"
            aria-label="对比视图切换"
            className="inline-flex items-center bg-[var(--bg-elevated)] rounded-lg p-0.5 gap-0.5"
          >
            <button
              type="button"
              aria-pressed={compareView === 'columns'}
              onClick={() => setCompareView('columns')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11.5px] font-medium cursor-pointer transition-all ${
                compareView === 'columns'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                  : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
              }`}
            >
              <Columns3 size={12.5} />
              <span>并排对比</span>
            </button>
            <button
              type="button"
              aria-pressed={compareView === 'list'}
              onClick={() => setCompareView('list')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11.5px] font-medium cursor-pointer transition-all ${
                compareView === 'list'
                  ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                  : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
              }`}
            >
              <List size={12.5} />
              <span>列表视图</span>
            </button>
          </div>

          {onJudgeRound && (
            <button
              type="button"
              onClick={() => onJudgeRound()}
              className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer"
            >
              <Scale size={12.5} />
              <span>AI 裁判总结</span>
            </button>
          )}
        </div>
      )}

      {/* Main Scrollable Canvas */}
      <div
        ref={scrollerRef}
        onScroll={handleScroll}
        onContextMenu={(e) => {
          if (!onOpenChatMenu) return
          const target = e.target as HTMLElement | null
          if (target?.closest('input, textarea, [contenteditable="true"]')) return
          e.preventDefault()
          onOpenChatMenu({ x: e.clientX, y: e.clientY }, { selectedText: getSelectedText() })
        }}
        className="council-chat-canvas flex-1 overflow-y-auto scroller px-6 py-4"
      >
        {visibleMessages.length === 0 && visibleTurns.length === 0 ? (
          <div className="mx-auto py-24 flex justify-center" style={{ maxWidth: 'var(--chat-max-w)' }}>
            <div className="max-w-[420px] text-center space-y-4">
              {hasFilterCriteria ? (
                <div className="space-y-2">
                  <div className="text-[15px] font-semibold text-[var(--text-primary)]">
                    没有符合当前筛选条件的消息
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setMemberFilter('all')
                      setSignalFilter('all')
                    }}
                    className="council-btn-surface px-3 py-1.5 rounded-lg text-[12px] font-medium cursor-pointer"
                  >
                    清除筛选条件
                  </button>
                </div>
              ) : (
                <>
                  {activeMembers.length > 0 && (
                    <div className="flex items-center justify-center -space-x-1.5">
                      {activeMembers.slice(0, 6).map((m) => (
                        <div key={m.id} className="rounded-full ring-2 ring-[var(--bg-app)]">
                          <AgentAvatar
                            name={m.name}
                            color={m.avatar_color}
                            driverId={m.driver_id}
                            model={m.model}
                            size={32}
                          />
                        </div>
                      ))}
                      {activeMembers.length > 6 && (
                        <span
                          className="w-8 h-8 rounded-full ring-2 ring-[var(--bg-app)] inline-flex items-center justify-center text-[11px] font-medium tabular-nums border"
                          style={{
                            background: 'var(--bg-elevated)',
                            borderColor: 'var(--border-subtle)',
                            color: 'var(--text-secondary)',
                          }}
                        >
                          +{activeMembers.length - 6}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="space-y-1.5">
                    <div className="text-[16px] font-semibold tracking-tight tabular-nums text-[var(--text-primary)]">
                      群聊已就绪，共有 {activeMembers.length} 位成员
                    </div>
                    <p className="text-[13px] leading-relaxed text-[var(--text-muted)]">
                      输入问题即可开始讨论。使用 <code>@</code> 点名指定模型回复，或点击右侧抽屉{' '}
                      <code>+</code> 随时拉入新成员。
                    </p>
                  </div>
                </>
              )}
            </div>
          </div>
        ) : normalizedMode === 'compare' && compareView === 'columns' ? (
          /* Side-by-Side Compare Columns Mode */
          <div className="pb-6 space-y-8">
            {compareItems.map((item) => {
              if (item.kind === 'standalone') {
                return (
                  <div
                    key={`cs-${item.message.seq}-${item.message.id || ''}`}
                    className="mx-auto"
                    style={{ maxWidth: 'var(--chat-max-w)' }}
                  >
                    {renderSpecialOrStandardMessage(item.message)}
                  </div>
                )
              }

              const { round } = item
              const hasCards = round.replies.length > 0 || round.liveTurns.length > 0
              return (
                <section key={round.id} className="space-y-3.5">
                  {round.user && (
                    <div className="mx-auto space-y-1.5" style={{ maxWidth: 'var(--chat-max-w)' }}>
                      <div
                        data-search-ignore="true"
                        className="flex items-center justify-between gap-2 px-1"
                      >
                        <span className="text-[11px] font-medium text-[var(--text-muted)] tabular-nums">
                          你的提问
                          {(round.user.ts ?? round.user.at)
                            ? ` · ${formatShortTime(round.user.ts ?? round.user.at)}`
                            : ''}
                        </span>
                        <div className="flex items-center gap-1.5">
                          {onJudgeRound && round.user.seq > 0 && hasCards && (
                            <button
                              type="button"
                              onClick={() => onJudgeRound(round.user!.seq)}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                            >
                              <Scale size={11.5} />
                              <span>AI 裁判总结此轮</span>
                            </button>
                          )}
                        </div>
                      </div>

                      <UserBubble
                        message={round.user}
                        roomId={room.id}
                        centered
                        highlighted={round.user.seq > 0 && highlightedSeq === round.user.seq}
                        replyTarget={
                          round.user.reply_to_seq && round.user.reply_to_seq > 0
                            ? messageBySeq.get(round.user.reply_to_seq)
                            : undefined
                        }
                        replyAuthor={
                          round.user.reply_to_seq && messageBySeq.get(round.user.reply_to_seq)
                            ? getMessageAuthor(
                                messageBySeq.get(round.user.reply_to_seq)!,
                                memberMap,
                              )
                            : undefined
                        }
                        onJumpToSeq={scrollAndHighlight}
                        onReply={onReplyMessage ? () => onReplyMessage(round.user!) : undefined}
                        onRetry={
                          onRetryMessage ? () => void onRetryMessage(round.user!) : undefined
                        }
                        onEditResend={
                          onEditResendMessage
                            ? (newText) => onEditResendMessage(round.user!, newText)
                            : undefined
                        }
                        onFork={
                          onForkFromMessage
                            ? () => void onForkFromMessage(round.user!)
                            : undefined
                        }
                        onPreviewImage={(url, label) => setLightboxImage({ url, label })}
                        onContextMenu={handleBubbleContextMenu(round.user)}
                      />
                    </div>
                  )}

                  {hasCards && (
                    <div className="max-w-[1440px] mx-auto grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3.5 items-start">
                      {round.replies.map((msg) => {
                        const member = msg.member_id ? memberMap.get(msg.member_id) : undefined
                        return (
                          <CompareModelCard
                            key={`cmp-${msg.seq}-${msg.id || ''}`}
                            message={msg}
                            member={member}
                            streaming={Boolean(msg.streaming)}
                            highlighted={msg.seq > 0 && highlightedSeq === msg.seq}
                            hasWorkspace={Boolean(room.has_workspace)}
                            defaultExpanded={defaultExpandThinking}
                            showTelemetry={showTelemetry}
                            merging={Boolean(member && mergingMemberId === member.id)}
                            onCopy={copyText}
                            onOpenMemberDiff={
                              member && onOpenMemberDiff
                                ? () => onOpenMemberDiff(member.id)
                                : undefined
                            }
                            onMergeMember={
                              member && onMergeMember
                                ? () => void handleMerge(member.id)
                                : undefined
                            }
                            onFollowUp={
                              member && onFollowUpMember
                                ? () => onFollowUpMember(member, msg)
                                : onReplyMessage
                                  ? () => onReplyMessage(msg)
                                  : undefined
                            }
                            onRetry={
                              onRetryMessage ? () => void onRetryMessage(msg) : undefined
                            }
                            onInspectMember={onInspectMember}
                            onContextMenu={handleBubbleContextMenu(msg)}
                          />
                        )
                      })}

                      {round.liveTurns.map((turn) => {
                        const member = memberMap.get(turn.member_id)
                        const pseudoMsg: ChatMessage = {
                          seq: turn.seq || 0,
                          role: 'assistant',
                          member_id: turn.member_id,
                          author_name: member?.name || turn.member_id,
                          driver_id: member?.driver_id,
                          model: member?.model,
                          avatar_color: member?.avatar_color,
                          text: turn.text || '',
                          thinking: turn.thinking,
                          steps: turn.steps,
                          usage: turn.usage,
                          ts: turn.started_at,
                          streaming: true,
                        }
                        return (
                          <CompareModelCard
                            key={`cmp-live-${turn.turn_id || turn.member_id}`}
                            message={pseudoMsg}
                            member={member}
                            streaming
                            hasWorkspace={Boolean(room.has_workspace)}
                            defaultExpanded={defaultExpandThinking}
                            showTelemetry={showTelemetry}
                            onCopy={copyText}
                            onStop={() => onStopMember(turn.member_id)}
                            onInspectMember={onInspectMember}
                            onContextMenu={handleBubbleContextMenu(pseudoMsg)}
                          />
                        )
                      })}
                    </div>
                  )}

                  {round.judges.length > 0 && (
                    <div className="mx-auto space-y-2" style={{ maxWidth: 'var(--chat-max-w)' }}>
                      {round.judges.map((jMsg) => (
                        <JudgeVerdictCard
                          key={`round-j-${jMsg.seq}-${jMsg.id || ''}`}
                          message={jMsg}
                          highlighted={jMsg.seq > 0 && highlightedSeq === jMsg.seq}
                          saved={jMsg.seq > 0 ? Boolean(savedJudgeSeqs[jMsg.seq]) : false}
                          onSaveToMemory={
                            onSaveJudgeToMemory ? () => handleSaveJudge(jMsg) : undefined
                          }
                          onCopy={copyText}
                          onContextMenu={handleBubbleContextMenu(jMsg)}
                        />
                      ))}
                    </div>
                  )}
                </section>
              )
            })}
          </div>
        ) : (
          /* Standard List / Board Timeline Mode */
          <div className="mx-auto pb-4" style={{ maxWidth: 'var(--chat-max-w)' }}>
            {visibleMessages.map((msg) => renderSpecialOrStandardMessage(msg))}

            {/* Live active turns streaming */}
            {visibleTurns.map((turn: ActiveTurn) => {
              const member = memberMap.get(turn.member_id)
              const pseudoMsg: ChatMessage = {
                seq: turn.seq || 0,
                role: 'assistant',
                member_id: turn.member_id,
                author_name: member?.name || turn.member_id,
                driver_id: member?.driver_id,
                model: member?.model,
                avatar_color: member?.avatar_color,
                text: turn.text || '',
                thinking: turn.thinking,
                steps: turn.steps,
                usage: turn.usage,
                ts: turn.started_at,
                streaming: true,
              }
              return (
                <AgentBubble
                  key={`live-${turn.turn_id || turn.member_id}`}
                  message={pseudoMsg}
                  member={member}
                  streaming
                  defaultExpanded={defaultExpandThinking}
                  showTelemetry={showTelemetry}
                  onCopy={copyText}
                  onStop={() => onStopMember(turn.member_id)}
                  onContextMenu={handleBubbleContextMenu(pseudoMsg)}
                />
              )
            })}

            {/* Inline Approval Gate Card */}
            {isAwaitingApproval && (
              <ApprovalGateCard
                planContent={plan_content || ''}
                handoffs={pendingHandoffs}
                members={members}
                hasWorkspace={Boolean(room.has_workspace)}
                defaultParallelWorktrees={Boolean(
                  workflow_state?.use_worktree ??
                    workflow_state?.parallel_worktrees ??
                    room.use_worktree ??
                    room.parallel_worktrees,
                )}
                onApprove={onApprove}
              />
            )}

            {/* Inline Parallel Worktree Progress & Merge Conflict Card */}
            {((worktree_conflicts && worktree_conflicts.length > 0) ||
              (isLegacyStaged &&
                worktreeSteps.some((s) => s.branch || s.worktree_branch))) && (
              <WorktreeCard
                steps={worktreeSteps}
                conflicts={worktree_conflicts || []}
                onResolve={onResolveWorktree}
              />
            )}

            {/* Inline Phase 3 Fix Dispatch Card */}
            {showFixCard && <FixDispatchCard members={members} onDispatch={onDispatchFix} />}

            {/* Sleek Continue Discussion pill */}
            {canContinue && (
              <div className="mt-5 flex justify-center">
                <button
                  type="button"
                  disabled={continuing}
                  onClick={async () => {
                    setContinuing(true)
                    try {
                      await onContinueDiscussion(1)
                    } finally {
                      setContinuing(false)
                    }
                  }}
                  className="council-btn-surface inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-full text-[12px] font-medium cursor-pointer disabled:opacity-50"
                >
                  <RefreshCw size={12} className={continuing ? 'animate-spin' : ''} />
                  <span>{continuing ? '正在发起新一轮...' : '继续讨论 (+1 轮)'}</span>
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {!atBottom && (
        <button
          type="button"
          onClick={jumpToBottom}
          className="council-btn-surface absolute bottom-3 left-1/2 -translate-x-1/2 inline-flex items-center gap-1 px-3 py-1.5 rounded-full text-[12px] font-medium cursor-pointer"
        >
          <span>最新消息</span>
          <ArrowDown size={13} />
        </button>
      )}

      {/* Lightweight Image Lightbox Modal (native <dialog closedby="any">) */}
      <Modal
        open={Boolean(lightboxImage)}
        onClose={() => setLightboxImage(null)}
        title={lightboxImage?.label || '图片预览'}
        maxWidth={960}
      >
        {lightboxImage && (
          <div className="flex flex-col items-center gap-3">
            <img
              src={lightboxImage.url}
              alt={lightboxImage.label}
              className="max-h-[75vh] max-w-full w-auto object-contain rounded-lg border"
              style={{ borderColor: 'var(--border-subtle)' }}
            />
          </div>
        )}
      </Modal>
    </div>
  )
}
