import type {
  AppSettings,
  AttachmentChip,
  BoardQuestion,
  ChallengeDispatchResponse,
  ChatMessage,
  CheckBlockersResult,
  CheckpointItem,
  DiffResponse,
  FilesResponse,
  HandoffStep,
  LineComment,
  LoginSessionStatus,
  MemberCreateInput,
  MemberLogEntry,
  PresenceDispatch,
  PresetItem,
  ProviderQuota,
  ProviderSpec,
  RoomDetail,
  RoomMember,
  RoomMemoryResponse,
  RoomSummary,
  RoutingMode,
  TeamTemplate,
  TestProviderResult,
  UnattendedState,
  WorktreeConflict,
} from './types'

export interface AuthBootstrap {
  token: string
  apiBase: string
}

let cachedAuth: AuthBootstrap | null = null

export function getAuth(): AuthBootstrap {
  if (cachedAuth) return cachedAuth

  let token = ''
  let apiBase = ''

  if (typeof window !== 'undefined') {
    if (window.councilDesktop?.token) {
      token = window.councilDesktop.token
    }
    if (window.councilDesktop?.apiBase) {
      apiBase = window.councilDesktop.apiBase.replace(/\/+$/, '')
    }
    if (!token && window.__COUNCIL_TOKEN__) {
      token = String(window.__COUNCIL_TOKEN__)
    }
    const params = new URLSearchParams(window.location.search)
    const qToken = params.get('token')
    if (qToken) {
      if (!token) token = qToken
      params.delete('token')
      const qs = params.toString()
      const cleanUrl = `${window.location.pathname}${qs ? `?${qs}` : ''}${window.location.hash}`
      try {
        window.history.replaceState(null, '', cleanUrl)
      } catch {
        // ignore in sandboxed contexts
      }
    }
  }

  cachedAuth = { token, apiBase }
  return cachedAuth
}

export const ICONS_REFRESHED_EVENT = 'council:icons-refreshed'

let iconEpoch = 1

export function getIconEpoch(): number {
  return iconEpoch
}

export function bumpIconEpoch(): number {
  iconEpoch += 1
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(ICONS_REFRESHED_EVENT))
  }
  return iconEpoch
}

export function buildIconUrl(slug: string, theme: 'light' | 'dark', epoch = iconEpoch): string {
  const { apiBase } = getAuth()
  return `${apiBase}/api/v2/icons/${encodeURIComponent(slug)}.svg?theme=${theme}&v=${epoch}`
}

export function buildAttachmentUrl(roomId: string, attId: string): string {
  const { apiBase } = getAuth()
  return `${apiBase}/api/v2/rooms/${encodeURIComponent(roomId)}/attachments/${encodeURIComponent(attId)}`
}

export class ApiError extends Error {
  status: number
  data?: unknown
  constructor(message: string, status: number, data?: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.data = data
  }
}

async function request<T>(
  path: string,
  options: { method?: string; body?: unknown } = {},
): Promise<T> {
  const { token, apiBase } = getAuth()
  const method = options.method || 'GET'
  const headers: Record<string, string> = {
    Accept: 'application/json',
  }
  if (token) {
    headers['X-Council-Token'] = token
  }
  const init: RequestInit = { method, headers }
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    init.body = JSON.stringify(options.body)
  }

  const res = await fetch(`${apiBase}${path}`, init)
  const text = await res.text()
  let parsed: unknown = null
  try {
    parsed = text ? JSON.parse(text) : null
  } catch {
    parsed = text
  }

  if (!res.ok) {
    const msg =
      parsed && typeof parsed === 'object' && 'error' in parsed && parsed.error
        ? String((parsed as { error: unknown }).error)
        : `请求失败 (${res.status})`
    throw new ApiError(msg, res.status, parsed)
  }

  return parsed as T
}

export const api = {
  health: () =>
    request<{ ok: boolean; version: string; pid: number; python: string; platform: string }>(
      '/api/v2/health',
    ),

  // Settings
  getSettings: () => request<{ settings: AppSettings }>('/api/v2/settings'),
  updateSettings: (patch: Record<string, unknown> | Partial<AppSettings>) =>
    request<{ settings: AppSettings }>('/api/v2/settings', { method: 'PATCH', body: patch }),

  // Providers & Presets
  listProviders: (refresh = false) =>
    request<{ providers: ProviderSpec[] }>(`/api/v2/providers${refresh ? '?refresh=1' : ''}`),
  createProvider: (payload: Record<string, unknown>) =>
    request<{ provider: ProviderSpec }>('/api/v2/providers', { method: 'POST', body: payload }),
  updateProvider: (id: string, payload: Record<string, unknown>) =>
    request<{ provider: ProviderSpec }>(`/api/v2/providers/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: payload,
    }),
  deleteProvider: (id: string) =>
    request<{ ok: boolean }>(`/api/v2/providers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  testProvider: (id: string) =>
    request<TestProviderResult>(`/api/v2/providers/${encodeURIComponent(id)}/test`, {
      method: 'POST',
      body: {},
    }),
  getProviderQuota: (id: string, refresh = false) =>
    request<{ quota: ProviderQuota }>(
      `/api/v2/providers/${encodeURIComponent(id)}/quota${refresh ? '?refresh=1' : ''}`,
    ),
  startProviderLogin: (id: string, payload?: { api_key?: string }) =>
    request<{ login: LoginSessionStatus }>(
      `/api/v2/providers/${encodeURIComponent(id)}/login`,
      { method: 'POST', body: payload ?? {} },
    ),
  getProviderLoginStatus: (id: string) =>
    request<{ login: LoginSessionStatus }>(
      `/api/v2/providers/${encodeURIComponent(id)}/login-status`,
    ),
  fetchProviderModels: (
    id: string | null,
    payload?: { base_url?: string; api_key?: string },
  ) =>
    request<{ ok: boolean; models: string[] }>(
      id
        ? `/api/v2/providers/${encodeURIComponent(id)}/fetch-models`
        : '/api/v2/providers/fetch-models',
      { method: 'POST', body: payload ?? {} },
    ),
  listPresets: () => request<{ presets: PresetItem[] }>('/api/v2/presets'),
  refreshIcons: () => request<{ ok: boolean }>('/api/v2/icons/refresh', { method: 'POST', body: {} }),

  // Rooms
  listRooms: () => request<{ rooms: RoomSummary[] }>('/api/v2/rooms'),
  createRoom: (payload: {
    name?: string
    title?: string
    task?: string
    workspace?: string | null
    use_worktree?: boolean
    routing_mode?: RoutingMode
    presence_dispatch?: PresenceDispatch
    discussion_rounds?: number
    lead_member_id?: string
    members?: MemberCreateInput[]
  }) => request<{ room: RoomSummary }>('/api/v2/rooms', { method: 'POST', body: payload }),
  getRoom: (id: string) => request<RoomDetail>(`/api/v2/rooms/${encodeURIComponent(id)}`),
  updateRoom: (
    id: string,
    payload: {
      title?: string
      routing_mode?: RoutingMode
      presence_dispatch?: PresenceDispatch
      discussion_rounds?: number
      lead_member_id?: string | null
      workspace?: string | null
      use_worktree?: boolean
      workflow?: string
      auto_handoff?: boolean
      pinned?: boolean
    },
  ) =>
    request<{ room: RoomSummary }>(`/api/v2/rooms/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      body: payload,
    }),
  deleteRoom: (id: string) =>
    request<{ ok: boolean }>(`/api/v2/rooms/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  forkRoom: (
    roomId: string,
    payload: { title?: string; copy_messages?: boolean; up_to_seq?: number | null } = {},
  ) =>
    request<{ room: RoomSummary }>(`/api/v2/rooms/${encodeURIComponent(roomId)}/fork`, {
      method: 'POST',
      body: payload,
    }),
  exportRoom: (
    roomId: string,
    payload: {
      include_steps?: boolean
      include_thinking?: boolean
      only_highlights?: boolean
      save_to_workspace?: boolean
      filename?: string
    } = {},
  ) =>
    request<{ ok: boolean; filename: string; markdown: string; saved_path?: string | null }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/export`,
      { method: 'POST', body: payload },
    ),
  judgeRoom: (
    roomId: string,
    payload: {
      judge_member_id?: string
      prompt_seq?: number | null
      include_diffs?: boolean
      save_to_memory?: boolean
      focus?: string
    } = {},
  ) =>
    request<{
      ok?: boolean
      message?: ChatMessage
      triggered?: boolean
      status?: string
      judge_member_id?: string
      saved_to_memory?: boolean
    }>(`/api/v2/rooms/${encodeURIComponent(roomId)}/judge`, {
      method: 'POST',
      body: payload,
    }),

  // Members
  inviteMember: (roomId: string, payload: MemberCreateInput) =>
    request<{ member: RoomMember; system_message?: unknown }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/members`,
      { method: 'POST', body: payload },
    ),
  updateMember: (
    roomId: string,
    memberId: string,
    payload: {
      name?: string
      model?: string
      effort?: string
      role_prompt?: string
      avatar_color?: string
      muted?: boolean
      read_only?: boolean
      is_lead?: boolean
      reset_health?: boolean
    },
  ) =>
    request<{ member: RoomMember }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(memberId)}`,
      { method: 'PATCH', body: payload },
    ),
  switchMemberModel: (
    roomId: string,
    memberId: string,
    payload: { driver_id?: string; model: string; effort?: string; interrupt?: boolean },
  ) =>
    request<{ ok: boolean; deferred?: boolean; member?: RoomMember; message?: ChatMessage }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(memberId)}/switch-model`,
      { method: 'POST', body: payload },
    ),
  kickMember: (roomId: string, memberId: string) =>
    request<{ ok: boolean; cancelled_turn?: boolean; affected_handoffs?: Array<number | HandoffStep> }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(memberId)}`,
      { method: 'DELETE' },
    ),

  // Messages & Flow Control
  uploadAttachment: (
    roomId: string,
    payload: { filename: string; mime_type: string; data_base64: string },
  ) =>
    request<{ attachment: AttachmentChip }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/attachments`,
      { method: 'POST', body: payload },
    ),
  sendMessage: (
    roomId: string,
    payload: {
      text: string
      mentions?: string[]
      attachments?: AttachmentChip[]
      line_comments?: LineComment[]
      channel?: string
      trigger?: boolean
      reply_to_seq?: number | null
    },
  ) =>
    request<{ message: unknown; triggered: boolean }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/messages`,
      { method: 'POST', body: payload },
    ),
  retryMessage: (roomId: string, seq: number, payload?: { stop_running?: boolean }) =>
    request<{ ok?: boolean; message?: ChatMessage; triggered?: boolean }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/messages/${encodeURIComponent(String(seq))}/retry`,
      { method: 'POST', body: payload ?? {} },
    ),
  editMessage: (
    roomId: string,
    seq: number,
    payload: {
      text: string
      mentions?: string[]
      attachments?: AttachmentChip[]
      line_comments?: LineComment[]
      stop_running?: boolean
    },
  ) =>
    request<{ ok?: boolean; message?: ChatMessage; triggered?: boolean }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/messages/${encodeURIComponent(String(seq))}/edit`,
      { method: 'POST', body: payload },
    ),
  markRoomRead: (roomId: string, seq: number) =>
    request<{ user_last_read_seq: number }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/read`,
      { method: 'POST', body: { last_read_seq: seq } },
    ),
  checkRoomBlockers: (roomId: string) =>
    request<CheckBlockersResult>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/check-blockers`,
      { method: 'POST', body: {} },
    ),
  getMemberLogs: (roomId: string, memberId: string, limit = 50) =>
    request<{ member_id: string; logs: MemberLogEntry[] }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/members/${encodeURIComponent(memberId)}/logs?limit=${encodeURIComponent(String(limit))}`,
    ),
  stopRoom: (roomId: string, memberId?: string) =>
    request<{ ok: boolean; stopped: number }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/stop`,
      { method: 'POST', body: memberId ? { member_id: memberId } : {} },
    ),
  continueDiscussion: (roomId: string, rounds = 1) =>
    request<{ ok: boolean; rounds: number }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/continue`,
      { method: 'POST', body: { rounds } },
    ),
  approve: (
    roomId: string,
    payload: {
      action: 'approve' | 'revise' | 'edit_handoffs'
      handoffs?: HandoffStep[]
      plan_content?: string
      message?: string
      parallel_worktrees?: boolean
    },
  ) =>
    request<Record<string, unknown>>(`/api/v2/rooms/${encodeURIComponent(roomId)}/approve`, {
      method: 'POST',
      body: payload,
    }),
  fix: (
    roomId: string,
    payload: { handoffs: HandoffStep[]; message?: string },
  ) =>
    request<Record<string, unknown>>(`/api/v2/rooms/${encodeURIComponent(roomId)}/fix`, {
      method: 'POST',
      body: payload,
    }),
  challenge: (
    roomId: string,
    payload: {
      message_seq: number
      concern?: string
      reviewer_driver_id?: string
      reviewer_model?: string
    },
  ) =>
    request<ChallengeDispatchResponse>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/challenge`,
      { method: 'POST', body: payload },
    ),

  // Workspace, Diff, Files, Plan, Git, Memory
  initRoomGit: (roomId: string) =>
    request<{ ok: boolean; initialized: boolean; is_git: boolean; head?: string; room?: RoomSummary }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/git-init`,
      { method: 'POST', body: {} },
    ),
  getRoomMemory: (roomId: string) =>
    request<RoomMemoryResponse>(`/api/v2/rooms/${encodeURIComponent(roomId)}/memory`),
  saveRoomMemory: (roomId: string, content: string) =>
    request<RoomMemoryResponse>(`/api/v2/rooms/${encodeURIComponent(roomId)}/memory`, {
      method: 'PUT',
      body: { content },
    }),
  getDiff: (roomId: string, scope = 'cumulative') =>
    request<DiffResponse>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/diff?scope=${encodeURIComponent(scope)}`,
    ),
  getFiles: (roomId: string, path = '') =>
    request<FilesResponse>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/files?path=${encodeURIComponent(path)}`,
    ),
  savePlan: (roomId: string, content: string) =>
    request<{ ok: boolean }>(`/api/v2/rooms/${encodeURIComponent(roomId)}/plan`, {
      method: 'PUT',
      body: { content },
    }),

  // Checkpoints
  listCheckpoints: (roomId: string) =>
    request<{ checkpoints: CheckpointItem[] }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/checkpoints`,
    ),
  createCheckpoint: (roomId: string, message?: string) =>
    request<{ checkpoint: CheckpointItem }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/checkpoints`,
      { method: 'POST', body: message ? { message } : {} },
    ),
  restoreCheckpoint: (roomId: string, cpId: string) =>
    request<{ ok: boolean; backup_ref?: string }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/checkpoints/${encodeURIComponent(cpId)}/restore`,
      { method: 'POST', body: {} },
    ),

  // Unattended, Director & Questions (Board v5)
  controlUnattended: (roomId: string, payload: Record<string, unknown>) =>
    request<{ ok: boolean; unattended: UnattendedState }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/unattended`,
      { method: 'POST', body: payload },
    ),
  sendDirectorMessage: (roomId: string, text: string) =>
    request<{ message: ChatMessage; triggered: boolean }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/director-message`,
      { method: 'POST', body: { text } },
    ),
  answerQuestion: (
    roomId: string,
    qid: string,
    payload: { answer_options?: string[]; answer_text?: string },
  ) =>
    request<{ ok: boolean; question: BoardQuestion }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/questions/${encodeURIComponent(qid)}/answer`,
      { method: 'POST', body: payload },
    ),
  dismissQuestion: (roomId: string, qid: string) =>
    request<{ ok: boolean; question: BoardQuestion }>(
      `/api/v2/rooms/${encodeURIComponent(roomId)}/questions/${encodeURIComponent(qid)}/dismiss`,
      { method: 'POST', body: {} },
    ),

  // Worktree conflicts & member merge
  resolveWorktree: (
    roomId: string,
    stepIndex: number,
    strategy: 'ours' | 'theirs' | 'abort' | 'continue_manual',
  ) =>
    request<{ ok: boolean }>(`/api/v2/rooms/${encodeURIComponent(roomId)}/worktree/resolve`, {
      method: 'POST',
      body: { step_index: stepIndex, strategy },
    }),
  mergeMemberWorktree: (roomId: string, memberId: string) =>
    request<{
      ok: boolean
      status: string
      merged_commit?: string
      conflict?: WorktreeConflict
    }>(`/api/v2/rooms/${encodeURIComponent(roomId)}/worktree/merge`, {
      method: 'POST',
      body: { member_id: memberId },
    }),

  // Team Templates
  listTemplates: () => request<{ templates: TeamTemplate[] }>('/api/v2/templates'),
  createTemplate: (payload: Omit<TeamTemplate, 'id' | 'builtin'> & { id?: string }) =>
    request<{ template: TeamTemplate }>('/api/v2/templates', { method: 'POST', body: payload }),
  deleteTemplate: (id: string) =>
    request<{ ok: boolean }>(`/api/v2/templates/${encodeURIComponent(id)}`, { method: 'DELETE' }),
}

export const SSE_EVENT_TYPES = [
  'connected',
  'provider_updated',
  'room_updated',
  'member_joined',
  'member_updated',
  'member_status_updated',
  'member_kicked',
  'message_created',
  'board_signal',
  'turn_started',
  'turn_delta',
  'turn_step',
  'turn_usage',
  'turn_completed',
  'turn_failed',
  'turn_cancelled',
  'approval_required',
  'worktree_progress',
  'worktree_conflict',
  'checkpoint_created',
  'diff_updated',
  'unattended_updated',
  'question_updated',
  'scorecard_created',
] as const

export type SseEventType = (typeof SSE_EVENT_TYPES)[number]

export function openEventStream(
  room: string,
  since: number,
  onEvent: (type: SseEventType, data: Record<string, unknown>, id?: string) => void,
  onStatus?: (state: 'open' | 'error') => void,
): EventSource {
  const { token, apiBase } = getAuth()
  const params = new URLSearchParams()
  params.set('room', room)
  if (token) params.set('token', token)
  if (since > 0) params.set('since', String(since))
  const es = new EventSource(`${apiBase}/api/v2/events?${params.toString()}`)

  es.onopen = () => onStatus?.('open')
  es.onerror = () => onStatus?.('error')

  for (const evtName of SSE_EVENT_TYPES) {
    es.addEventListener(evtName, (ev) => {
      const me = ev as MessageEvent
      let parsed: Record<string, unknown> = {}
      try {
        parsed = me.data ? (JSON.parse(me.data) as Record<string, unknown>) : {}
      } catch {
        parsed = { raw: me.data }
      }
      onEvent(evtName, parsed, me.lastEventId)
    })
  }
  return es
}
