import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react'
import {
  ArrowUp,
  AtSign,
  Crown,
  Loader2,
  MessageSquareQuote,
  Paperclip,
  Reply,
  Slash,
  Square,
  UserPlus,
  Users,
  X,
} from 'lucide-react'
import { buildAttachmentUrl, getAuth } from '../api'
import {
  normalizeRoutingMode,
  type AttachmentChip,
  type ChatMessage,
  type LineComment,
  type PresenceDispatch,
  type RoomMember,
  type RoutingMode,
  type SlashTemplate,
  type UiPreferences,
} from '../types'
import { BUILTIN_SLASH_COMMANDS } from '../uiPrefs'
import { AgentAvatar } from './ui/Avatar'

interface MentionOption {
  id: string
  insertText: string
  label: string
  handle?: string
  sublabel: string
  avatarColor?: string
  driverId?: string
  model?: string
  isAll?: boolean
}

interface SlashOption {
  key: string
  command: string
  label: string
  description: string
  prompt?: string
  action?: 'consensus' | 'checkpoint' | 'export' | 'search'
  isCustom?: boolean
}

interface ComposerProps {
  members: RoomMember[]
  routingMode: RoutingMode
  isRunning: boolean
  hasWorkspace: boolean
  attachments: AttachmentChip[]
  lineComments: LineComment[]
  onRemoveAttachment: (index: number) => void
  onAddAttachment: (att: AttachmentChip) => void
  onRemoveLineComment: (index: number) => void
  onSend: (text: string, mentions: string[], replyToSeq?: number | null) => Promise<void>
  onStop: () => Promise<void>
  onQuickInvite: () => void
  replyTo?: ChatMessage | null
  onCancelReply?: () => void
  presenceDispatch?: PresenceDispatch
  onChangePresenceDispatch?: (next: PresenceDispatch) => void
  pingBar?: ReactNode
  roomId?: string
  uiPrefs?: UiPreferences
  slashTemplates?: SlashTemplate[]
  onUploadImage?: (file: File) => Promise<AttachmentChip | null>
  onSlashAction?: (action: 'consensus' | 'checkpoint' | 'export' | 'search') => void
  prefillText?: { text: string; nonce: number } | null
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function isImageFile(file: File): boolean {
  return file.type.startsWith('image/') || /\.(png|jpe?g|gif|webp|bmp)$/i.test(file.name)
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

export function Composer({
  members,
  routingMode,
  isRunning,
  hasWorkspace: _hasWorkspace,
  attachments,
  lineComments,
  onRemoveAttachment,
  onAddAttachment,
  onRemoveLineComment,
  onSend,
  onStop,
  onQuickInvite,
  replyTo,
  onCancelReply,
  presenceDispatch = 'lead',
  onChangePresenceDispatch,
  pingBar,
  roomId,
  uiPrefs,
  slashTemplates,
  onUploadImage,
  onSlashAction,
  prefillText,
}: ComposerProps) {
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const [uploadingCount, setUploadingCount] = useState(0)
  const [dragActive, setDragActive] = useState(false)
  const [history, setHistory] = useState<string[]>([])
  const [historyIdx, setHistoryIdx] = useState(-1)
  const [showAttachInput, setShowAttachInput] = useState(false)
  const [attachPath, setAttachPath] = useState('')

  // Mention combobox state
  const [mentionQuery, setMentionQuery] = useState<string | null>(null)
  const [mentionStart, setMentionStart] = useState<number>(-1)
  const [activeOptionIdx, setActiveOptionIdx] = useState(0)

  // Slash command combobox state
  const [slashQuery, setSlashQuery] = useState<string | null>(null)
  const [slashStart, setSlashStart] = useState<number>(-1)
  const [activeSlashIdx, setActiveSlashIdx] = useState(0)

  const mentionListboxId = useId()
  const slashListboxId = useId()
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const dragDepthRef = useRef(0)
  const lastPrefillNonceRef = useRef<number | null>(null)

  const sendKey = uiPrefs?.send_key ?? 'enter'
  const activeMembers = useMemo(() => members.filter((m) => !m.removed), [members])

  const mentionOptions = useMemo<MentionOption[]>(() => {
    if (mentionQuery === null) return []
    const q = mentionQuery.toLowerCase()
    const list: MentionOption[] = [
      {
        id: 'all',
        insertText: '@所有人 ',
        label: '所有人',
        sublabel: '唤醒全部活跃成员',
        isAll: true,
      },
      ...activeMembers.map((m) => ({
        id: m.id,
        insertText: m.handle ? `@${m.handle} ` : `@${m.name} `,
        label: m.name,
        handle: m.handle || undefined,
        sublabel: `${m.is_lead ? '群主 · ' : ''}${m.model || m.driver_id}`,
        avatarColor: m.avatar_color,
        driverId: m.driver_id,
        model: m.model,
      })),
    ]
    if (!q) return list
    return list.filter(
      (opt) =>
        opt.label.toLowerCase().includes(q) ||
        (opt.handle ? opt.handle.toLowerCase().includes(q) : false) ||
        opt.sublabel.toLowerCase().includes(q),
    )
  }, [mentionQuery, activeMembers])

  const allSlashOptions = useMemo<SlashOption[]>(() => {
    const builtins: SlashOption[] = BUILTIN_SLASH_COMMANDS.map((cmd) => ({
      key: `builtin:${cmd.command}`,
      command: cmd.command,
      label: cmd.label,
      description: cmd.description,
      prompt: cmd.prompt,
      action: cmd.action,
    }))
    const seen = new Set(builtins.map((b) => b.command.toLowerCase()))
    const custom: SlashOption[] = (slashTemplates || [])
      .map((tpl) => {
        const normalizedCmd = tpl.command.trim().startsWith('/')
          ? tpl.command.trim()
          : `/${tpl.command.trim()}`
        return {
          key: `custom:${tpl.id}`,
          command: normalizedCmd,
          label: tpl.label || normalizedCmd,
          description: tpl.description || '自定义快捷指令',
          prompt: tpl.prompt,
          isCustom: true,
        }
      })
      .filter((tpl) => tpl.command.length > 1 && !seen.has(tpl.command.toLowerCase()))
    return [...builtins, ...custom]
  }, [slashTemplates])

  const slashOptions = useMemo<SlashOption[]>(() => {
    if (slashQuery === null) return []
    const q = slashQuery.toLowerCase()
    if (!q) return allSlashOptions
    return allSlashOptions.filter(
      (opt) =>
        opt.command.slice(1).toLowerCase().includes(q) ||
        opt.command.toLowerCase().includes(q) ||
        opt.label.toLowerCase().includes(q) ||
        opt.description.toLowerCase().includes(q),
    )
  }, [slashQuery, allSlashOptions])

  useEffect(() => {
    setActiveOptionIdx(0)
  }, [mentionQuery])

  useEffect(() => {
    setActiveSlashIdx(0)
  }, [slashQuery])

  useEffect(() => {
    if (replyTo) {
      requestAnimationFrame(() => textareaRef.current?.focus())
    }
  }, [replyTo?.seq])

  // Populate / append prefillText when nonce changes
  useEffect(() => {
    if (!prefillText) return
    if (lastPrefillNonceRef.current === prefillText.nonce) return
    lastPrefillNonceRef.current = prefillText.nonce
    const incoming = prefillText.text
    if (!incoming) return
    setText((prev) => {
      if (!prev.trim()) return incoming
      const sep = prev.endsWith('\n') || prev.endsWith(' ') ? '' : ' '
      return `${prev}${sep}${incoming}`
    })
    requestAnimationFrame(() => {
      const el = textareaRef.current
      if (!el) return
      el.focus()
      const len = el.value.length
      el.setSelectionRange(len, len)
    })
  }, [prefillText])

  // Auto-grow textarea
  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 144)}px`
  }, [text])

  const detectTriggers = (value: string, caret: number) => {
    const before = value.slice(0, caret)
    const mentionMatch = /(^|\s)@([^\s@]*)$/.exec(before)
    if (mentionMatch) {
      setMentionQuery(mentionMatch[2])
      setMentionStart(caret - mentionMatch[2].length - 1)
      setSlashQuery(null)
      setSlashStart(-1)
      return
    }
    const slashMatch = /(^|\s)\/([^\s/]*)$/.exec(before)
    if (slashMatch) {
      setSlashQuery(slashMatch[2])
      setSlashStart(caret - slashMatch[2].length - 1)
      setMentionQuery(null)
      setMentionStart(-1)
      return
    }
    setMentionQuery(null)
    setMentionStart(-1)
    setSlashQuery(null)
    setSlashStart(-1)
  }

  const applyMention = (opt: MentionOption) => {
    const el = textareaRef.current
    if (!el || mentionStart < 0) {
      setText((prev) => `${prev}${prev && !prev.endsWith(' ') ? ' ' : ''}${opt.insertText}`)
      setMentionQuery(null)
      setMentionStart(-1)
      el?.focus()
      return
    }
    const caret = el.selectionStart ?? text.length
    const next = text.slice(0, mentionStart) + opt.insertText + text.slice(caret)
    const newCaret = mentionStart + opt.insertText.length
    setText(next)
    setMentionQuery(null)
    setMentionStart(-1)
    requestAnimationFrame(() => {
      el.focus()
      el.setSelectionRange(newCaret, newCaret)
    })
  }

  const applySlash = (opt: SlashOption) => {
    const el = textareaRef.current
    const caret = el ? (el.selectionStart ?? text.length) : text.length
    const start = slashStart >= 0 ? slashStart : caret
    const beforeToken = text.slice(0, start)
    const afterToken = text.slice(caret)

    setSlashQuery(null)
    setSlashStart(-1)

    if (opt.action) {
      const cleaned = (beforeToken + afterToken).replace(/^\s+/, '')
      setText(cleaned)
      onSlashAction?.(opt.action)
      requestAnimationFrame(() => {
        el?.focus()
      })
      return
    }

    const insert = opt.prompt || ''
    const next = beforeToken + insert + afterToken
    const newCaret = beforeToken.length + insert.length
    setText(next)
    requestAnimationFrame(() => {
      if (!el) return
      el.focus()
      el.setSelectionRange(newCaret, newCaret)
    })
  }

  const uploadImages = async (files: File[]) => {
    if (!onUploadImage || files.length === 0) return
    setUploadingCount((c) => c + files.length)
    try {
      for (const file of files) {
        try {
          const chip = await onUploadImage(file)
          if (chip) onAddAttachment(chip)
        } finally {
          setUploadingCount((c) => Math.max(0, c - 1))
        }
      }
    } catch {
      setUploadingCount(0)
    }
  }

  const handlePaste = (e: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!onUploadImage) return
    const items = Array.from(e.clipboardData?.items || [])
    const imageFiles: File[] = []
    for (const item of items) {
      if (item.type.startsWith('image/')) {
        const file = item.getAsFile()
        if (file) imageFiles.push(file)
      }
    }
    if (imageFiles.length === 0) return
    const plainText = e.clipboardData?.getData('text/plain') || ''
    if (!plainText) {
      e.preventDefault()
    }
    void uploadImages(imageFiles)
  }

  const hasDraggedFiles = (e: DragEvent<HTMLDivElement>) =>
    Array.from(e.dataTransfer?.types || []).includes('Files')

  const handleDragEnter = (e: DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    dragDepthRef.current += 1
    setDragActive(true)
  }

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'copy'
  }

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) {
      setDragActive(false)
    }
  }

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    if (!hasDraggedFiles(e)) return
    e.preventDefault()
    dragDepthRef.current = 0
    setDragActive(false)

    const dropped = Array.from(e.dataTransfer?.files || [])
    if (dropped.length === 0) return

    const toUpload: File[] = []
    for (const file of dropped) {
      if (isImageFile(file) && onUploadImage) {
        toUpload.push(file)
        continue
      }
      let localPath = ''
      try {
        localPath = window.councilDesktop?.getPathForFile?.(file) || ''
      } catch {
        localPath = ''
      }
      if (localPath) {
        const label = file.name || localPath.split(/[\\/]/).filter(Boolean).pop() || localPath
        onAddAttachment({ path: localPath, label })
      } else if (isImageFile(file) && onUploadImage) {
        toUpload.push(file)
      }
    }
    if (toUpload.length > 0) {
      void uploadImages(toUpload)
    }
  }

  const parseMentions = (raw: string): string[] => {
    const ids: string[] = []
    if (/@所有人/.test(raw) || /@all\b/i.test(raw)) {
      ids.push('all')
    }
    for (const m of activeMembers) {
      const handleMatch = m.handle
        ? new RegExp(`(^|[\\s,，。：:;；])@${escapeRegExp(m.handle)}(?=$|[\\s,，。：:;；])`, 'i').test(
            raw,
          )
        : false
      if (raw.includes(`@${m.name}`) || handleMatch || raw.includes(`@${m.id}`)) {
        ids.push(m.id)
      }
    }
    return Array.from(new Set(ids))
  }

  const doSend = async () => {
    let trimmed = text.trim()
    if (!trimmed && attachments.length === 0 && lineComments.length === 0) return
    if (!trimmed) {
      if (lineComments.length > 0 && attachments.length > 0) {
        trimmed = `请查看附加的 ${attachments.length} 个文件与 ${lineComments.length} 条代码行评论。`
      } else if (lineComments.length > 0) {
        trimmed = `请查看以下 ${lineComments.length} 条代码行评论并处理。`
      } else {
        trimmed = `请查看附加文件：${attachments.map((a) => a.label || a.path).join(', ')}`
      }
    }
    if (sending) return
    setSending(true)
    const mentions = parseMentions(trimmed)
    const replyToSeq = replyTo?.seq ?? null
    try {
      await onSend(trimmed, mentions, replyToSeq)
      if (text.trim()) {
        setHistory((prev) => [text.trim(), ...prev.filter((x) => x !== text.trim())].slice(0, 30))
      }
      setHistoryIdx(-1)
      setText('')
      setMentionQuery(null)
      setSlashQuery(null)
      onCancelReply?.()
    } finally {
      setSending(false)
      requestAnimationFrame(() => textareaRef.current?.focus())
    }
  }

  const mentionComboboxOpen = mentionQuery !== null && mentionOptions.length > 0
  const slashComboboxOpen = !mentionComboboxOpen && slashQuery !== null && slashOptions.length > 0

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (mentionComboboxOpen) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setActiveOptionIdx((i) => (i + 1) % mentionOptions.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setActiveOptionIdx((i) => (i - 1 + mentionOptions.length) % mentionOptions.length)
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        applyMention(mentionOptions[activeOptionIdx] || mentionOptions[0])
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        setMentionQuery(null)
        return
      }
    }

    if (slashComboboxOpen) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setActiveSlashIdx((i) => (i + 1) % slashOptions.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setActiveSlashIdx((i) => (i - 1 + slashOptions.length) % slashOptions.length)
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        applySlash(slashOptions[activeSlashIdx] || slashOptions[0])
        return
      }
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        setSlashQuery(null)
        return
      }
    }

    if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
      if (sendKey === 'ctrl_enter') {
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault()
          void doSend()
          return
        }
      } else if (!e.shiftKey) {
        e.preventDefault()
        void doSend()
        return
      }
    }

    if (e.key === 'ArrowUp' && !text.trim() && history.length > 0) {
      e.preventDefault()
      const nextIdx = Math.min(history.length - 1, historyIdx + 1)
      setHistoryIdx(nextIdx)
      setText(history[nextIdx])
    }
  }

  const pickNativeFiles = async () => {
    if (!window.councilDesktop?.pickFiles) return
    const paths = await window.councilDesktop.pickFiles()
    for (const p of paths || []) {
      const clean = p.trim()
      if (!clean) continue
      const label = clean.split(/[\\/]/).filter(Boolean).pop() || clean
      onAddAttachment({ path: clean, label })
    }
  }

  const handleAttachButton = async () => {
    if (window.councilDesktop?.pickFiles) {
      await pickNativeFiles()
      return
    }
    setShowAttachInput((v) => !v)
  }

  const confirmAttach = () => {
    const p = attachPath.trim()
    if (!p) return
    const label = p.split(/[\\/]/).filter(Boolean).pop() || p
    onAddAttachment({ path: p, label })
    setAttachPath('')
    setShowAttachInput(false)
  }

  const openMentionManually = () => {
    const el = textareaRef.current
    if (!el) return
    const caret = el.selectionStart ?? text.length
    const prefix = text.slice(0, caret)
    const needSpace = prefix.length > 0 && !/\s$/.test(prefix)
    const insert = needSpace ? ' @' : '@'
    const next = prefix + insert + text.slice(caret)
    const newCaret = caret + insert.length
    setText(next)
    setSlashQuery(null)
    setSlashStart(-1)
    setMentionStart(newCaret - 1)
    setMentionQuery('')
    requestAnimationFrame(() => {
      el.focus()
      el.setSelectionRange(newCaret, newCaret)
    })
  }

  const openSlashManually = () => {
    const el = textareaRef.current
    if (!el) return
    const caret = el.selectionStart ?? text.length
    const prefix = text.slice(0, caret)
    const needSpace = prefix.length > 0 && !/\s$/.test(prefix)
    const insert = needSpace ? ' /' : '/'
    const next = prefix + insert + text.slice(caret)
    const newCaret = caret + insert.length
    setText(next)
    setMentionQuery(null)
    setMentionStart(-1)
    setSlashStart(newCaret - 1)
    setSlashQuery('')
    requestAnimationFrame(() => {
      el.focus()
      el.setSelectionRange(newCaret, newCaret)
    })
  }

  const normalizedMode = normalizeRoutingMode(routingMode)

  const replyAuthor = useMemo(() => {
    if (!replyTo) return ''
    if (replyTo.role === 'user' || replyTo.role === 'human') return '你'
    const found = replyTo.member_id ? members.find((m) => m.id === replyTo.member_id) : undefined
    return replyTo.member_name || replyTo.author_name || found?.name || replyTo.member_id || '系统'
  }, [replyTo, members])

  const replySnippet = useMemo(() => {
    if (!replyTo) return ''
    const clean = (replyTo.text || '').replace(/\s+/g, ' ').trim()
    return clean.length > 68 ? `${clean.slice(0, 68)}…` : clean || '（无文本）'
  }, [replyTo])

  const placeholderText =
    sendKey === 'ctrl_enter'
      ? '输入消息，Ctrl+Enter 发送，Enter 换行，@ 点名成员，/ 快捷指令...'
      : '输入消息，Enter 发送，Shift+Enter 换行，@ 点名成员，/ 快捷指令...'

  const activeListboxId = mentionComboboxOpen
    ? mentionListboxId
    : slashComboboxOpen
      ? slashListboxId
      : undefined
  const activeDescendantId = mentionComboboxOpen
    ? `${mentionListboxId}-opt-${activeOptionIdx}`
    : slashComboboxOpen
      ? `${slashListboxId}-opt-${activeSlashIdx}`
      : undefined

  return (
    <div
      className="shrink-0 bg-[var(--bg-app)]"
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {pingBar}
      <div className="mx-auto px-5 pb-3 pt-1" style={{ maxWidth: 'var(--chat-max-w)' }}>
        <div className="relative">
          {/* Drag & Drop overlay */}
          {dragActive && (
            <div
              className="pointer-events-none absolute inset-0 z-40 rounded-2xl border-2 border-dashed flex items-center justify-center text-[13px] font-medium"
              style={{
                borderColor: 'var(--ink)',
                background: 'var(--bg-glass)',
                color: 'var(--text-primary)',
              }}
            >
              松开以添加附件
            </div>
          )}

          {/* Mention Combobox Popup */}
          {mentionComboboxOpen && (
            <ul
              id={mentionListboxId}
              role="listbox"
              aria-label="提及群成员"
              className="absolute bottom-full left-0 mb-2 w-[320px] max-h-[260px] overflow-y-auto scroller rounded-xl border p-1.5 z-30"
              style={{
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-strong)',
                boxShadow: 'var(--shadow-md)',
              }}
            >
              {mentionOptions.map((opt, idx) => {
                const selected = idx === activeOptionIdx
                return (
                  <li
                    key={opt.id}
                    id={`${mentionListboxId}-opt-${idx}`}
                    role="option"
                    aria-selected={selected}
                    onMouseDown={(e) => {
                      e.preventDefault()
                      applyMention(opt)
                    }}
                    onMouseEnter={() => setActiveOptionIdx(idx)}
                    className="flex items-center gap-2.5 px-2.5 py-2 rounded-lg cursor-pointer transition-colors"
                    style={{
                      background: selected ? 'var(--bg-active)' : 'transparent',
                    }}
                  >
                    {opt.isAll ? (
                      <div
                        className="w-7 h-7 rounded-full flex items-center justify-center shrink-0 font-bold text-[12px]"
                        style={{
                          background: 'var(--ink)',
                          color: 'var(--ink-contrast)',
                        }}
                      >
                        @
                      </div>
                    ) : (
                      <AgentAvatar
                        name={opt.label}
                        color={opt.avatarColor}
                        driverId={opt.driverId}
                        model={opt.model}
                        size={28}
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <div
                        className="text-[13px] font-medium truncate"
                        style={{ color: 'var(--text-primary)' }}
                      >
                        {opt.handle ? (
                          <>
                            <span className="font-mono text-[var(--text-primary)]">
                              @{opt.handle}
                            </span>
                            <span className="mx-1 text-[var(--text-muted)]">·</span>
                            <span>{opt.label}</span>
                          </>
                        ) : (
                          opt.label
                        )}
                      </div>
                      <div className="text-[11px] truncate font-mono text-[var(--text-muted)]">
                        {opt.sublabel}
                      </div>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}

          {/* Slash Command Combobox Popup */}
          {slashComboboxOpen && (
            <ul
              id={slashListboxId}
              role="listbox"
              aria-label="快捷指令与模板"
              className="absolute bottom-full left-0 mb-2 w-[360px] max-w-full max-h-[280px] overflow-y-auto scroller rounded-xl border p-1.5 z-30"
              style={{
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-strong)',
                boxShadow: 'var(--shadow-md)',
              }}
            >
              {slashOptions.map((opt, idx) => {
                const selected = idx === activeSlashIdx
                return (
                  <li
                    key={opt.key}
                    id={`${slashListboxId}-opt-${idx}`}
                    role="option"
                    aria-selected={selected}
                    onMouseDown={(e) => {
                      e.preventDefault()
                      applySlash(opt)
                    }}
                    onMouseEnter={() => setActiveSlashIdx(idx)}
                    className="flex items-start gap-2.5 px-2.5 py-2 rounded-lg cursor-pointer transition-colors"
                    style={{
                      background: selected ? 'var(--bg-active)' : 'transparent',
                    }}
                  >
                    <span
                      className="mt-0.5 px-1.5 py-0.5 rounded-md font-mono text-[11px] font-medium shrink-0 border"
                      style={{
                        background: selected ? 'var(--bg-surface)' : 'var(--bg-elevated)',
                        borderColor: 'var(--border-subtle)',
                        color: 'var(--text-primary)',
                      }}
                    >
                      {opt.command}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <span
                          className="text-[12.5px] font-medium truncate"
                          style={{ color: 'var(--text-primary)' }}
                        >
                          {opt.label}
                        </span>
                        {opt.isCustom && (
                          <span className="text-[10px] px-1.5 py-0 rounded bg-[var(--bg-elevated)] text-[var(--text-muted)] shrink-0">
                            模板
                          </span>
                        )}
                      </div>
                      <div className="text-[11px] truncate text-[var(--text-muted)]">
                        {opt.description}
                      </div>
                    </div>
                  </li>
                )
              })}
            </ul>
          )}

          {/* Replying-to preview bar */}
          {replyTo && (
            <div
              className="flex items-center gap-2 mb-2 px-3 py-1.5 rounded-xl border text-[12px]"
              style={{
                background: 'var(--bg-elevated)',
                borderColor: 'var(--border-subtle)',
                color: 'var(--text-secondary)',
              }}
            >
              <Reply size={13} className="shrink-0 text-[var(--text-muted)]" />
              <div className="min-w-0 flex-1 truncate">
                <span className="font-medium text-[var(--text-primary)]">
                  正在回复 @{replyAuthor}：
                </span>
                <span>{replySnippet}</span>
              </div>
              <button
                type="button"
                aria-label="取消回复"
                onClick={onCancelReply}
                className="p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer shrink-0"
              >
                <X size={13} />
              </button>
            </div>
          )}

          {/* Pending attachments, uploading indicator & inline Diff comment chips */}
          {(attachments.length > 0 || uploadingCount > 0 || lineComments.length > 0) && (
            <div className="flex flex-wrap gap-1.5 mb-2">
              {attachments.map((att, idx) => {
                const thumbUrl = resolveAttachmentImageUrl(roomId, att)
                return (
                  <span
                    key={`att-${att.id || att.path}-${idx}`}
                    className={`inline-flex items-center gap-1.5 pr-1 py-1 rounded-lg border text-[11.5px] ${
                      thumbUrl ? 'pl-1' : 'pl-2.5'
                    }`}
                    style={{
                      background: 'var(--bg-elevated)',
                      borderColor: 'var(--border-strong)',
                      color: 'var(--text-primary)',
                    }}
                  >
                    {thumbUrl ? (
                      <img
                        src={thumbUrl}
                        alt={att.label || '图片预览'}
                        className="w-7 h-7 rounded object-cover border shrink-0"
                        style={{ borderColor: 'var(--border-subtle)' }}
                      />
                    ) : (
                      <Paperclip size={11} style={{ color: 'var(--text-muted)' }} />
                    )}
                    <span className="font-mono max-w-[200px] truncate" title={att.path || att.label}>
                      {att.label}
                    </span>
                    <button
                      type="button"
                      aria-label="移除附件"
                      onClick={() => onRemoveAttachment(idx)}
                      className="p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                    >
                      <X size={11} />
                    </button>
                  </span>
                )
              })}

              {uploadingCount > 0 && (
                <span
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11.5px]"
                  style={{
                    background: 'var(--bg-elevated)',
                    borderColor: 'var(--border-subtle)',
                    color: 'var(--text-secondary)',
                  }}
                >
                  <Loader2 size={12} className="animate-spin" />
                  <span>正在上传图片{uploadingCount > 1 ? ` (${uploadingCount})` : ''}...</span>
                </span>
              )}

              {lineComments.map((lc, idx) => (
                <span
                  key={`lc-${idx}`}
                  className="inline-flex items-center gap-1.5 pl-2.5 pr-1 py-1 rounded-lg border text-[11.5px]"
                  style={{
                    background: 'var(--blue-soft)',
                    borderColor: 'var(--blue)',
                    color: 'var(--text-primary)',
                  }}
                >
                  <MessageSquareQuote size={11} style={{ color: 'var(--blue)' }} />
                  <code className="font-mono text-[11px]">
                    {lc.file}:{lc.start_line}
                    {lc.end_line !== lc.start_line ? `-${lc.end_line}` : ''}
                  </code>
                  <span className="max-w-[180px] truncate">{lc.comment}</span>
                  <button
                    type="button"
                    aria-label="移除代码评论"
                    onClick={() => onRemoveLineComment(idx)}
                    className="p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                  >
                    <X size={11} />
                  </button>
                </span>
              ))}
            </div>
          )}

          {/* Inline Attachment Path Picker */}
          {showAttachInput && (
            <div
              className="flex items-center gap-2 mb-2 p-2 rounded-xl border"
              style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
            >
              <input
                value={attachPath}
                onChange={(e) => setAttachPath(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') confirmAttach()
                  if (e.key === 'Escape') setShowAttachInput(false)
                }}
                placeholder="输入文件相对或绝对路径，回车添加"
                autoFocus
                className="flex-1 px-2.5 py-1 rounded-lg border text-[12.5px] font-mono"
                style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
              />
              {window.councilDesktop?.pickFiles && (
                <button
                  type="button"
                  onClick={() => void pickNativeFiles()}
                  className="council-btn-surface px-2.5 py-1 rounded-lg text-[12px] cursor-pointer"
                >
                  选择文件
                </button>
              )}
              {window.councilDesktop?.pickDirectory && (
                <button
                  type="button"
                  onClick={async () => {
                    const dir = await window.councilDesktop!.pickDirectory()
                    if (dir) setAttachPath(dir)
                  }}
                  className="council-btn-surface px-2.5 py-1 rounded-lg text-[12px] cursor-pointer"
                >
                  浏览目录
                </button>
              )}
              <button
                type="button"
                onClick={confirmAttach}
                className="council-btn-primary px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
              >
                添加
              </button>
            </div>
          )}

          {/* Main Input Box */}
          <div className="council-composer-box overflow-hidden">
            <textarea
              ref={textareaRef}
              role="combobox"
              aria-expanded={mentionComboboxOpen || slashComboboxOpen}
              aria-controls={activeListboxId}
              aria-autocomplete="list"
              aria-activedescendant={activeDescendantId}
              value={text}
              rows={1}
              onChange={(e) => {
                const v = e.target.value
                setText(v)
                detectTriggers(v, e.target.selectionStart ?? v.length)
              }}
              onClick={(e) => {
                const target = e.target as HTMLTextAreaElement
                detectTriggers(target.value, target.selectionStart ?? target.value.length)
              }}
              onPaste={handlePaste}
              onKeyDown={handleKeyDown}
              placeholder={placeholderText}
              className="w-full px-4 pt-2.5 pb-1 bg-transparent border-0 outline-none resize-none text-[14px] leading-[1.5] scroller"
              style={{ color: 'var(--text-primary)', maxHeight: 144 }}
            />

            <div className="flex items-center justify-between gap-2 px-3 pb-2 pt-1">
              <div className="flex items-center gap-1 min-w-0">
                <button
                  type="button"
                  onClick={() => void handleAttachButton()}
                  title={
                    window.councilDesktop?.pickFiles
                      ? '选择本地文件作为附件（也可拖拽或 Ctrl+V 粘贴图片）'
                      : '附加文件或路径（也可拖拽或 Ctrl+V 粘贴图片）'
                  }
                  className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-[13px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <Paperclip size={16} />
                  <span className="hidden sm:inline">附件</span>
                </button>
                {window.councilDesktop?.pickFiles && (
                  <button
                    type="button"
                    onClick={() => setShowAttachInput((v) => !v)}
                    title="手动输入文件或目录路径"
                    className="hidden sm:inline-flex items-center h-8 px-2.5 rounded-lg text-[12.5px] cursor-pointer text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                  >
                    路径
                  </button>
                )}
                <button
                  type="button"
                  onClick={openMentionManually}
                  title="点名群成员 (@)"
                  aria-label="点名群成员"
                  className="inline-flex items-center justify-center h-8 px-2.5 rounded-lg text-[13px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <AtSign size={16} />
                </button>
                <button
                  type="button"
                  onClick={openSlashManually}
                  title="快捷指令与模板 (/)"
                  aria-label="快捷指令与模板"
                  className="inline-flex items-center justify-center h-8 px-2.5 rounded-lg text-[13px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <Slash size={15.5} />
                </button>
                <button
                  type="button"
                  onClick={onQuickInvite}
                  title="快速拉人进群"
                  className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg text-[13px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
                >
                  <UserPlus size={16} />
                  <span className="hidden sm:inline">拉人</span>
                </button>

                {normalizedMode === 'board' && onChangePresenceDispatch && (
                  <div
                    role="group"
                    aria-label="留言板调度模式"
                    className="ml-1 inline-flex items-center bg-[var(--bg-elevated)] rounded-xl p-1 gap-1 shrink-0"
                  >
                    <button
                      type="button"
                      aria-pressed={presenceDispatch === 'lead'}
                      onClick={() => onChangePresenceDispatch('lead')}
                      className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-[12.5px] font-medium cursor-pointer transition-all ${
                        presenceDispatch === 'lead'
                          ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                          : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                      }`}
                      title="未 @ 指定成员时先由主管统筹分配"
                    >
                      <Crown size={13.5} />
                      <span>主管统筹</span>
                    </button>
                    <button
                      type="button"
                      aria-pressed={presenceDispatch === 'roundtable'}
                      onClick={() => onChangePresenceDispatch('roundtable')}
                      className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-[12.5px] font-medium cursor-pointer transition-all ${
                        presenceDispatch === 'roundtable'
                          ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                          : 'text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                      }`}
                      title="未 @ 指定成员时全员轮流圆桌讨论"
                    >
                      <Users size={13.5} />
                      <span>全员圆桌</span>
                    </button>
                  </div>
                )}
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {isRunning && (
                  <button
                    type="button"
                    onClick={onStop}
                    className="h-9 px-4 rounded-xl inline-flex items-center gap-1.5 text-[13.5px] font-semibold cursor-pointer transition-opacity hover:opacity-90"
                    style={{ background: 'var(--red)', color: '#fff' }}
                  >
                    <Square size={12} fill="currentColor" />
                    <span>停止</span>
                  </button>
                )}

                <button
                  type="button"
                  disabled={
                    sending ||
                    uploadingCount > 0 ||
                    (!text.trim() && attachments.length === 0 && lineComments.length === 0)
                  }
                  onClick={doSend}
                  className="council-btn-primary h-9 px-4 rounded-xl inline-flex items-center gap-1.5 text-[13.5px] font-semibold cursor-pointer disabled:opacity-40"
                >
                  <ArrowUp size={15.5} />
                  <span>{sending ? '发送中' : '发送'}</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
