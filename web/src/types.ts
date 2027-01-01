export interface CouncilDesktopAPI {
  isDesktop: true
  token: string
  apiBase: string
  pickDirectory: () => Promise<string | null>
  pickFiles?: () => Promise<string[]>
  saveTextFile?: (
    defaultName: string,
    content: string,
    filters?: Array<{ name: string; extensions: string[] }>,
  ) => Promise<{ saved: boolean; path?: string }>
  getPathForFile?: (file: File) => string
  openPathInExplorer: (p: string) => Promise<void>
  openExternal: (url: string) => Promise<void>
  notify: (
    title: string,
    body: string,
    meta?: { roomId?: string; seq?: number | null },
  ) => Promise<void>
  onFocusRoom?: (cb: (payload: { roomId: string; seq?: number | null }) => void) => () => void
  getVersion: () => Promise<string>
}

declare global {
  interface Window {
    councilDesktop?: CouncilDesktopAPI
    __COUNCIL_TOKEN__?: string
  }
}

export type RoutingMode = 'board' | 'compare'
export type PresenceDispatch = 'lead' | 'roundtable'
export type MessageSignal = 'milestone' | 'blocker' | 'steer' | 'health' | 'director'
export type MemberHealthState = 'ok' | 'cooldown' | 'failing'
export type UnattendedStatus = 'idle' | 'running' | 'paused' | 'completed' | 'stopped'

export interface UnattendedState {
  enabled: boolean
  status: UnattendedStatus
  started_at?: number | null
  ends_at?: number | null
  ended_at?: number | null
  stop_reason?: string | null
  checkin_interval_sec: number
  checkin_paused: boolean
  next_checkin_at?: number | null
  last_checkin_at?: number | null
  director_member_id?: string | null
}

export interface QuestionOption {
  label: string
  description?: string | null
}

export interface BoardQuestion {
  id: string
  asker_kind: 'member' | 'director'
  asker_member_id?: string | null
  audience: 'director' | 'operator'
  status: 'open' | 'answered' | 'dismissed'
  title: string
  body: string
  options: QuestionOption[]
  multi_select: boolean
  fallback_action?: string | null
  director_note?: string | null
  merged_into_id?: string | null
  subscriber_member_ids: string[]
  answer_options: string[]
  answer_text?: string | null
  answered_by?: 'director' | 'operator' | null
  answered_at?: number | null
  board_post_seq?: number | null
  created_at: number
  updated_at: number
}
export function normalizeRoutingMode(raw?: string | null): RoutingMode {
  return raw === 'compare' || raw === 'parallel_roundtable' ? 'compare' : 'board'
}
export type ProviderKind = 'cli' | 'openai_api' | 'anthropic_api' | 'custom_cli'
export type DiffScope = 'cumulative' | 'uncommitted' | `turn:${number}` | `step:${number}`

export interface QuotaWindow {
  label: string
  model?: string | null
  minutes?: number | null
  remaining_percent: number
  resets_at?: string | null
}

export interface ProviderQuota {
  provider_id: string
  status: 'ok' | 'signed_out' | 'unsupported' | 'error'
  plan?: string | null
  windows: QuotaWindow[]
  error?: string | null
  fetched_at?: number
}

export interface LoginSessionStatus {
  provider_id: string
  status: 'idle' | 'pending' | 'completed' | 'failed' | 'expired'
  message?: string | null
  command?: string | null
  started_at?: number | null
  finished_at?: number | null
}

export interface RecentWorkspace {
  path: string
  name: string
  is_git: boolean
  last_used_at: number
}

export interface DesktopNotificationPrefs {
  enabled: boolean
  questions: boolean
  health: boolean
  conflicts: boolean
  unattended_done: boolean
}

export type FontFamilyPreset = 'system' | 'sans' | 'serif' | 'mono'
export type DensityPreset = 'compact' | 'comfortable' | 'spacious'
export type ChatMaxWidthPreset = 'standard' | 'wide' | 'full'
export type SendKeyPreset = 'enter' | 'ctrl_enter'

export interface UiPreferences {
  font_family: FontFamilyPreset
  msg_font_size: number
  code_font_size: number
  density: DensityPreset
  chat_max_width: ChatMaxWidthPreset
  zoom_percent: number
  send_key: SendKeyPreset
  default_expand_thinking: boolean
  auto_scroll: boolean
  show_telemetry: boolean
}

export interface SafetyPreferences {
  auto_checkpoint_before_write: boolean
  auto_checkpoint_before_unattended: boolean
  dangerous_command_guard: boolean
}

export interface SlashTemplate {
  id: string
  command: string
  label: string
  description: string
  prompt: string
}

export interface JudgeMeta {
  prompt_seq?: number | null
  save_to_memory?: boolean
}

export interface AppSettings {
  default_projects_root: string
  recent_workspaces: RecentWorkspace[]
  desktop_notifications: DesktopNotificationPrefs
  team_templates: Record<string, unknown>[]
  ui_preferences?: UiPreferences
  safety_preferences?: SafetyPreferences
  slash_templates?: SlashTemplate[]
}

export interface ProviderCapabilities {
  streaming: boolean
  read_fs: boolean
  write_fs: boolean
  shell: boolean
  strict_readonly: boolean
  worktree: boolean
  context_window?: number
}

export interface ProviderConfig {
  base_url?: string
  api_key?: string
  api_key_set?: boolean
  api_key_suffix?: string
  cli_path?: string
  args_template?: string | string[]
  read_only_tools?: boolean | string[]
  extra_headers?: Record<string, string>
}

export interface ProviderSpec {
  id: string
  kind: ProviderKind
  name: string
  builtin: boolean
  default_hidden: boolean
  enabled: boolean
  installed: boolean
  signed_in: boolean
  status_text: string
  default_model: string
  models: string[]
  models_scanned?: boolean
  model_labels?: Record<string, string>
  default_effort?: string | null
  model_efforts?: Record<string, string[]>
  model_default_efforts?: Record<string, string>
  auth_method?: string | null
  configured_model?: string | null
  quota?: ProviderQuota | null
  capabilities: ProviderCapabilities
  config: ProviderConfig
}

export interface PresetItem {
  id: string
  name?: string
  label?: string
  driver_id: string
  model: string
  effort?: string
  role_prompt?: string
  avatar_color?: string
  read_only?: boolean
  installed?: boolean
  enabled?: boolean
  signed_in?: boolean
  status_text?: string
  custom?: boolean
  description?: string
}

export interface MemberPreview {
  id: string
  name: string
  driver_id?: string
  model?: string
  avatar_color?: string
  working?: boolean
  removed?: boolean
}

export interface RoomSummary {
  id: string
  name: string
  title: string
  workspace: string | null
  has_workspace: boolean
  routing_mode: RoutingMode
  presence_dispatch?: PresenceDispatch
  workspace_is_git?: boolean
  auto_created_workspace?: boolean
  discussion_rounds?: number
  workflow?: string
  phase?: string
  status: string
  member_count: number
  members_preview: MemberPreview[]
  working_members: string[]
  awaiting_approval: boolean
  unread_count?: number
  user_last_read_seq?: number
  director_last_read_seq?: number
  unattended?: UnattendedState
  open_operator_questions?: number
  last_message_preview?: string
  pinned?: boolean
  pinned_at?: number | null
  forked_from_room_id?: string | null
  forked_from_seq?: number | null
  resolved_blocker_seqs?: number[]
  updated_at: string | number
  legacy?: boolean
}

export interface PendingModelSwitch {
  driver_id: string
  model: string
  effort?: string | null
  reason?: string | null
  requested_at?: number
}

export interface RoomMember {
  id: string
  name: string
  handle?: string
  driver_id: string
  model: string
  effort?: string
  role_prompt?: string
  avatar_color?: string
  read_only?: boolean
  is_lead?: boolean
  muted?: boolean
  removed?: boolean
  status?: string
  status_line?: string
  last_read_seq?: number
  last_woken_seq?: number
  health_state?: MemberHealthState
  cooldown_until?: number | null
  consecutive_failures?: number
  last_error_kind?: string | null
  pending_model_switch?: PendingModelSwitch | null
  worktree_branch?: string | null
  worktree_path?: string | null
  compare_dir?: string | null
  joined_at?: string
  joined_seq?: number
  removed_at?: string
  capabilities?: Partial<ProviderCapabilities>
  usage?: {
    input_tokens?: number
    output_tokens?: number
    total_tokens?: number
    credits?: number
    cost_usd?: number
    context_used?: number
    context_window?: number
  }
}

export interface TurnStep {
  id?: string
  kind?: 'thinking' | 'read' | 'write' | 'cmd' | 'web' | 'tool' | 'status' | string
  tool?: string
  label?: string
  detail?: string
  path?: string
  command?: string
  text?: string
  state?: 'run' | 'ok' | 'no' | string
  status?: 'running' | 'done' | 'error' | string
  exit_code?: number | null
  duration_ms?: number
  ts?: string | number
}

export interface MessageUsage {
  duration_ms?: number
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  credits?: number
  cost_usd?: number
  context_used?: number
  context_window?: number
}

export interface AttachmentChip {
  id?: string
  path: string
  label: string
  mime_type?: string
  size?: number
  kind?: 'image' | 'file'
  url?: string
}

export interface LineComment {
  file: string
  start_line: number
  end_line: number
  comment: string
}

export interface ChatMessage {
  seq: number
  id?: string
  role: 'user' | 'human' | 'assistant' | 'system' | 'challenge' | string
  type?: string
  kind?: string
  channel?: string
  member_id?: string | null
  member_name?: string
  author_name?: string
  author_role?: string
  driver_id?: string
  model?: string
  avatar_color?: string
  text: string
  thinking?: string
  steps?: TurnStep[]
  attachments?: AttachmentChip[]
  line_comments?: LineComment[]
  mentions?: string[]
  usage?: MessageUsage
  seconds?: number
  ts?: string | number
  at?: string | number
  streaming?: boolean
  status?: string
  error?: string
  target_seq?: number
  concern?: string
  reviewer_driver_id?: string
  reviewer_model?: string
  assessment?: string
  challenge_meta?: {
    target_seq?: number
    reviewer?: string
    concern?: string
  }
  event_type?: string
  reply_to_seq?: number | null
  signal?: MessageSignal | null
  signal_summary?: string | null
  wake_member_ids?: string[]
  private_log_id?: string | null
  question_id?: string | null
  health_resolved?: boolean
  judge_meta?: JudgeMeta | null
  scorecard?: Record<string, unknown> | null
  meta?: Record<string, unknown>
}

export interface ActiveTurn {
  turn_id?: string
  member_id: string
  channel?: string
  started_at?: string | number
  text?: string
  thinking?: string
  steps?: TurnStep[]
  usage?: MessageUsage
  status?: string
  seq?: number
}

export interface ChannelInfo {
  id: string
  label: string
  kind?: 'all' | 'discuss' | 'step' | 'review' | string
  step_index?: number
  from_member?: string
  to_member?: string
}

export interface HandoffStep {
  index?: number
  from: string
  to: string
  title?: string
  goal?: string
  deliverables?: string | string[]
  acceptance?: string
  depends_on?: number[]
  status?: string
  branch?: string
  worktree_branch?: string
  worktree_path?: string
  files_changed?: string[]
  error?: string
  needs_reassignment?: boolean
}

export interface WorktreeConflict {
  step_index: number
  member_id?: string | null
  member_name?: string | null
  branch?: string
  worktree_branch?: string
  files: string[]
  message?: string
  detail?: string
  status?: string
}

export interface CheckpointItem {
  id: string
  ref: string
  message: string
  created_at: string | number
  author_member_id?: string
  turn_seq?: number
  files_changed?: number | string[]
  kind?: string
}

export interface RoomDetail {
  room: RoomSummary & {
    use_worktree?: boolean
    lead_member_id?: string | null
    auto_handoff?: boolean
    parallel_worktrees?: boolean
    task?: string
  }
  members: RoomMember[]
  messages: ChatMessage[]
  active_turns: ActiveTurn[]
  channels: ChannelInfo[]
  handoffs: HandoffStep[]
  plan_file?: string
  plan_content?: string
  workflow_state?: {
    phase?: string
    status?: string
    routing_mode?: string
    presence_dispatch?: PresenceDispatch
    awaiting_approval?: boolean
    pending_handoffs?: HandoffStep[]
    parallel_worktrees?: boolean
    use_worktree?: boolean
    step_index?: number
    worktree_steps?: HandoffStep[]
  }
  usage_totals?: {
    input_tokens?: number
    output_tokens?: number
    total_tokens?: number
    credits?: number
    cost_usd?: number
  }
  checkpoints?: CheckpointItem[]
  worktree_conflicts?: WorktreeConflict[]
  unattended?: UnattendedState
  questions?: BoardQuestion[]
}

export interface DiffFile {
  path: string
  status: string
  additions: number
  deletions: number
  patch: string
}

export interface DiffResponse {
  scope: string
  branch?: string
  commits_ahead?: number
  files: DiffFile[]
  total_additions: number
  total_deletions: number
  truncated: boolean
}

export interface FileEntry {
  name: string
  path: string
  kind: 'dir' | 'file'
  size?: number
}

export interface FilesResponse {
  root: string
  path: string
  kind: 'dir' | 'file'
  entries?: FileEntry[]
  content?: string
  truncated?: boolean
}

export interface MemberCreateInput {
  name: string
  driver_id: string
  model?: string
  effort?: string
  role_prompt?: string
  avatar_color?: string
  read_only?: boolean
  is_lead?: boolean
  catchup_budget_chars?: number
}

export interface TestProviderResult {
  ok: boolean
  model?: string
  latency_ms?: number
  reply?: string
  error?: string
}

export interface CheckBlockersResult {
  ok: boolean
  has_active_blockers: boolean
  resolved_count: number
  recovered_members: string[]
  active_issues: string[]
  resolved_blocker_seqs: number[]
}

export interface RoomMemoryResponse {
  path: string
  content: string
  exists: boolean
}

export interface ChallengeDispatchResponse {
  ok?: boolean
  challenge_id?: string
  target_seq?: number
  status?: string
  message?: ChatMessage
}

export interface MemberLogEntry {
  id: string
  seq?: number | null
  turn_id?: string
  at: number
  channel?: string
  driver_id?: string
  model?: string | null
  status: string
  seconds?: number | null
  wake_reason?: string
  prompt_preview?: string
  thinking?: string
  steps?: TurnStep[]
  raw_text?: string
  action_parsed?: Record<string, unknown> | null
  usage?: MessageUsage
  error?: string | null
}

export interface TeamTemplateMember {
  name: string
  handle?: string
  role_label?: string
  role_prompt?: string
  driver_preference?: string
  model_preference?: string
  read_only?: boolean
  is_lead?: boolean
}

export interface TeamTemplate {
  id: string
  name: string
  description?: string
  routing_mode: RoutingMode
  presence_dispatch?: PresenceDispatch
  builtin?: boolean
  members: TeamTemplateMember[]
}

export type ThemePreference = 'system' | 'light' | 'dark'
export type ConnectionState = 'connected' | 'reconnecting' | 'offline'
