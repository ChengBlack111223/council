import { useCallback, useEffect, useRef, useState } from 'react'
import {
  ArrowLeftRight,
  CheckCheck,
  ClipboardCopy,
  Copy,
  Download,
  FolderOpen,
  GitBranchPlus,
  MessageSquarePlus,
  PanelLeftOpen,
  Pencil,
  Pin,
  PinOff,
  Reply,
  RotateCcw,
  Scale,
  Settings,
  Square,
  Trash2,
  UserPlus,
  Users,
} from 'lucide-react'
import { api, bumpIconEpoch, openEventStream, type SseEventType } from './api'
import {
  getStoredThemePreference,
  setThemePreference,
  subscribeThemeStorage,
  toggleThemeQuick,
} from './theme'
import {
  applyUiPreferences,
  getStoredUiPreferences,
  normalizeUiPreferences,
} from './uiPrefs'
import {
  normalizeRoutingMode,
  type ActiveTurn,
  type AppSettings,
  type AttachmentChip,
  type ChatMessage,
  type CheckpointItem,
  type ConnectionState,
  type HandoffStep,
  type LineComment,
  type MemberCreateInput,
  type PresenceDispatch,
  type ProviderSpec,
  type RoomDetail,
  type RoomMember,
  type RoomSummary,
  type RoutingMode,
  type TeamTemplate,
  type ThemePreference,
  type TurnStep,
  type UiPreferences,
  type WorktreeConflict,
} from './types'
import { Sidebar } from './components/Sidebar'
import { ChatHeader } from './components/ChatHeader'
import { MessageTimeline } from './components/MessageTimeline'
import { Composer } from './components/Composer'
import { PingBar } from './components/board/PingBar'
import { SwarmDock } from './components/board/SwarmDock'
import { QuestionDock } from './components/board/QuestionDock'
import { DirectorSplitPane } from './components/board/DirectorSplitPane'
import { RightDrawer, type DrawerTabId } from './components/RightDrawer'
import { NewRoomModal } from './components/modals/NewRoomModal'
import { SettingsModal } from './components/modals/SettingsModal'
import { InviteMemberModal } from './components/modals/InviteMemberModal'
import { ChallengeModal } from './components/modals/ChallengeModal'
import { JudgeModal } from './components/modals/JudgeModal'
import { ExportModal } from './components/modals/ExportModal'
import { ConfirmModal } from './components/modals/ConfirmModal'
import { Modal } from './components/ui/Modal'
import { BrandMark } from './components/ui/BrandMark'
import { ContextMenu, type ContextMenuEntry } from './components/ui/ContextMenu'
import { ToastStack, type ToastItem } from './components/ui/Toast'

interface ContextMenuState {
  open: boolean
  nonce: number
  x?: number
  y?: number
  anchorRect?: DOMRect | null
  returnFocusTo?: HTMLElement | null
  room: RoomSummary | null
  message?: ChatMessage
  selectedText?: string
}

export default function App() {
  const [themePref, setThemePref] = useState<ThemePreference>(() => getStoredThemePreference())
  const [uiPrefs, setUiPrefs] = useState<UiPreferences>(() => getStoredUiPreferences())
  const [connectionState, setConnectionState] = useState<ConnectionState>('reconnecting')

  const [providers, setProviders] = useState<ProviderSpec[]>([])
  const [templates, setTemplates] = useState<TeamTemplate[]>([])
  const [settings, setSettings] = useState<AppSettings | null>(null)
  const [rooms, setRooms] = useState<RoomSummary[]>([])
  const [activeRoomId, setActiveRoomId] = useState<string | null>(null)
  const [detail, setDetail] = useState<RoomDetail | null>(null)
  const [loadingRoom, setLoadingRoom] = useState(false)

  // Layout state
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [drawerOpen, setDrawerOpen] = useState(true)
  const [drawerTab, setDrawerTab] = useState<DrawerTabId>('members')
  const [activeChannel, setActiveChannel] = useState('all')
  const [inspectingMemberId, setInspectingMemberId] = useState<string | null>(null)
  const [splitView, setSplitView] = useState(false)
  const [questionsShown, setQuestionsShown] = useState(true)

  // Composer pending chips & thread reply / jump target
  const [attachments, setAttachments] = useState<AttachmentChip[]>([])
  const [lineComments, setLineComments] = useState<LineComment[]>([])
  const [replyTo, setReplyTo] = useState<ChatMessage | null>(null)
  const [jumpTarget, setJumpTarget] = useState<{ seq: number; nonce: number } | null>(null)
  const [searchOpen, setSearchOpen] = useState(false)
  const [diffScopeRequest, setDiffScopeRequest] = useState<{ scope: string; nonce: number } | null>(null)
  const [composerPrefill, setComposerPrefill] = useState<{ text: string; nonce: number } | null>(null)

  // Auxiliary room data
  const [checkpoints, setCheckpoints] = useState<CheckpointItem[]>([])
  const [affectedHandoffs, setAffectedHandoffs] = useState<Array<number | HandoffStep>>([])
  const [diffRefreshKey, setDiffRefreshKey] = useState(0)
  const [changedFilesCount, setChangedFilesCount] = useState(0)
  const [checkingBlockers, setCheckingBlockers] = useState(false)

  // Modals
  const [newRoomOpen, setNewRoomOpen] = useState(false)
  const [newRoomWorkspace, setNewRoomWorkspace] = useState<string | undefined>(undefined)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [inviteOpen, setInviteOpen] = useState(false)
  const [challengeTarget, setChallengeTarget] = useState<ChatMessage | null>(null)
  const [judgeOpen, setJudgeOpen] = useState(false)
  const [judgePromptSeq, setJudgePromptSeq] = useState<number | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const [deleteRoomTarget, setDeleteRoomTarget] = useState<RoomSummary | null>(null)
  const [kickMemberTarget, setKickMemberTarget] = useState<RoomMember | null>(null)
  const [restoreCpTarget, setRestoreCpTarget] = useState<CheckpointItem | null>(null)
  const [bindPathOpen, setBindPathOpen] = useState(false)
  const [bindPathDraft, setBindPathDraft] = useState('')
  const [renameRoomTarget, setRenameRoomTarget] = useState<RoomSummary | null>(null)
  const [renameDraft, setRenameDraft] = useState('')
  const [renaming, setRenaming] = useState(false)
  const [contextMenu, setContextMenu] = useState<ContextMenuState>({
    open: false,
    nonce: 0,
    room: null,
  })

  // Toasts
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const pushToast = useCallback((kind: ToastItem['kind'], text: string) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`
    setToasts((prev) => [...prev.slice(-3), { id, kind, text }])
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 3800)
  }, [])

  const activeRoomIdRef = useRef<string | null>(null)
  activeRoomIdRef.current = activeRoomId
  const settingsRef = useRef<AppSettings | null>(settings)
  useEffect(() => {
    settingsRef.current = settings
  }, [settings])
  const lastEventIdRef = useRef<number>(0)
  const seenOperatorQIdsRef = useRef<Set<string>>(new Set())

  // Desktop notification click -> focus room (and optionally jump to message seq)
  useEffect(() => {
    const unsub = window.councilDesktop?.onFocusRoom?.((payload) => {
      if (payload?.roomId) setActiveRoomId(payload.roomId)
      if (typeof payload?.seq === 'number' && payload.seq > 0) {
        setJumpTarget({ seq: payload.seq, nonce: Date.now() })
      }
    })
    return () => {
      if (typeof unsub === 'function') unsub()
    }
  }, [])

  // Theme storage sync & UI preferences hydration
  useEffect(() => subscribeThemeStorage(setThemePref), [])
  useEffect(() => {
    applyUiPreferences(uiPrefs)
  }, [uiPrefs])

  const handleChangeUiPrefs = useCallback((next: UiPreferences) => {
    const normalized = normalizeUiPreferences(next)
    setUiPrefs(normalized)
    applyUiPreferences(normalized)
  }, [])

  const handleToggleTheme = () => {
    setThemePref((prev) => toggleThemeQuick(prev))
  }

  const handleChangeTheme = useCallback((next: ThemePreference) => {
    setThemePreference(next)
    setThemePref(next)
  }, [])

  const openNewRoom = useCallback((workspace?: string) => {
    setNewRoomWorkspace(workspace)
    setNewRoomOpen(true)
  }, [])

  // Load settings
  const refreshSettings = useCallback(async () => {
    try {
      const res = await api.getSettings()
      if (res?.settings) {
        setSettings(res.settings)
        if (res.settings.ui_preferences) {
          const nextPrefs = normalizeUiPreferences(res.settings.ui_preferences)
          setUiPrefs(nextPrefs)
          applyUiPreferences(nextPrefs)
        }
      }
    } catch {
      // ignore if settings endpoint is unavailable during early startup
    }
  }, [])

  // Load team templates
  const refreshTemplates = useCallback(async () => {
    try {
      const res = await api.listTemplates()
      if (Array.isArray(res?.templates)) {
        setTemplates(res.templates)
      }
    } catch {
      // ignore if templates endpoint is unavailable during early startup
    }
  }, [])

  // Load providers catalog
  const refreshCatalog = useCallback(
    async (refresh = false) => {
      try {
        const provRes = await api.listProviders(refresh)
        setProviders(provRes.providers || [])
        if (refresh) {
          bumpIconEpoch()
        }
      } catch (err) {
        pushToast('error', err instanceof Error ? err.message : '加载 Agent 库失败')
      }
    },
    [pushToast],
  )

  const refreshRooms = useCallback(async () => {
    try {
      const res = await api.listRooms()
      const list = res.rooms || []
      setRooms(list)
      setConnectionState('connected')
      if (!activeRoomIdRef.current && list.length > 0) {
        setActiveRoomId(list[0].id)
      }
      return list
    } catch {
      setConnectionState('offline')
      return []
    }
  }, [])

  const refreshCheckpoints = useCallback(async (roomId: string) => {
    try {
      const res = await api.listCheckpoints(roomId)
      setCheckpoints(res.checkpoints || [])
    } catch {
      // ignore if workspace is not git
      setCheckpoints([])
    }
  }, [])

  const loadRoomDetail = useCallback(
    async (roomId: string, opts?: { silent?: boolean }) => {
      if (!opts?.silent) setLoadingRoom(true)
      try {
        const res = await api.getRoom(roomId)
        if (activeRoomIdRef.current !== roomId) return
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return res
          const localByMember = new Map<string, ActiveTurn>()
          for (const t of prev.active_turns || []) {
            localByMember.set(t.member_id, t)
          }
          const mergedTurns = (res.active_turns || []).map((incoming) => {
            const local = localByMember.get(incoming.member_id)
            if (!local) return incoming
            if (incoming.turn_id && local.turn_id && incoming.turn_id !== local.turn_id) {
              return incoming
            }
            const incText = incoming.text || ''
            const locText = local.text || ''
            const incThink = incoming.thinking || ''
            const locThink = local.thinking || ''
            const incSteps = incoming.steps || []
            const locSteps = local.steps || []
            return {
              ...local,
              ...incoming,
              text: incText.length >= locText.length ? incText : locText,
              thinking: incThink.length >= locThink.length ? incThink : locThink,
              steps: incSteps.length >= locSteps.length ? incSteps : locSteps,
              usage: incoming.usage || local.usage ? { ...(local.usage || {}), ...(incoming.usage || {}) } : undefined,
            }
          })
          return { ...res, active_turns: mergedTurns }
        })
        if (res.checkpoints) {
          setCheckpoints(res.checkpoints)
        } else if (res.room.has_workspace) {
          void refreshCheckpoints(roomId)
        } else {
          setCheckpoints([])
        }
      } catch (err) {
        if (!opts?.silent) {
          pushToast('error', err instanceof Error ? err.message : '加载群聊详情失败')
        }
      } finally {
        if (!opts?.silent) setLoadingRoom(false)
      }
    },
    [pushToast, refreshCheckpoints],
  )

  // Initial boot
  useEffect(() => {
    let cancelled = false
    const boot = async () => {
      try {
        await api.health()
        if (cancelled) return
        setConnectionState('connected')
        await Promise.all([refreshCatalog(), refreshRooms(), refreshSettings(), refreshTemplates()])
      } catch {
        if (!cancelled) setConnectionState('offline')
      }
    }
    void boot()
    return () => {
      cancelled = true
    }
  }, [refreshCatalog, refreshRooms, refreshSettings, refreshTemplates])

  // Keyboard shortcuts
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey
      const key = e.key.toLowerCase()
      if (mod && key === 'k') {
        e.preventDefault()
        openNewRoom()
      } else if (mod && key === 'b') {
        e.preventDefault()
        setSidebarOpen((v) => !v)
      } else if (mod && key === 'f' && activeRoomIdRef.current) {
        e.preventDefault()
        setSearchOpen(true)
      } else if (mod && e.key === ',') {
        e.preventDefault()
        setSettingsOpen(true)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [openNewRoom])

  // When active room changes
  useEffect(() => {
    setAttachments([])
    setLineComments([])
    setReplyTo(null)
    setJumpTarget(null)
    setSearchOpen(false)
    setDiffScopeRequest(null)
    setComposerPrefill(null)
    setJudgeOpen(false)
    setJudgePromptSeq(null)
    setExportOpen(false)
    setInspectingMemberId(null)
    setAffectedHandoffs([])
    setChangedFilesCount(0)
    setActiveChannel('all')
    setQuestionsShown(true)
    seenOperatorQIdsRef.current = new Set()
    lastEventIdRef.current = 0
    if (!activeRoomId) {
      setDetail(null)
      setCheckpoints([])
      return
    }
    void loadRoomDetail(activeRoomId)
  }, [activeRoomId, loadRoomDetail])

  // Auto-open QuestionDock whenever a new operator question appears
  useEffect(() => {
    if (!detail?.questions || detail.questions.length === 0) return
    let hasNew = false
    for (const q of detail.questions) {
      if (
        q.status === 'open' &&
        q.audience === 'operator' &&
        !seenOperatorQIdsRef.current.has(q.id)
      ) {
        seenOperatorQIdsRef.current.add(q.id)
        hasNew = true
      }
    }
    if (hasNew) {
      setQuestionsShown(true)
    }
  }, [detail?.questions])

  // Track cumulative changed files count for header badge when workspace is bound
  useEffect(() => {
    if (!activeRoomId || !detail?.room.has_workspace) {
      setChangedFilesCount(0)
      return
    }
    let cancelled = false
    api
      .getDiff(activeRoomId, 'cumulative')
      .then((res) => {
        if (!cancelled) setChangedFilesCount(res.files?.length || 0)
      })
      .catch(() => {
        if (!cancelled) setChangedFilesCount(0)
      })
    return () => {
      cancelled = true
    }
  }, [activeRoomId, detail?.room.has_workspace, detail?.room.workspace, diffRefreshKey])

  // Global SSE stream (room=*) for sidebar live badges & provider updates
  useEffect(() => {
    const es = openEventStream(
      '*',
      0,
      (type, data) => {
        if (type === 'provider_updated') {
          void refreshCatalog()
          return
        }
        if (
          type === 'room_updated' ||
          type === 'member_joined' ||
          type === 'member_kicked' ||
          type === 'turn_started' ||
          type === 'turn_completed' ||
          type === 'turn_failed' ||
          type === 'turn_cancelled' ||
          type === 'approval_required' ||
          type === 'message_created' ||
          type === 'board_signal' ||
          type === 'worktree_conflict' ||
          type === 'unattended_updated' ||
          type === 'question_updated' ||
          type === 'scorecard_created'
        ) {
          void refreshRooms()
          const prefs = settingsRef.current?.desktop_notifications
          if (document.hidden && window.councilDesktop?.notify && (prefs?.enabled ?? true)) {
            const roomId = typeof data.room_id === 'string' ? data.room_id : undefined
            const seq =
              typeof data.seq === 'number'
                ? data.seq
                : typeof (data.message as { seq?: number } | undefined)?.seq === 'number'
                  ? (data.message as { seq?: number }).seq ?? null
                  : null
            const meta = { roomId, seq }
            const title = String(data.room_title || 'Council 群聊')

            if (type === 'approval_required') {
              void window.councilDesktop.notify(`${title} 等待批准`, '请审阅执行计划与交接步骤', meta)
            } else if (type === 'question_updated' && (prefs?.questions ?? true)) {
              const q = (data.question && typeof data.question === 'object'
                ? data.question
                : data) as { status?: string; audience?: string; title?: string; body?: string }
              if (q.status === 'open' && q.audience === 'operator') {
                const summary = q.title || q.body || ''
                void window.councilDesktop.notify(
                  `${title} 有待确认问题`,
                  summary ? String(summary).slice(0, 120) : '请前往群聊回答',
                  meta,
                )
              }
            } else if (
              type === 'board_signal' &&
              data.signal === 'health' &&
              (prefs?.health ?? true)
            ) {
              const msgObj =
                data.message && typeof data.message === 'object'
                  ? (data.message as { signal_summary?: string; text?: string })
                  : undefined
              const summary =
                (typeof data.signal_summary === 'string' && data.signal_summary) ||
                (typeof msgObj?.signal_summary === 'string' && msgObj.signal_summary) ||
                (typeof data.text === 'string' && data.text) ||
                (typeof msgObj?.text === 'string' && msgObj.text) ||
                '有成员出现异常或进入冷却，请前往群聊查看'
              void window.councilDesktop.notify(
                `${title} 成员健康告警`,
                String(summary).slice(0, 120),
                meta,
              )
            } else if (type === 'worktree_conflict' && (prefs?.conflicts ?? true)) {
              const conflictObj = (
                data.conflict && typeof data.conflict === 'object' ? data.conflict : data
              ) as { step_index?: number; message?: string; detail?: string }
              const summary =
                conflictObj.message ||
                conflictObj.detail ||
                (typeof conflictObj.step_index === 'number'
                  ? `Step ${conflictObj.step_index} 分支合并出现冲突，请前往处理`
                  : '分支合并出现冲突，请前往群聊处理')
              void window.councilDesktop.notify(
                `${title} 工作树合并冲突`,
                String(summary).slice(0, 120),
                meta,
              )
            } else if (type === 'scorecard_created' && (prefs?.unattended_done ?? true)) {
              void window.councilDesktop.notify(
                `${title} 已完成验收`,
                '已生成最终验收成绩单',
                meta,
              )
            }
          }
        }
      },
      (status) => {
        setConnectionState(status === 'open' ? 'connected' : 'reconnecting')
      },
    )
    return () => es.close()
  }, [refreshRooms, refreshCatalog])

  // Active room SSE stream
  useEffect(() => {
    if (!activeRoomId) return
    const roomId = activeRoomId

    const handleRoomEvent = (
      type: SseEventType,
      data: Record<string, unknown>,
      eventId?: string,
    ) => {
      if (eventId) {
        const parsed = parseInt(eventId, 10)
        if (!Number.isNaN(parsed)) lastEventIdRef.current = parsed
      }

      if (type === 'connected') {
        setConnectionState('connected')
        return
      }

      if (type === 'diff_updated') {
        setDiffRefreshKey((k) => k + 1)
        return
      }

      if (type === 'checkpoint_created') {
        void refreshCheckpoints(roomId)
        return
      }

      if (type === 'member_joined' || type === 'member_updated' || type === 'member_kicked') {
        void loadRoomDetail(roomId, { silent: true })
        return
      }

      if (type === 'room_updated' || type === 'approval_required') {
        void loadRoomDetail(roomId, { silent: true })
        return
      }

      if (type === 'board_signal') {
        void loadRoomDetail(roomId, { silent: true })
        void refreshRooms()
        return
      }

      if (type === 'unattended_updated') {
        void loadRoomDetail(roomId, { silent: true })
        void refreshRooms()
        return
      }

      if (type === 'question_updated') {
        const q = (data.question && typeof data.question === 'object'
          ? data.question
          : data) as { id?: string; status?: string; audience?: string }
        if (q.status === 'open' && q.audience === 'operator') {
          if (q.id) seenOperatorQIdsRef.current.add(q.id)
          setQuestionsShown(true)
        }
        void loadRoomDetail(roomId, { silent: true })
        void refreshRooms()
        return
      }

      if (type === 'scorecard_created') {
        void loadRoomDetail(roomId, { silent: true })
        void refreshRooms()
        void refreshCheckpoints(roomId)
        pushToast('success', '已生成最终验收成绩单')
        return
      }

      if (type === 'member_status_updated') {
        const memberId = String(data.member_id || (data.member as { id?: string } | undefined)?.id || '')
        if (!memberId) {
          void loadRoomDetail(roomId, { silent: true })
          return
        }
        const rawMember = (data.member && typeof data.member === 'object'
          ? (data.member as Partial<RoomMember>)
          : data) as Partial<RoomMember>
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          const exists = prev.members.some((m) => m.id === memberId)
          if (!exists) return prev
          const nextMembers = prev.members.map((m) => {
            if (m.id !== memberId) return m
            return {
              ...m,
              ...(rawMember.status_line !== undefined ? { status_line: rawMember.status_line } : {}),
              ...(rawMember.health_state !== undefined ? { health_state: rawMember.health_state } : {}),
              ...(rawMember.cooldown_until !== undefined ? { cooldown_until: rawMember.cooldown_until } : {}),
              ...(rawMember.consecutive_failures !== undefined
                ? { consecutive_failures: rawMember.consecutive_failures }
                : {}),
              ...(rawMember.last_error_kind !== undefined
                ? { last_error_kind: rawMember.last_error_kind }
                : {}),
              ...(rawMember.pending_model_switch !== undefined
                ? { pending_model_switch: rawMember.pending_model_switch }
                : {}),
              ...(rawMember.last_read_seq !== undefined ? { last_read_seq: rawMember.last_read_seq } : {}),
              ...(rawMember.last_woken_seq !== undefined ? { last_woken_seq: rawMember.last_woken_seq } : {}),
              ...(rawMember.worktree_branch !== undefined ? { worktree_branch: rawMember.worktree_branch } : {}),
              ...(rawMember.status !== undefined ? { status: rawMember.status } : {}),
            }
          })
          return { ...prev, members: nextMembers }
        })
        return
      }

      if (type === 'message_created') {
        const msg = (data.message || data) as ChatMessage
        if (!msg || typeof msg !== 'object') {
          void loadRoomDetail(roomId, { silent: true })
          return
        }
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          const exists = prev.messages.some(
            (m) => (msg.seq > 0 && m.seq === msg.seq) || (msg.id && m.id === msg.id),
          )
          const nextMessages = exists
            ? prev.messages.map((m) =>
                (msg.seq > 0 && m.seq === msg.seq) || (msg.id && m.id === msg.id) ? msg : m,
              )
            : [...prev.messages, msg]
          const nextTurns =
            msg.role === 'assistant' && msg.member_id
              ? prev.active_turns.filter((t) => t.member_id !== msg.member_id)
              : prev.active_turns
          return { ...prev, messages: nextMessages, active_turns: nextTurns }
        })
        return
      }

      if (type === 'turn_started') {
        const memberId = String(data.member_id || '')
        if (!memberId) return
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          const filtered = prev.active_turns.filter((t) => t.member_id !== memberId)
          const newTurn: ActiveTurn = {
            turn_id: data.turn_id ? String(data.turn_id) : undefined,
            member_id: memberId,
            channel: data.channel ? String(data.channel) : 'group',
            started_at: (data.started_at as string | number) ?? Date.now() / 1000,
            text: '',
            thinking: '',
            steps: [],
            status: 'running',
            seq: typeof data.seq === 'number' ? data.seq : undefined,
          }
          return { ...prev, active_turns: [...filtered, newTurn] }
        })
        return
      }

      if (type === 'turn_delta') {
        const memberId = String(data.member_id || '')
        const kind = String(data.kind || 'text')
        const rawDelta =
          typeof data.delta === 'string'
            ? data.delta
            : typeof data.text === 'string'
              ? data.text
              : ''
        const deltaText = kind === 'thinking' ? '' : rawDelta
        const deltaThinking =
          kind === 'thinking'
            ? rawDelta
            : typeof data.thinking === 'string'
              ? data.thinking
              : ''
        if (!memberId) return
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          let found = false
          const nextTurns = prev.active_turns.map((t) => {
            if (t.member_id !== memberId) return t
            found = true
            return {
              ...t,
              text: `${t.text || ''}${deltaText}`,
              thinking: deltaThinking ? `${t.thinking || ''}${deltaThinking}` : t.thinking,
            }
          })
          if (!found) {
            nextTurns.push({
              member_id: memberId,
              channel: data.channel ? String(data.channel) : 'group',
              text: deltaText,
              thinking: deltaThinking,
              steps: [],
              status: 'running',
              started_at: Date.now() / 1000,
            })
          }
          return { ...prev, active_turns: nextTurns }
        })
        return
      }

      if (type === 'turn_step') {
        const memberId = String(data.member_id || '')
        const step = (data.step || data) as TurnStep
        if (!memberId) return
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          const nextTurns = prev.active_turns.map((t) => {
            if (t.member_id !== memberId) return t
            const steps = [...(t.steps || [])]
            const hasId = step.id !== undefined && step.id !== null && String(step.id) !== ''
            const existingIdx = hasId
              ? steps.findIndex((s) => s.id !== undefined && s.id !== null && String(s.id) === String(step.id))
              : -1
            if (existingIdx >= 0) {
              steps[existingIdx] = { ...steps[existingIdx], ...step }
            } else {
              steps.push(step)
            }
            return { ...t, steps }
          })
          return { ...prev, active_turns: nextTurns }
        })
        return
      }

      if (type === 'turn_usage') {
        const memberId = String(data.member_id || '')
        const usage = (data.usage || data) as ActiveTurn['usage']
        if (!memberId) return
        setDetail((prev) => {
          if (!prev || prev.room.id !== roomId) return prev
          const nextTurns = prev.active_turns.map((t) =>
            t.member_id === memberId ? { ...t, usage: { ...(t.usage || {}), ...(usage || {}) } } : t,
          )
          return { ...prev, active_turns: nextTurns }
        })
        return
      }

      if (type === 'turn_completed' || type === 'turn_failed' || type === 'turn_cancelled') {
        const memberId = String(data.member_id || '')
        if (memberId) {
          setDetail((prev) => {
            if (!prev || prev.room.id !== roomId) return prev
            return { ...prev, active_turns: prev.active_turns.filter((t) => t.member_id !== memberId) }
          })
        }
        // Sync authoritative final message/usage/diff
        void loadRoomDetail(roomId, { silent: true })
        if (type === 'turn_completed') setDiffRefreshKey((k) => k + 1)
        if (type === 'turn_failed' && data.error) {
          pushToast('error', `成员回复失败：${String(data.error)}`)
        }
        return
      }

      if (type === 'worktree_progress') {
        void loadRoomDetail(roomId, { silent: true })
        return
      }

      if (type === 'worktree_conflict') {
        const conflict = (data.conflict || data) as WorktreeConflict
        if (conflict && typeof conflict.step_index === 'number') {
          setDetail((prev) => {
            if (!prev || prev.room.id !== roomId) return prev
            const list = [...(prev.worktree_conflicts || [])]
            const idx = list.findIndex((c) => c.step_index === conflict.step_index)
            if (idx >= 0) list[idx] = conflict
            else list.push(conflict)
            return { ...prev, worktree_conflicts: list }
          })
          pushToast('error', `Step ${conflict.step_index} 合并出现冲突，请处理`)
        }
      }
    }

    const es = openEventStream(roomId, lastEventIdRef.current, handleRoomEvent)
    return () => es.close()
  }, [activeRoomId, loadRoomDetail, pushToast, refreshCheckpoints])

  // Handlers
  const handleCreateRoom = async (payload: {
    title?: string
    task?: string
    workspace?: string | null
    use_worktree?: boolean
    routing_mode: RoutingMode
    presence_dispatch?: PresenceDispatch
    members: MemberCreateInput[]
  }) => {
    const res = await api.createRoom(payload)
    await Promise.all([refreshRooms(), refreshSettings()])
    setActiveRoomId(res.room.id)
    setDrawerOpen(true)
    setDrawerTab('members')
    pushToast('success', `已创建群聊「${res.room.title || res.room.name}」`)
  }

  const handleDeleteRoom = async () => {
    if (!deleteRoomTarget) return
    const target = deleteRoomTarget
    await api.deleteRoom(target.id)
    const remaining = await refreshRooms()
    if (activeRoomId === target.id) {
      setActiveRoomId(remaining[0]?.id || null)
    }
    pushToast('info', `已删除群聊「${target.title || target.name}」`)
  }

  const handleRenameRoom = async (title: string, targetRoomId?: string) => {
    const rid = targetRoomId || activeRoomId
    if (!rid) return
    await api.updateRoom(rid, { title })
    const tasks: Array<Promise<unknown>> = [refreshRooms()]
    if (rid === activeRoomId) {
      tasks.push(loadRoomDetail(rid, { silent: true }))
    }
    await Promise.all(tasks)
  }

  const handleOpenRenameModal = useCallback((room: RoomSummary) => {
    setRenameDraft(room.title || room.name || '')
    setRenameRoomTarget(room)
  }, [])

  const handleConfirmRename = async () => {
    if (!renameRoomTarget || renaming) return
    const trimmed = renameDraft.trim()
    if (!trimmed) return
    const target = renameRoomTarget
    setRenaming(true)
    try {
      await handleRenameRoom(trimmed, target.id)
      setRenameRoomTarget(null)
      pushToast('success', `已重命名为「${trimmed}」`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '重命名失败')
    } finally {
      setRenaming(false)
    }
  }

  const handleTogglePinRoom = async (room: RoomSummary) => {
    if (room.legacy) {
      pushToast('info', '历史只读房间不支持置顶')
      return
    }
    const wantPin = !room.pinned
    try {
      await api.updateRoom(room.id, { pinned: wantPin })
      const tasks: Array<Promise<unknown>> = [refreshRooms()]
      if (room.id === activeRoomId) {
        tasks.push(loadRoomDetail(room.id, { silent: true }))
      }
      await Promise.all(tasks)
      pushToast('info', wantPin ? `已置顶「${room.title || room.name}」` : '已取消置顶')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '更新置顶状态失败')
    }
  }

  const handleChangeRoutingMode = async (mode: RoutingMode, targetRoomId?: string) => {
    const rid = targetRoomId || activeRoomId
    if (!rid) return
    await api.updateRoom(rid, { routing_mode: mode })
    const tasks: Array<Promise<unknown>> = [refreshRooms()]
    if (rid === activeRoomId) {
      tasks.push(loadRoomDetail(rid, { silent: true }))
    }
    await Promise.all(tasks)
    pushToast('info', mode === 'compare' ? '已切换到平行对比模式' : '已切换到协作留言板模式')
  }

  const closeContextMenu = useCallback(() => {
    setContextMenu((prev) => (prev.open ? { ...prev, open: false } : prev))
  }, [])

  const openRoomContextMenu = useCallback(
    (
      room: RoomSummary,
      pos: { x: number; y: number } | { anchorEl: HTMLElement },
      ctx?: { message?: ChatMessage; selectedText?: string },
    ) => {
      if ('anchorEl' in pos) {
        const rect = pos.anchorEl.getBoundingClientRect()
        setContextMenu((prev) => ({
          open: true,
          nonce: prev.nonce + 1,
          x: undefined,
          y: undefined,
          anchorRect: rect,
          returnFocusTo: pos.anchorEl,
          room,
          message: ctx?.message,
          selectedText: ctx?.selectedText,
        }))
      } else {
        setContextMenu((prev) => ({
          open: true,
          nonce: prev.nonce + 1,
          x: pos.x,
          y: pos.y,
          anchorRect: null,
          returnFocusTo: null,
          room,
          message: ctx?.message,
          selectedText: ctx?.selectedText,
        }))
      }
    },
    [],
  )

  const handleChangePresenceDispatch = async (next: PresenceDispatch) => {
    if (!activeRoomId) return
    await api.updateRoom(activeRoomId, { presence_dispatch: next })
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('info', next === 'roundtable' ? '已切换为全员圆桌调度' : '已切换为主管统筹调度')
  }

  const handleMarkRead = async (seq: number) => {
    if (!activeRoomId || seq <= 0) return
    setDetail((prev) =>
      prev && prev.room.id === activeRoomId
        ? { ...prev, room: { ...prev.room, user_last_read_seq: seq } }
        : prev,
    )
    try {
      await api.markRoomRead(activeRoomId, seq)
      void refreshRooms()
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '标记已读失败')
    }
  }

  const handleCheckBlockers = async () => {
    if (!activeRoomId || checkingBlockers) return
    setCheckingBlockers(true)
    try {
      const res = await api.checkRoomBlockers(activeRoomId)
      await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
      if (!res.has_active_blockers) {
        pushToast(
          'success',
          res.recovered_members.length > 0
            ? `已恢复 ${res.recovered_members.join('、')}，所有阻塞/异常已解除`
            : '检测完成：未发现活跃阻塞或异常，已自动清除',
        )
      } else {
        pushToast(
          'info',
          `检测到 ${res.active_issues.length} 项仍存在的异常：${res.active_issues.slice(0, 2).join('；')}`,
        )
      }
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '检测阻塞/异常失败')
    } finally {
      setCheckingBlockers(false)
    }
  }

  const handleInspectMember = useCallback((member: RoomMember) => {
    setInspectingMemberId(member.id)
    setDrawerOpen(true)
    setDrawerTab('members')
  }, [])

  const handleContinueDiscussion = async (rounds = 1) => {
    if (!activeRoomId) return
    await api.continueDiscussion(activeRoomId, rounds)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('info', `已触发继续讨论 (+${rounds} 轮)`)
  }

  const handleControlUnattended = async (
    payload: Parameters<typeof api.controlUnattended>[1],
  ) => {
    if (!activeRoomId) return
    await api.controlUnattended(activeRoomId, payload)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    const action = (payload as { action?: string } | undefined)?.action
    const labels: Record<string, string> = {
      start: '已启动无人值守',
      extend: '已延长无人值守时间',
      pause: '已暂停无人值守',
      resume: '已恢复无人值守',
      stop: '已停止无人值守',
      checkin_now: '已唤醒主管立即巡检',
      pause_checkin: '已暂停定时巡检',
      resume_checkin: '已恢复定时巡检',
      set_checkin_interval: '已更新巡检间隔',
    }
    pushToast('info', (action && labels[action]) || '已更新无人值守状态')
  }

  const handleSendDirectorMessage = async (text: string) => {
    if (!activeRoomId || !text.trim()) return
    await api.sendDirectorMessage(activeRoomId, text.trim())
    await loadRoomDetail(activeRoomId, { silent: true })
  }

  const handleAnswerQuestion = async (
    qid: string,
    payload: Parameters<typeof api.answerQuestion>[2],
  ) => {
    if (!activeRoomId) return
    await api.answerQuestion(activeRoomId, qid, payload)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('success', `已回复问题 ${qid}`)
  }

  const handleDismissQuestion = async (qid: string) => {
    if (!activeRoomId) return
    await api.dismissQuestion(activeRoomId, qid)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
  }

  const handleMergeMember = async (memberId: string) => {
    if (!activeRoomId) return
    try {
      const res = await api.mergeMemberWorktree(activeRoomId, memberId)
      await Promise.all([
        loadRoomDetail(activeRoomId, { silent: true }),
        refreshCheckpoints(activeRoomId),
      ])
      setDiffRefreshKey((k) => k + 1)
      if (!res.ok || res.status === 'conflict' || Boolean(res.conflict)) {
        pushToast(
          'error',
          res.conflict?.message || '合入成员分支出现冲突，请在时间线卡片中处理',
        )
      } else {
        const resRec = res as unknown as { files_copied?: string[] }
        if (Array.isArray(resRec.files_copied)) {
          pushToast('success', `已将副本修改同步合入主目录（${resRec.files_copied.length} 个文件）`)
        } else {
          const shortSha = res.merged_commit ? ` (${res.merged_commit.slice(0, 7)})` : ''
          pushToast('success', `已打快照并合入主目录${shortSha}`)
        }
      }
    } catch (err) {
      await Promise.all([
        loadRoomDetail(activeRoomId, { silent: true }),
        refreshCheckpoints(activeRoomId),
      ])
      setDiffRefreshKey((k) => k + 1)
      pushToast(
        'error',
        err instanceof Error ? err.message : '合入成员分支失败（可能存在冲突）',
      )
    }
  }

  const handleBindWorkspace = async () => {
    if (!activeRoomId) return
    if (window.councilDesktop?.pickDirectory) {
      const dir = await window.councilDesktop.pickDirectory()
      if (!dir) return
      await api.updateRoom(activeRoomId, { workspace: dir })
      await Promise.all([
        loadRoomDetail(activeRoomId, { silent: true }),
        refreshRooms(),
        refreshSettings(),
      ])
      setDiffRefreshKey((k) => k + 1)
      pushToast('success', '已绑定本地工作区')
    } else {
      setBindPathDraft(detail?.room.workspace || '')
      setBindPathOpen(true)
    }
  }

  const handleConfirmBindPath = async () => {
    if (!activeRoomId || !bindPathDraft.trim()) return
    await api.updateRoom(activeRoomId, { workspace: bindPathDraft.trim() })
    setBindPathOpen(false)
    await Promise.all([
      loadRoomDetail(activeRoomId, { silent: true }),
      refreshRooms(),
      refreshSettings(),
    ])
    setDiffRefreshKey((k) => k + 1)
    pushToast('success', '已绑定本地工作区')
  }

  const handleInitRoomGit = async () => {
    if (!activeRoomId) return
    try {
      await api.initRoomGit(activeRoomId)
      await Promise.all([
        loadRoomDetail(activeRoomId, { silent: true }),
        refreshRooms(),
        refreshSettings(),
      ])
      setDiffRefreshKey((k) => k + 1)
      pushToast('success', '已初始化 Git 仓库')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '初始化 Git 失败')
    }
  }

  const handleSend = async (text: string, mentions: string[], replyToSeq?: number | null) => {
    if (!activeRoomId) return
    const payloadText =
      text.trim() ||
      (lineComments.length > 0
        ? `请查看以下 ${lineComments.length} 条代码行评论并处理。`
        : attachments.length > 0
          ? `请查看附加文件：${attachments.map((a) => a.label || a.path).join(', ')}`
          : '')
    if (!payloadText) return
    await api.sendMessage(activeRoomId, {
      text: payloadText,
      mentions,
      attachments: attachments.length > 0 ? attachments : undefined,
      line_comments: lineComments.length > 0 ? lineComments : undefined,
      channel: activeChannel !== 'all' ? activeChannel : undefined,
      reply_to_seq: replyToSeq ?? replyTo?.seq ?? null,
      trigger: true,
    })
    setAttachments([])
    setLineComments([])
    setReplyTo(null)
    void loadRoomDetail(activeRoomId, { silent: true })
  }

  const handleStop = async (memberId?: string) => {
    if (!activeRoomId) return
    await api.stopRoom(activeRoomId, memberId)
    pushToast('info', memberId ? '已请求停止该成员' : '已请求停止所有运行中任务')
  }

  const handleInviteMember = async (payload: MemberCreateInput) => {
    if (!activeRoomId) return
    await api.inviteMember(activeRoomId, payload)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('success', `已邀请 ${payload.name} 加入群聊`)
  }

  const handleUpdateMember = async (memberId: string, patch: Record<string, unknown>) => {
    if (!activeRoomId) return
    await api.updateMember(activeRoomId, memberId, patch)
    await loadRoomDetail(activeRoomId, { silent: true })
    pushToast('success', '成员配置已更新')
  }

  const handleSwitchMemberModel = async (
    memberId: string,
    payload: { driver_id?: string; model: string; effort?: string; interrupt?: boolean },
  ) => {
    if (!activeRoomId) return
    try {
      const res = await api.switchMemberModel(activeRoomId, memberId, payload)
      await loadRoomDetail(activeRoomId, { silent: true })
      pushToast(
        'success',
        res.deferred
          ? '已预约平滑切换模型，将在当前回合结束后自动生效'
          : '已平滑切换模型并注入上下文交接',
      )
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '切换模型失败')
      throw err
    }
  }

  const handleConfirmKick = async () => {
    if (!activeRoomId || !kickMemberTarget) return
    const target = kickMemberTarget
    const res = await api.kickMember(activeRoomId, target.id)
    if (res.affected_handoffs && res.affected_handoffs.length > 0) {
      setAffectedHandoffs(res.affected_handoffs)
      pushToast('error', `已移出 ${target.name}，有 ${res.affected_handoffs.length} 个交接步骤待重新指派`)
    } else {
      pushToast('info', `已将 ${target.name} 移出群聊`)
    }
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
  }

  const handleApprove = async (payload: {
    action: 'approve' | 'revise' | 'edit_handoffs'
    handoffs: HandoffStep[]
    plan_content: string
    message: string
    parallel_worktrees: boolean
  }) => {
    if (!activeRoomId) return
    await api.approve(activeRoomId, payload)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('success', payload.action === 'approve' ? '已批准方案，开始执行' : '已打回方案并通知成员修改')
  }

  const handleResolveWorktree = async (
    stepIndex: number,
    strategy: 'ours' | 'theirs' | 'abort' | 'continue_manual',
  ) => {
    if (!activeRoomId) return
    await api.resolveWorktree(activeRoomId, stepIndex, strategy)
    await loadRoomDetail(activeRoomId, { silent: true })
    setDiffRefreshKey((k) => k + 1)
    pushToast('info', `已对 Step ${stepIndex} 执行冲突策略：${strategy}`)
  }

  const handleDispatchFix = async (payload: { handoffs: HandoffStep[]; message?: string }) => {
    if (!activeRoomId) return
    await api.fix(activeRoomId, payload)
    await loadRoomDetail(activeRoomId, { silent: true })
    pushToast('success', '已派发定向修复交接')
  }

  const handleSubmitChallenge = async (payload: {
    message_seq: number
    concern?: string
    reviewer_driver_id?: string
    reviewer_model?: string
  }) => {
    if (!activeRoomId) return
    const res = await api.challenge(activeRoomId, payload)
    if (res?.message) {
      const msg = res.message
      setDetail((prev) => {
        if (!prev || prev.room.id !== activeRoomId) return prev
        const exists = prev.messages.some(
          (m) => (msg.seq > 0 && m.seq === msg.seq) || (msg.id && m.id === msg.id),
        )
        return {
          ...prev,
          messages: exists
            ? prev.messages.map((m) =>
                (msg.seq > 0 && m.seq === msg.seq) || (msg.id && m.id === msg.id) ? msg : m,
              )
            : [...prev.messages, msg],
        }
      })
    } else {
      void loadRoomDetail(activeRoomId, { silent: true })
    }
    pushToast('info', '已发起匿名盲审，结果将自动发回留言板')
  }

  const handleSavePlan = async (content: string) => {
    if (!activeRoomId) return
    await api.savePlan(activeRoomId, content)
    await loadRoomDetail(activeRoomId, { silent: true })
    pushToast('success', '已保存 COUNCIL_PLAN.md')
  }

  const handleCreateCheckpoint = async (message: string) => {
    if (!activeRoomId) return
    await api.createCheckpoint(activeRoomId, message || undefined)
    await refreshCheckpoints(activeRoomId)
    pushToast('success', '已创建隐藏 Git Ref 快照')
  }

  const handleConfirmRestore = async () => {
    if (!activeRoomId || !restoreCpTarget) return
    await api.restoreCheckpoint(activeRoomId, restoreCpTarget.id)
    await refreshCheckpoints(activeRoomId)
    setDiffRefreshKey((k) => k + 1)
    pushToast('success', '已回滚到快照（回滚前已自动创建安全备份）')
  }

  const handleAddLineComment = (lc: LineComment) => {
    setLineComments((prev) => [...prev, lc])
    pushToast('info', `已添加 ${lc.file}:${lc.start_line} 评论到输入框`)
  }

  const handleAddAttachment = (att: AttachmentChip) => {
    setAttachments((prev) => (prev.some((x) => x.path === att.path) ? prev : [...prev, att]))
    pushToast('info', `已附加 ${att.label}`)
  }

  const handleUploadImageAttachment = async (file: File): Promise<AttachmentChip | null> => {
    if (!activeRoomId) return null
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result || ''))
        reader.onerror = () => reject(new Error('读取图片失败'))
        reader.readAsDataURL(file)
      })
      const commaIdx = dataUrl.indexOf(',')
      const base64 = commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl
      const filename = file.name || `screenshot-${Date.now()}.png`
      const mimeType = file.type || 'image/png'
      const res = await api.uploadAttachment(activeRoomId, {
        filename,
        mime_type: mimeType,
        data_base64: base64,
      })
      if (res?.attachment) {
        pushToast('success', `已添加图片 ${res.attachment.label || filename}`)
        return res.attachment
      }
      return null
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '上传图片失败')
      return null
    }
  }

  const handleRetryMessage = async (msg: ChatMessage) => {
    if (!activeRoomId || !msg.seq || msg.seq <= 0) return
    try {
      await api.retryMessage(activeRoomId, msg.seq, { stop_running: true })
      await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
      pushToast('info', msg.role === 'user' || msg.role === 'human' ? '已重新发起此轮回复' : '正在重新生成回复')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '重试失败')
    }
  }

  const handleEditResendMessage = async (msg: ChatMessage, newText: string) => {
    if (!activeRoomId || !msg.seq || msg.seq <= 0 || !newText.trim()) return
    try {
      await api.editMessage(activeRoomId, msg.seq, {
        text: newText.trim(),
        stop_running: true,
      })
      await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
      pushToast('info', '已编辑并重新发送')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '编辑重发失败')
    }
  }

  const handleForkRoom = async (room: RoomSummary, upToSeq?: number | null) => {
    try {
      const label = upToSeq ? `${room.title || room.name} (分支 #${upToSeq})` : `${room.title || room.name} (分支)`
      const res = await api.forkRoom(room.id, {
        title: label,
        copy_messages: true,
        up_to_seq: upToSeq ?? null,
      })
      await refreshRooms()
      if (res?.room?.id) {
        setActiveRoomId(res.room.id)
      }
      pushToast('success', `已分叉创建新群聊「${res?.room?.title || label}」`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '分叉新群聊失败')
    }
  }

  const handleCloneRoster = async (room: RoomSummary) => {
    try {
      const label = `${room.title || room.name} (同班底)`
      const res = await api.forkRoom(room.id, {
        title: label,
        copy_messages: false,
      })
      await refreshRooms()
      if (res?.room?.id) {
        setActiveRoomId(res.room.id)
      }
      pushToast('success', `已用同班底创建新群聊「${res?.room?.title || label}」`)
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '克隆班底失败')
    }
  }

  const handleOpenJudge = (promptSeq?: number | null) => {
    setJudgePromptSeq(typeof promptSeq === 'number' && promptSeq > 0 ? promptSeq : null)
    setJudgeOpen(true)
  }

  const handleSubmitJudge = async (payload: {
    judge_member_id?: string
    prompt_seq?: number | null
    include_diffs: boolean
    save_to_memory: boolean
    focus?: string
  }) => {
    if (!activeRoomId) return
    await api.judgeRoom(activeRoomId, payload)
    await Promise.all([loadRoomDetail(activeRoomId, { silent: true }), refreshRooms()])
    pushToast('info', '已派发 AI 裁判进行总结与共识提炼')
  }

  const handleSaveJudgeToMemory = async (text: string) => {
    if (!activeRoomId || !detail?.room.has_workspace) {
      pushToast('info', '请先绑定本地工作区后再写入项目记忆')
      return
    }
    try {
      const existing = await api.getRoomMemory(activeRoomId)
      const stamp = new Date().toLocaleString('zh-CN', { hour12: false })
      const block = `## 共识结论 (${stamp})\n\n${text.trim()}\n`
      const nextContent = existing.content?.trim()
        ? `${existing.content.trimEnd()}\n\n${block}`
        : `# Project Memory\n\n${block}`
      await api.saveRoomMemory(activeRoomId, nextContent)
      pushToast('success', '已写入项目记忆 (.council/memory.md)')
    } catch (err) {
      pushToast('error', err instanceof Error ? err.message : '写入项目记忆失败')
    }
  }

  const handleOpenMemberDiff = (memberId: string) => {
    setDrawerOpen(true)
    setDrawerTab('diff')
    setDiffScopeRequest({ scope: `member:${memberId}`, nonce: Date.now() })
  }

  const handleFollowUpMember = (member: RoomMember, replyToMsg?: ChatMessage) => {
    const tag = member.handle ? `@${member.handle} ` : `@${member.name} `
    if (replyToMsg) {
      setReplyTo(replyToMsg)
    }
    setComposerPrefill({ text: tag, nonce: Date.now() })
  }

  const handleSlashAction = (action: 'consensus' | 'checkpoint' | 'export' | 'search') => {
    if (!activeRoomId) return
    if (action === 'consensus') {
      handleOpenJudge(null)
    } else if (action === 'export') {
      setExportOpen(true)
    } else if (action === 'search') {
      setSearchOpen(true)
    } else if (action === 'checkpoint') {
      void handleCreateCheckpoint(`手动快照 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`).catch(
        (err) => pushToast('error', err instanceof Error ? err.message : '创建快照失败'),
      )
    }
  }

  const activeTurnCount = detail?.active_turns?.length || 0
  const isBoardMode = detail ? normalizeRoutingMode(detail.room.routing_mode) === 'board' : false
  const openOperatorQuestions = (detail?.questions || []).filter(
    (q) => q.status === 'open' && q.audience === 'operator',
  )

  const latestMessageSeq =
    detail?.messages?.reduce((max, m) => (m.seq > max ? m.seq : max), 0) || 0

  const contextMenuEntries: ContextMenuEntry[] = (() => {
    const targetRoom = contextMenu.room
    if (!targetRoom) return []
    const entries: ContextMenuEntry[] = []
    const sel = (contextMenu.selectedText || '').trim()
    const msg = contextMenu.message
    const isTargetActive = Boolean(detail && detail.room.id === targetRoom.id)
    const isLegacy = Boolean(targetRoom.legacy)
    const targetMode = normalizeRoutingMode(targetRoom.routing_mode)

    if (sel) {
      entries.push({
        type: 'item',
        id: 'copy-selection',
        label: '复制选中内容',
        icon: Copy,
        onSelect: async () => {
          try {
            await navigator.clipboard.writeText(sel)
            pushToast('success', '已复制选中文本')
          } catch {
            pushToast('error', '复制失败')
          }
        },
      })
    }

    if (msg) {
      entries.push({
        type: 'item',
        id: 'copy-message',
        label: '复制整条消息',
        icon: Copy,
        onSelect: async () => {
          try {
            await navigator.clipboard.writeText(msg.text || '')
            pushToast('success', '已复制消息内容')
          } catch {
            pushToast('error', '复制失败')
          }
        },
      })
      if (msg.seq > 0 && isTargetActive) {
        entries.push({
          type: 'item',
          id: 'reply-message',
          label: '引用回复此条',
          icon: Reply,
          onSelect: () => {
            setReplyTo(msg)
          },
        })
      }
      if (msg.role === 'assistant' && msg.seq > 0 && isTargetActive) {
        entries.push({
          type: 'item',
          id: 'retry-message',
          label: '重新生成此回复',
          icon: RotateCcw,
          onSelect: () => {
            void handleRetryMessage(msg)
          },
        })
        entries.push({
          type: 'item',
          id: 'challenge-message',
          label: '盲审质疑此条',
          icon: Scale,
          onSelect: () => {
            setChallengeTarget(msg)
          },
        })
      }
      if (msg.seq > 0 && isTargetActive && !isLegacy) {
        entries.push({
          type: 'item',
          id: 'judge-round',
          label: '对此轮发起 AI 裁判',
          icon: Scale,
          onSelect: () => {
            const pSeq =
              msg.role === 'human' || msg.role === 'user'
                ? msg.seq
                : msg.reply_to_seq && msg.reply_to_seq > 0
                  ? msg.reply_to_seq
                  : null
            handleOpenJudge(pSeq)
          },
        })
        entries.push({
          type: 'item',
          id: 'fork-from-message',
          label: '从此处分叉新群聊',
          icon: GitBranchPlus,
          onSelect: () => {
            void handleForkRoom(targetRoom, msg.seq)
          },
        })
      }
    }

    if (entries.length > 0) {
      entries.push({ type: 'separator', id: 'sep-msg-room' })
    }

    entries.push({
      type: 'item',
      id: 'rename-room',
      label: '修改群名称',
      icon: Pencil,
      disabled: isLegacy,
      onSelect: () => handleOpenRenameModal(targetRoom),
    })

    entries.push({
      type: 'item',
      id: 'toggle-pin',
      label: targetRoom.pinned ? '取消置顶' : '置顶群聊',
      icon: targetRoom.pinned ? PinOff : Pin,
      disabled: isLegacy,
      onSelect: () => handleTogglePinRoom(targetRoom),
    })

    entries.push({
      type: 'item',
      id: 'switch-mode',
      label: targetMode === 'compare' ? '切换为协作留言板' : '切换为平行对比',
      icon: ArrowLeftRight,
      disabled: isLegacy,
      onSelect: () =>
        handleChangeRoutingMode(targetMode === 'compare' ? 'board' : 'compare', targetRoom.id),
    })

    if (!isLegacy) {
      entries.push({
        type: 'item',
        id: 'clone-roster',
        label: '用同班底开新群',
        icon: Users,
        onSelect: () => {
          void handleCloneRoster(targetRoom)
        },
      })
    }

    if (isTargetActive && !isLegacy) {
      entries.push({
        type: 'item',
        id: 'open-judge',
        label: 'AI 裁判 / 总结共识',
        icon: Scale,
        onSelect: () => handleOpenJudge(null),
      })
      entries.push({
        type: 'item',
        id: 'open-export',
        label: '导出 Markdown 复盘',
        icon: Download,
        onSelect: () => setExportOpen(true),
      })
      entries.push({
        type: 'item',
        id: 'invite-member',
        label: '邀请新成员进群',
        icon: UserPlus,
        onSelect: () => setInviteOpen(true),
      })
    }

    if (
      targetRoom.has_workspace &&
      targetRoom.workspace &&
      window.councilDesktop?.openPathInExplorer
    ) {
      const wsPath = targetRoom.workspace
      entries.push({
        type: 'item',
        id: 'open-workspace',
        label: '打开工作区文件夹',
        icon: FolderOpen,
        onSelect: () => window.councilDesktop?.openPathInExplorer(wsPath),
      })
    }

    if (targetRoom.workspace) {
      const wsPath = targetRoom.workspace
      entries.push({
        type: 'item',
        id: 'copy-workspace',
        label: '复制文件夹路径',
        icon: ClipboardCopy,
        onSelect: async () => {
          try {
            await navigator.clipboard.writeText(wsPath)
            pushToast('success', '已复制文件夹路径')
          } catch {
            pushToast('error', '复制失败')
          }
        },
      })
    }

    if (
      isTargetActive &&
      !isLegacy &&
      latestMessageSeq > 0 &&
      latestMessageSeq > (detail?.room.user_last_read_seq || 0)
    ) {
      entries.push({
        type: 'item',
        id: 'mark-read',
        label: '全部标为已读',
        icon: CheckCheck,
        onSelect: () => handleMarkRead(latestMessageSeq),
      })
    }

    if (isTargetActive && activeTurnCount > 0) {
      entries.push({
        type: 'item',
        id: 'stop-turns',
        label: `停止全部运行中任务 (${activeTurnCount})`,
        icon: Square,
        danger: true,
        onSelect: () => handleStop(),
      })
    }

    entries.push({ type: 'separator', id: 'sep-danger' })

    entries.push({
      type: 'item',
      id: 'delete-room',
      label: '删除群聊',
      icon: Trash2,
      danger: true,
      onSelect: () => setDeleteRoomTarget(targetRoom),
    })

    return entries
  })()

  return (
    <div
      className="h-screen w-screen overflow-hidden flex"
      style={{ background: 'var(--bg-app)', color: 'var(--text-primary)' }}
    >
      {/* Left Sidebar */}
      {sidebarOpen && (
        <Sidebar
          rooms={rooms}
          activeRoomId={activeRoomId}
          connectionState={connectionState}
          themePref={themePref}
          onSelectRoom={(id) => setActiveRoomId(id)}
          onNewRoom={() => openNewRoom()}
          onNewRoomInWorkspace={(ws) => openNewRoom(ws)}
          onOpenRoomMenu={(room, pos) => openRoomContextMenu(room, pos)}
          onTogglePinRoom={(room) => void handleTogglePinRoom(room)}
          onOpenSettings={() => setSettingsOpen(true)}
          onToggleTheme={handleToggleTheme}
          onCollapse={() => setSidebarOpen(false)}
        />
      )}

      {/* Center Main Chat */}
      <main className="flex-1 min-w-0 h-full flex flex-col">
        {detail ? (
          <>
            <ChatHeader
              detail={detail}
              sidebarOpen={sidebarOpen}
              drawerOpen={drawerOpen}
              activeChannel={activeChannel}
              activeTurnCount={activeTurnCount}
              changedFilesCount={changedFilesCount}
              searchOpen={searchOpen}
              onToggleSearch={() => setSearchOpen((v) => !v)}
              onOpenJudge={() => handleOpenJudge(null)}
              onOpenExport={() => setExportOpen(true)}
              onOpenSidebar={() => setSidebarOpen(true)}
              onToggleDrawer={() => setDrawerOpen((v) => !v)}
              onSelectChannel={setActiveChannel}
              onRenameRoom={(title) => handleRenameRoom(title)}
              onChangeRoutingMode={(mode) => handleChangeRoutingMode(mode)}
              onTogglePinRoom={() => handleTogglePinRoom(detail.room)}
              onOpenRoomMenu={(pos) => openRoomContextMenu(detail.room, pos)}
              onBindWorkspace={handleBindWorkspace}
              onInitRoomGit={handleInitRoomGit}
              onOpenSettings={() => setSettingsOpen(true)}
              onStopAll={() => handleStop()}
            />

            {isBoardMode && (
              <SwarmDock
                detail={detail}
                providers={providers}
                splitView={splitView}
                questionsShown={questionsShown}
                onToggleSplitView={() => setSplitView((v) => !v)}
                onToggleQuestions={() => setQuestionsShown((v) => !v)}
                onControlUnattended={handleControlUnattended}
                onInspectMember={handleInspectMember}
                onOpenSettings={() => setSettingsOpen(true)}
                onRefreshProviders={() => refreshCatalog(true)}
                onSwitchMemberModel={handleSwitchMemberModel}
              />
            )}

            <div className="flex-1 min-h-0 flex">
              {isBoardMode && splitView && (
                <DirectorSplitPane
                  detail={detail}
                  onSendDirectorMessage={handleSendDirectorMessage}
                  onClose={() => setSplitView(false)}
                />
              )}

              <div className="flex-1 min-w-0 min-h-0 flex flex-col">
                <MessageTimeline
                  detail={detail}
                  activeChannel={activeChannel}
                  uiPrefs={uiPrefs}
                  searchOpen={searchOpen}
                  onCloseSearch={() => setSearchOpen(false)}
                  onChallengeMessage={(msg) => setChallengeTarget(msg)}
                  onStopMember={(mid) => void handleStop(mid)}
                  onApprove={handleApprove}
                  onResolveWorktree={handleResolveWorktree}
                  onDispatchFix={handleDispatchFix}
                  onContinueDiscussion={handleContinueDiscussion}
                  onReplyMessage={(msg) => setReplyTo(msg)}
                  onRetryMessage={handleRetryMessage}
                  onEditResendMessage={handleEditResendMessage}
                  onForkFromMessage={(msg) => void handleForkRoom(detail.room, msg.seq)}
                  onJudgeRound={(pSeq) => handleOpenJudge(pSeq)}
                  onSaveJudgeToMemory={handleSaveJudgeToMemory}
                  onMergeMember={handleMergeMember}
                  onOpenMemberDiff={handleOpenMemberDiff}
                  onFollowUpMember={handleFollowUpMember}
                  onInspectMember={handleInspectMember}
                  onMarkRead={(seq) => void handleMarkRead(seq)}
                  onOpenQuestions={() => setQuestionsShown(true)}
                  onOpenChatMenu={(pos, ctx) => openRoomContextMenu(detail.room, pos, ctx)}
                  jumpTarget={jumpTarget}
                />

                {isBoardMode && questionsShown && openOperatorQuestions.length > 0 && (
                  <QuestionDock
                    questions={openOperatorQuestions}
                    members={detail.members}
                    paused={detail.unattended?.status === 'paused'}
                    onAnswer={handleAnswerQuestion}
                    onDismiss={handleDismissQuestion}
                    onInspectMember={handleInspectMember}
                  />
                )}

                <Composer
                  roomId={detail.room.id}
                  uiPrefs={uiPrefs}
                  slashTemplates={settings?.slash_templates}
                  onUploadImage={handleUploadImageAttachment}
                  onSlashAction={handleSlashAction}
                  prefillText={composerPrefill}
                  members={detail.members}
                  routingMode={detail.room.routing_mode}
                  isRunning={activeTurnCount > 0}
                  hasWorkspace={Boolean(detail.room.has_workspace)}
                  attachments={attachments}
                  lineComments={lineComments}
                  onRemoveAttachment={(i) => setAttachments((prev) => prev.filter((_, idx) => idx !== i))}
                  onAddAttachment={handleAddAttachment}
                  onRemoveLineComment={(i) => setLineComments((prev) => prev.filter((_, idx) => idx !== i))}
                  onSend={handleSend}
                  onStop={() => handleStop()}
                  onQuickInvite={() => setInviteOpen(true)}
                  replyTo={replyTo}
                  onCancelReply={() => setReplyTo(null)}
                  presenceDispatch={detail.room.presence_dispatch || 'lead'}
                  onChangePresenceDispatch={(next) => void handleChangePresenceDispatch(next)}
                  pingBar={
                    <PingBar
                      messages={detail.messages}
                      lastReadSeq={detail.room.user_last_read_seq || 0}
                      members={detail.members}
                      worktreeConflicts={detail.worktree_conflicts}
                      resolvedBlockerSeqs={detail.room.resolved_blocker_seqs}
                      checkingBlockers={checkingBlockers}
                      onCheckBlockers={handleCheckBlockers}
                      onJumpToSeq={(seq) => setJumpTarget({ seq, nonce: Date.now() })}
                    />
                  }
                />
              </div>
            </div>
          </>
        ) : (
          <div className="flex-1 flex flex-col council-chat-canvas">
            {!sidebarOpen && (
              <div className="p-3">
                <button
                  type="button"
                  onClick={() => setSidebarOpen(true)}
                  aria-label="展开侧栏"
                  className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer"
                >
                  <PanelLeftOpen size={18} />
                </button>
              </div>
            )}
            <div className="flex-1 flex flex-col items-center justify-center p-8 text-center">
              <div className="mb-4">
                <BrandMark size={48} />
              </div>
              <h1 className="text-[22px] font-semibold tracking-tight">
                {loadingRoom ? '正在加载群聊...' : 'Council'}
              </h1>
              <p
                className="mt-1.5 text-[13.5px]"
                style={{ color: 'var(--text-muted)' }}
              >
                多智能体协作与对比工作台
              </p>
              <div className="mt-6 flex flex-wrap items-center justify-center gap-2.5">
                <button
                  type="button"
                  onClick={() => openNewRoom()}
                  className="council-btn-primary inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-medium cursor-pointer"
                >
                  <MessageSquarePlus size={15} />
                  <span>新建群聊</span>
                </button>
                <button
                  type="button"
                  onClick={() => setSettingsOpen(true)}
                  className="council-btn-surface inline-flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-medium cursor-pointer"
                >
                  <Settings size={15} style={{ color: 'var(--text-secondary)' }} />
                  <span>设置与智能体登录</span>
                </button>
              </div>
            </div>
          </div>
        )}
      </main>

      {/* Right Collapsible Drawer */}
      {detail && drawerOpen && (
        <RightDrawer
          detail={detail}
          providers={providers}
          activeTab={drawerTab}
          onSelectTab={setDrawerTab}
          onOpenInvite={() => setInviteOpen(true)}
          onOpenSettings={() => setSettingsOpen(true)}
          onRefreshProviders={() => refreshCatalog(true)}
          onUpdateMember={handleUpdateMember}
          onRequestKick={(m) => setKickMemberTarget(m)}
          onAddLineComment={handleAddLineComment}
          onAddAttachment={handleAddAttachment}
          onBindWorkspace={handleBindWorkspace}
          onSavePlan={handleSavePlan}
          checkpoints={checkpoints}
          onRefreshCheckpoints={() => (activeRoomId ? refreshCheckpoints(activeRoomId) : Promise.resolve())}
          onCreateCheckpoint={handleCreateCheckpoint}
          onRequestRestoreCheckpoint={(cp) => setRestoreCpTarget(cp)}
          affectedHandoffs={affectedHandoffs}
          diffRefreshKey={diffRefreshKey}
          diffScopeRequest={diffScopeRequest}
          onInitRoomGit={handleInitRoomGit}
          inspectingMemberId={inspectingMemberId}
          onInspectMember={setInspectingMemberId}
          onMergeMember={handleMergeMember}
          onSwitchMemberModel={handleSwitchMemberModel}
        />
      )}

      {/* Modals */}
      <NewRoomModal
        open={newRoomOpen}
        providers={providers}
        templates={templates}
        initialWorkspace={newRoomWorkspace}
        recentWorkspaces={settings?.recent_workspaces}
        defaultProjectsRoot={settings?.default_projects_root}
        onOpenSettings={() => setSettingsOpen(true)}
        onRefreshProviders={() => refreshCatalog(true)}
        onClose={() => setNewRoomOpen(false)}
        onCreate={handleCreateRoom}
      />

      <SettingsModal
        open={settingsOpen}
        providers={providers}
        settings={settings}
        templates={templates}
        themePref={themePref}
        uiPrefs={uiPrefs}
        onChangeTheme={handleChangeTheme}
        onChangeUiPrefs={handleChangeUiPrefs}
        onClose={() => setSettingsOpen(false)}
        onProvidersChanged={(refresh) => refreshCatalog(refresh)}
        onSettingsChanged={setSettings}
        onTemplatesChanged={refreshTemplates}
      />

      {detail && (
        <JudgeModal
          open={judgeOpen}
          onClose={() => setJudgeOpen(false)}
          members={detail.members}
          hasWorkspace={Boolean(detail.room.has_workspace)}
          promptSeq={judgePromptSeq}
          onSubmit={handleSubmitJudge}
        />
      )}

      {detail && (
        <ExportModal
          open={exportOpen}
          onClose={() => setExportOpen(false)}
          roomId={detail.room.id}
          roomTitle={detail.room.title || detail.room.name}
          hasWorkspace={Boolean(detail.room.has_workspace)}
          onToast={pushToast}
        />
      )}

      <InviteMemberModal
        open={inviteOpen}
        providers={providers}
        onOpenSettings={() => setSettingsOpen(true)}
        onRefreshProviders={() => refreshCatalog(true)}
        onClose={() => setInviteOpen(false)}
        onInvite={handleInviteMember}
      />

      <ChallengeModal
        open={Boolean(challengeTarget)}
        targetMessage={challengeTarget}
        providers={providers}
        onOpenSettings={() => setSettingsOpen(true)}
        onRefreshProviders={() => refreshCatalog(true)}
        onClose={() => setChallengeTarget(null)}
        onSubmit={handleSubmitChallenge}
      />

      <ConfirmModal
        open={Boolean(deleteRoomTarget)}
        title="确认删除群聊？"
        description={`将删除群聊「${deleteRoomTarget?.title || deleteRoomTarget?.name || ''}」的对话记录并停止其运行中任务（不会删除你的项目代码文件）。`}
        confirmLabel="删除群聊"
        onClose={() => setDeleteRoomTarget(null)}
        onConfirm={handleDeleteRoom}
      />

      <ConfirmModal
        open={Boolean(kickMemberTarget)}
        title="确认移出成员？"
        description={`将把「${kickMemberTarget?.name || ''}」移出群聊；如果该成员正在生成回复，会立即终止其任务。历史消息仍会保留其名称与头像。`}
        confirmLabel="移出群聊"
        onClose={() => setKickMemberTarget(null)}
        onConfirm={handleConfirmKick}
      />

      <ConfirmModal
        open={Boolean(restoreCpTarget)}
        title="确认回滚到此快照？"
        description={`将恢复工作区文件到快照「${restoreCpTarget?.message || restoreCpTarget?.id || ''}」。回滚前会自动创建一个隐藏的安全备份 Ref，方便随时撤销本次回滚。`}
        confirmLabel="确认回滚"
        danger={false}
        onClose={() => setRestoreCpTarget(null)}
        onConfirm={handleConfirmRestore}
      />

      {/* Browser-mode fallback modal for binding local workspace folder */}
      <Modal
        open={bindPathOpen}
        onClose={() => setBindPathOpen(false)}
        title="绑定本地工作区文件夹"
        subtitle="输入本机代码仓库或工作目录的绝对路径"
        maxWidth={480}
        footer={
          <>
            <button
              type="button"
              onClick={() => setBindPathOpen(false)}
              className="council-btn-surface px-4 py-1.5 rounded-xl text-[13px] cursor-pointer"
            >
              取消
            </button>
            <button
              type="button"
              disabled={!bindPathDraft.trim()}
              onClick={() => void handleConfirmBindPath()}
              className="council-btn-primary inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl text-[13px] font-semibold cursor-pointer disabled:opacity-50"
            >
              <FolderOpen size={14} />
              绑定
            </button>
          </>
        }
      >
        <input
          value={bindPathDraft}
          onChange={(e) => setBindPathDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void handleConfirmBindPath()
          }}
          autoFocus
          placeholder="例如：C:\Users\name\projects\my-repo"
          className="w-full px-3 py-2 rounded-xl border text-[13px] font-mono"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-strong)' }}
        />
      </Modal>

      <Modal
        open={Boolean(renameRoomTarget)}
        onClose={() => {
          if (!renaming) setRenameRoomTarget(null)
        }}
        title="修改群名称"
        subtitle="输入新的群聊名称，回车即可保存"
        maxWidth={440}
        footer={
          <>
            <button
              type="button"
              disabled={renaming}
              onClick={() => setRenameRoomTarget(null)}
              className="council-btn-surface px-4 py-1.5 rounded-xl text-[13px] cursor-pointer disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="button"
              disabled={renaming || !renameDraft.trim()}
              onClick={() => void handleConfirmRename()}
              className="council-btn-primary inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl text-[13px] font-semibold cursor-pointer disabled:opacity-50"
            >
              <Pencil size={13.5} />
              <span>{renaming ? '保存中...' : '保存'}</span>
            </button>
          </>
        }
      >
        <input
          value={renameDraft}
          onChange={(e) => setRenameDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
              e.preventDefault()
              void handleConfirmRename()
            }
          }}
          onFocus={(e) => e.currentTarget.select()}
          autoFocus
          maxLength={120}
          placeholder="例如：架构评审与重构"
          aria-label="新的群聊名称"
          className="w-full px-3.5 py-2.5 rounded-xl border text-[13.5px]"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-strong)' }}
        />
      </Modal>

      <ContextMenu
        open={contextMenu.open}
        nonce={contextMenu.nonce}
        x={contextMenu.x}
        y={contextMenu.y}
        anchorRect={contextMenu.anchorRect}
        returnFocusTo={contextMenu.returnFocusTo}
        ariaLabel={
          contextMenu.room
            ? `${contextMenu.room.title || contextMenu.room.name} 操作菜单`
            : '快捷操作菜单'
        }
        entries={contextMenuEntries}
        onClose={closeContextMenu}
      />

      <ToastStack
        toasts={toasts}
        onDismiss={(id) => setToasts((prev) => prev.filter((t) => t.id !== id))}
      />
    </div>
  )
}
