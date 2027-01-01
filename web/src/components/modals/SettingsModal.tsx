import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Bell,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Crown,
  Edit3,
  FolderOpen,
  KeyRound,
  LayoutGrid,
  Loader2,
  LogIn,
  Monitor,
  Moon,
  Palette,
  Plus,
  RefreshCw,
  RotateCcw,
  Shield,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
  Terminal,
  Trash2,
  X,
  XCircle,
  Zap,
} from 'lucide-react'
import { api, ApiError, bumpIconEpoch } from '../../api'
import {
  countUniqueProviderModels,
  inferCompanyIconSlug,
  inferModelCompany,
  type ModelCompanyId,
} from '../../modelCatalog'
import {
  applyUiPreferences,
  BUILTIN_SLASH_COMMANDS,
  DEFAULT_SAFETY_PREFERENCES,
  DEFAULT_UI_PREFERENCES,
  FONT_FAMILY_STACKS,
  getStoredUiPreferences,
  normalizeUiPreferences,
} from '../../uiPrefs'
import type {
  AppSettings,
  ChatMaxWidthPreset,
  DensityPreset,
  DesktopNotificationPrefs,
  FontFamilyPreset,
  LoginSessionStatus,
  PresenceDispatch,
  ProviderKind,
  ProviderQuota,
  ProviderSpec,
  QuotaWindow,
  RoutingMode,
  SafetyPreferences,
  SendKeyPreset,
  SlashTemplate,
  TeamTemplate,
  TeamTemplateMember,
  TestProviderResult,
  ThemePreference,
  UiPreferences,
} from '../../types'
import { CompanyIcon } from '../ui/CompanyIcon'
import { Modal } from '../ui/Modal'
import { SettingsModelPicker } from '../ui/SettingsModelPicker'

export interface SettingsModalProps {
  open: boolean
  initialTab?: 'agents' | 'appearance' | 'general' | 'templates'
  providers: ProviderSpec[]
  settings: AppSettings | null
  templates?: TeamTemplate[]
  themePref: ThemePreference
  uiPrefs?: UiPreferences
  onChangeUiPrefs?: (next: UiPreferences) => void
  onChangeTheme?: (next: ThemePreference) => void
  onClose: () => void
  onProvidersChanged: (refresh?: boolean) => Promise<void>
  onSettingsChanged: (next: AppSettings) => void
  onTemplatesChanged?: () => Promise<void>
}

type SettingsTab = 'agents' | 'appearance' | 'general' | 'templates'

const FONT_PRESET_OPTIONS: Array<{
  id: FontFamilyPreset
  label: string
  sample: string
  desc: string
}> = [
  { id: 'system', label: '系统默认', sample: 'Aa 永', desc: '跟随操作系统界面字体' },
  { id: 'sans', label: '现代无衬线', sample: 'Aa 永', desc: 'Inter / 思源黑体风格' },
  { id: 'serif', label: '书卷衬线', sample: 'Aa 永', desc: 'Charter / 思源宋体阅读感' },
  { id: 'mono', label: '等宽代码风', sample: 'Aa 01', desc: '终端与工程文档质感' },
]

const DENSITY_OPTIONS: Array<{ id: DensityPreset; label: string }> = [
  { id: 'compact', label: '紧凑' },
  { id: 'comfortable', label: '舒适' },
  { id: 'spacious', label: '宽松' },
]

const WIDTH_OPTIONS: Array<{ id: ChatMaxWidthPreset; label: string; hint: string }> = [
  { id: 'standard', label: '标准 780px', hint: '780px' },
  { id: 'wide', label: '宽屏 960px', hint: '960px' },
  { id: 'full', label: '全宽', hint: '100%' },
]

const ZOOM_OPTIONS = [85, 90, 100, 110, 120]

const SLASH_COMMAND_RE = /^[a-z0-9_-]{1,24}$/

interface QuickTemplate {
  name: string
  base_url: string
  model: string
  kind: ProviderKind
}

const API_TEMPLATES: QuickTemplate[] = [
  { name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', kind: 'openai_api' },
  { name: 'Kimi (Moonshot)', base_url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', kind: 'openai_api' },
  { name: 'Qwen (通义)', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus', kind: 'openai_api' },
  { name: 'Grok (xAI)', base_url: 'https://api.x.ai/v1', model: 'grok-3', kind: 'openai_api' },
  { name: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1', model: 'openai/gpt-4o-mini', kind: 'openai_api' },
  { name: 'Ollama (本地)', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5-coder:7b', kind: 'openai_api' },
]

const BUILTIN_ORDER = ['gemini', 'codex', 'codebuddy', 'opencode', 'claude']

const DEFAULT_NOTIFICATIONS: DesktopNotificationPrefs = {
  enabled: true,
  questions: true,
  health: true,
  conflicts: true,
  unattended_done: true,
}

function formatResetTime(raw?: string | null): string | null {
  if (!raw) return null
  const num = Number(raw)
  const date = Number.isFinite(num) && /^\d+(\.\d+)?$/.test(raw.trim())
    ? new Date(num > 1e12 ? num : num * 1000)
    : new Date(raw)
  if (Number.isNaN(date.getTime())) return raw

  const diffMs = date.getTime() - Date.now()
  const timeStr = date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
  if (diffMs > 0) {
    const totalMins = Math.round(diffMs / 60000)
    if (totalMins < 60) return `${totalMins} 分钟后重置 (${timeStr})`
    const hours = Math.floor(totalMins / 60)
    if (hours < 24) return `${hours} 小时后重置 (${timeStr})`
    const days = Math.floor(hours / 24)
    return `${days} 天后重置 (${timeStr})`
  }
  return `${timeStr} 重置`
}

function quotaBarColor(percent: number): string {
  if (percent > 40) return 'var(--accent)'
  if (percent >= 15) return 'var(--amber)'
  return 'var(--red)'
}

function providerSubtitle(p: ProviderSpec): string {
  const uniqueCount = countUniqueProviderModels(p)
  if (p.kind === 'cli') {
    if (!p.installed) return `未安装 · ${p.status_text || '未在 PATH 中检测到'}`
    if (p.signed_in) {
      return uniqueCount > 0
        ? `已登录 · ${uniqueCount} 个模型可用`
        : '已登录 · 未扫描到可用模型，请点击刷新'
    }
    return '未登录 · 点击展开登录'
  }
  if (p.kind === 'custom_cli') {
    return `自定义 CLI · ${uniqueCount || 1} 个模型`
  }
  return `API 密钥 · ${uniqueCount} 个模型可用`
}

const HOST_ICON_RULES: Array<{ match: RegExp; company: ModelCompanyId; slug: string }> = [
  { match: /openrouter/i, company: 'other', slug: 'openrouter' },
  { match: /ollama/i, company: 'other', slug: 'ollama' },
  { match: /deepseek/i, company: 'deepseek', slug: 'deepseek' },
  { match: /moonshot|kimi/i, company: 'moonshot', slug: 'moonshot' },
  { match: /dashscope|qwen|tongyi/i, company: 'qwen', slug: 'qwen' },
  { match: /\bx\.ai\b|\bxai\b|grok/i, company: 'xai', slug: 'xai' },
  { match: /anthropic|claude/i, company: 'anthropic', slug: 'anthropic' },
  { match: /openai/i, company: 'openai', slug: 'openai' },
  { match: /zhipu|bigmodel|\bzai\b|\bz\.ai\b|\bglm\b/i, company: 'zhipu', slug: 'zhipu' },
  { match: /minimax/i, company: 'minimax', slug: 'minimax' },
  { match: /stepfun/i, company: 'stepfun', slug: 'stepfun' },
  { match: /xiaomi|mimo/i, company: 'xiaomi', slug: 'xiaomi' },
  { match: /hunyuan|tencent/i, company: 'tencent', slug: 'hunyuan' },
  { match: /\bmeta\b|llama/i, company: 'other', slug: 'meta' },
  { match: /mistral/i, company: 'other', slug: 'mistral' },
  { match: /cohere/i, company: 'other', slug: 'cohere' },
  { match: /perplexity/i, company: 'other', slug: 'perplexity' },
  { match: /doubao|bytedance|volcengine|volces/i, company: 'other', slug: 'bytedance' },
  { match: /baidu|wenxin|qianfan/i, company: 'other', slug: 'baidu' },
  { match: /nvidia/i, company: 'other', slug: 'nvidia' },
]

function resolveCustomProviderIcon(
  provider: ProviderSpec,
): { company: ModelCompanyId; slug: string | null } | null {
  const fields = [
    provider.config?.base_url || '',
    `${provider.name || ''} ${provider.id || ''}`,
    provider.default_model || '',
  ]
  for (const field of fields) {
    if (!field.trim()) continue
    const rule = HOST_ICON_RULES.find((r) => r.match.test(field))
    if (rule) {
      return { company: rule.company, slug: rule.slug }
    }
  }
  const inferred = inferModelCompany(
    provider.default_model || provider.name,
    provider.id,
    provider.name,
  )
  if (inferred !== 'other') {
    return { company: inferred, slug: inferCompanyIconSlug(inferred) || null }
  }
  return null
}

function ProviderBadge({ provider }: { provider: ProviderSpec }) {
  const id = provider.id.toLowerCase()

  if (id === 'gemini' || id === 'antigravity') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'linear-gradient(135deg, rgba(37, 99, 235, 0.12), rgba(56, 189, 248, 0.14))',
          borderColor: 'rgba(37, 99, 235, 0.2)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company="google" iconSlug="antigravity" size={22} />
      </div>
    )
  }

  if (id === 'codex') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'linear-gradient(135deg, rgba(16, 185, 129, 0.12), rgba(15, 23, 42, 0.08))',
          borderColor: 'rgba(16, 185, 129, 0.22)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company="openai" iconSlug="openai" size={22} />
      </div>
    )
  }

  if (id === 'codebuddy') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'linear-gradient(135deg, rgba(20, 184, 166, 0.13), rgba(6, 182, 212, 0.14))',
          borderColor: 'rgba(20, 184, 166, 0.24)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company="tencent" iconSlug="codebuddy" size={22} />
      </div>
    )
  }

  if (id === 'opencode') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'var(--bg-elevated)',
          borderColor: 'var(--border-strong)',
          color: 'var(--text-primary)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company="other" iconSlug="opencode" size={22} />
      </div>
    )
  }

  if (id === 'claude') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'linear-gradient(135deg, rgba(234, 88, 12, 0.12), rgba(245, 158, 11, 0.14))',
          borderColor: 'rgba(234, 88, 12, 0.22)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company="anthropic" iconSlug="claudecode" size={22} />
      </div>
    )
  }

  const resolvedIcon = resolveCustomProviderIcon(provider)
  if (resolvedIcon) {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'var(--bg-elevated)',
          borderColor: 'var(--border-subtle)',
        }}
        aria-hidden="true"
      >
        <CompanyIcon company={resolvedIcon.company} iconSlug={resolvedIcon.slug} size={22} />
      </div>
    )
  }

  if (provider.kind === 'custom_cli') {
    return (
      <div
        className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
        style={{
          background: 'var(--violet-soft)',
          borderColor: 'var(--border-subtle)',
          color: 'var(--violet)',
        }}
        aria-hidden="true"
      >
        <Terminal size={18} />
      </div>
    )
  }

  return (
    <div
      className="w-10 h-10 rounded-xl shrink-0 flex items-center justify-center border"
      style={{
        background: 'var(--bg-chip)',
        borderColor: 'var(--border-subtle)',
        color: 'var(--text-secondary)',
      }}
      aria-hidden="true"
    >
      <KeyRound size={18} />
    </div>
  )
}

function ToggleSwitch({
  checked,
  disabled,
  label,
  onChange,
}: {
  checked: boolean
  disabled?: boolean
  label: string
  onChange: () => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={(e) => {
        e.stopPropagation()
        onChange()
      }}
      className="relative inline-flex h-[22px] w-10 shrink-0 items-center rounded-full border transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed"
      style={{
        background: checked ? 'var(--ink)' : 'var(--bg-chip)',
        borderColor: checked ? 'var(--ink)' : 'var(--border-strong)',
      }}
    >
      <span
        className="inline-block h-4 w-4 rounded-full shadow-sm transition-transform"
        style={{
          background: checked ? 'var(--ink-contrast)' : 'light-dark(#ffffff, #a1a1aa)',
          transform: checked ? 'translateX(20px)' : 'translateX(2px)',
        }}
      />
    </button>
  )
}

export function SettingsModal({
  open,
  initialTab = 'agents',
  providers,
  settings,
  templates,
  themePref,
  uiPrefs,
  onChangeUiPrefs,
  onChangeTheme,
  onClose,
  onProvidersChanged,
  onSettingsChanged,
  onTemplatesChanged,
}: SettingsModalProps) {
  const [activeTab, setActiveTab] = useState<SettingsTab>(initialTab)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [refreshingAll, setRefreshingAll] = useState(false)
  const [togglingId, setTogglingId] = useState<string | null>(null)
  const [providerError, setProviderError] = useState<string | null>(null)

  // Per-provider quota, login, model draft, test state
  const [quotaMap, setQuotaMap] = useState<Record<string, ProviderQuota>>({})
  const [quotaLoading, setQuotaLoading] = useState<Record<string, boolean>>({})
  const [loginStates, setLoginStates] = useState<Record<string, LoginSessionStatus>>({})
  const [loginBusy, setLoginBusy] = useState<Record<string, boolean>>({})
  const [codexKeyOpen, setCodexKeyOpen] = useState(false)
  const [codexApiKey, setCodexApiKey] = useState('')
  const [modelDrafts, setModelDrafts] = useState<
    Record<string, { model: string; effort?: string }>
  >({})
  const [modelSaving, setModelSaving] = useState<Record<string, boolean>>({})
  const [modelSavedFlash, setModelSavedFlash] = useState<Record<string, boolean>>({})
  const [testingId, setTestingId] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, TestProviderResult>>({})
  const [fetchingSavedId, setFetchingSavedId] = useState<string | null>(null)
  const [savedFetchMsg, setSavedFetchMsg] = useState<Record<string, { ok: boolean; text: string }>>({})
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  // Add / Edit custom provider form
  const [showForm, setShowForm] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [kind, setKind] = useState<ProviderKind>('openai_api')
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [model, setModel] = useState('')
  const [modelsText, setModelsText] = useState('')
  const [readOnlyTools, setReadOnlyTools] = useState(true)
  const [cliPath, setCliPath] = useState('')
  const [argsTemplate, setArgsTemplate] = useState('-p "{prompt}" --model {model}')
  const [savingForm, setSavingForm] = useState(false)
  const [fetchingFormModels, setFetchingFormModels] = useState(false)
  const [formModelsMsg, setFormModelsMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [formError, setFormError] = useState<string | null>(null)

  // General & Appearance settings tab state
  const [localUiPrefs, setLocalUiPrefs] = useState<UiPreferences>(() =>
    uiPrefs
      ? normalizeUiPreferences(uiPrefs)
      : settings?.ui_preferences
        ? normalizeUiPreferences(settings.ui_preferences)
        : getStoredUiPreferences(),
  )
  const [safetyPrefs, setSafetyPrefs] = useState<SafetyPreferences>(DEFAULT_SAFETY_PREFERENCES)
  const [safetySaving, setSafetySaving] = useState(false)
  const [slashTemplates, setSlashTemplates] = useState<SlashTemplate[]>([])
  const [slashSaving, setSlashSaving] = useState(false)
  const [slashCommand, setSlashCommand] = useState('')
  const [slashLabel, setSlashLabel] = useState('')
  const [slashPrompt, setSlashPrompt] = useState('')
  const [slashError, setSlashError] = useState<string | null>(null)
  const [projectsRoot, setProjectsRoot] = useState('')
  const [savingRoot, setSavingRoot] = useState(false)
  const [rootSavedFlash, setRootSavedFlash] = useState(false)
  const [generalError, setGeneralError] = useState<string | null>(null)
  const [notifSaving, setNotifSaving] = useState(false)
  const [notifPrefs, setNotifPrefs] = useState<DesktopNotificationPrefs>(DEFAULT_NOTIFICATIONS)
  const uiPrefsDebounceRef = useRef<number | null>(null)
  const pendingUiPrefsRef = useRef<UiPreferences | null>(null)
  const onSettingsChangedRef = useRef(onSettingsChanged)
  onSettingsChangedRef.current = onSettingsChanged

  // Team templates tab state
  const [showTplForm, setShowTplForm] = useState(false)
  const [tplName, setTplName] = useState('')
  const [tplDesc, setTplDesc] = useState('')
  const [tplMode, setTplMode] = useState<RoutingMode>('board')
  const [tplDispatch, setTplDispatch] = useState<PresenceDispatch>('lead')
  const [tplMembers, setTplMembers] = useState<TeamTemplateMember[]>([
    { name: '架构主管', handle: 'lead', driver_preference: '', model_preference: '', role_prompt: '', read_only: false, is_lead: true },
  ])
  const [tplSaving, setTplSaving] = useState(false)
  const [tplDeletingId, setTplDeletingId] = useState<string | null>(null)
  const [tplConfirmDeleteId, setTplConfirmDeleteId] = useState<string | null>(null)
  const [tplError, setTplError] = useState<string | null>(null)

  const formRef = useRef<HTMLElement | null>(null)
  const mountedRef = useRef(true)
  const openRef = useRef(open)
  openRef.current = open
  const pollTimersRef = useRef<Record<string, number>>({})
  const quotaFetchedRef = useRef<Set<string>>(new Set())
  const flashTimersRef = useRef<number[]>([])

  const stopLoginPolling = useCallback((id: string) => {
    const timer = pollTimersRef.current[id]
    if (timer !== undefined) {
      window.clearInterval(timer)
      delete pollTimersRef.current[id]
    }
  }, [])

  const stopAllTimers = useCallback(() => {
    for (const key of Object.keys(pollTimersRef.current)) {
      window.clearInterval(pollTimersRef.current[key])
      delete pollTimersRef.current[key]
    }
    for (const t of flashTimersRef.current) {
      window.clearTimeout(t)
    }
    flashTimersRef.current = []
  }, [])

  const scheduleFlashReset = useCallback((fn: () => void, ms = 2200) => {
    const id = window.setTimeout(() => {
      flashTimersRef.current = flashTimersRef.current.filter((item) => item !== id)
      if (mountedRef.current && openRef.current) fn()
    }, ms)
    flashTimersRef.current.push(id)
  }, [])

  const flushPendingUiPrefs = useCallback(() => {
    if (uiPrefsDebounceRef.current !== null) {
      window.clearTimeout(uiPrefsDebounceRef.current)
      uiPrefsDebounceRef.current = null
    }
    const pending = pendingUiPrefsRef.current
    if (!pending) return
    pendingUiPrefsRef.current = null
    void api
      .updateSettings({ ui_preferences: pending })
      .then((res) => {
        if (mountedRef.current) {
          onSettingsChangedRef.current(res.settings)
        }
      })
      .catch((err) => {
        if (mountedRef.current) {
          setGeneralError(err instanceof Error ? err.message : '保存界面偏好失败')
        }
      })
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      flushPendingUiPrefs()
      stopAllTimers()
    }
  }, [stopAllTimers, flushPendingUiPrefs])

  useEffect(() => {
    if (open) {
      setActiveTab(initialTab)
      setProviderError(null)
      setGeneralError(null)
      setSlashError(null)
      setTplError(null)
      setConfirmDeleteId(null)
      setTplConfirmDeleteId(null)
      if (uiPrefs) {
        setLocalUiPrefs(normalizeUiPreferences(uiPrefs))
      } else if (settings?.ui_preferences) {
        setLocalUiPrefs(normalizeUiPreferences(settings.ui_preferences))
      } else {
        setLocalUiPrefs(getStoredUiPreferences())
      }
    } else {
      flushPendingUiPrefs()
      stopAllTimers()
      quotaFetchedRef.current.clear()
      setShowForm(false)
      setEditingId(null)
      setFormError(null)
      setFormModelsMsg(null)
      setCodexKeyOpen(false)
      setCodexApiKey('')
      setShowTplForm(false)
      setTplError(null)
    }
  }, [open, initialTab, stopAllTimers, flushPendingUiPrefs]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!pendingUiPrefsRef.current && uiPrefs) {
      setLocalUiPrefs(normalizeUiPreferences(uiPrefs))
    }
  }, [uiPrefs])

  useEffect(() => {
    if (settings) {
      setProjectsRoot(settings.default_projects_root || '')
      setNotifPrefs({
        ...DEFAULT_NOTIFICATIONS,
        ...(settings.desktop_notifications || {}),
      })
      setSafetyPrefs({
        ...DEFAULT_SAFETY_PREFERENCES,
        ...(settings.safety_preferences || {}),
      })
      setSlashTemplates(Array.isArray(settings.slash_templates) ? settings.slash_templates : [])
      if (!pendingUiPrefsRef.current && !uiPrefs && settings.ui_preferences) {
        setLocalUiPrefs(normalizeUiPreferences(settings.ui_preferences))
      }
    }
  }, [settings, uiPrefs])

  const orderedProviders = useMemo(() => {
    const builtins = providers
      .filter((p) => p.builtin)
      .sort((a, b) => {
        const ia = BUILTIN_ORDER.indexOf(a.id)
        const ib = BUILTIN_ORDER.indexOf(b.id)
        const ra = ia === -1 ? BUILTIN_ORDER.length : ia
        const rb = ib === -1 ? BUILTIN_ORDER.length : ib
        return ra - rb
      })
    const customs = providers.filter((p) => !p.builtin)
    return [...builtins, ...customs]
  }, [providers])

  const fetchQuota = useCallback(async (id: string, refresh = false) => {
    setQuotaLoading((prev) => ({ ...prev, [id]: true }))
    try {
      const res = await api.getProviderQuota(id, refresh)
      if (!mountedRef.current) return
      setQuotaMap((prev) => ({ ...prev, [id]: res.quota }))
      quotaFetchedRef.current.add(id)
    } catch (err) {
      if (!mountedRef.current) return
      setQuotaMap((prev) => ({
        ...prev,
        [id]: {
          provider_id: id,
          status: 'error',
          windows: [],
          error: err instanceof Error ? err.message : '获取额度失败',
        },
      }))
    } finally {
      if (mountedRef.current) {
        setQuotaLoading((prev) => ({ ...prev, [id]: false }))
      }
    }
  }, [])

  // Auto-fetch quota when a signed-in CLI card is expanded
  useEffect(() => {
    if (!open || !expandedId) return
    const target = providers.find((p) => p.id === expandedId)
    if (target && target.kind === 'cli' && target.installed && target.signed_in) {
      if (!quotaFetchedRef.current.has(target.id) && !quotaLoading[target.id]) {
        quotaFetchedRef.current.add(target.id)
        void fetchQuota(target.id, false)
      }
    }
  }, [open, expandedId, providers, quotaLoading, fetchQuota])

  const startLoginPolling = useCallback(
    (providerId: string) => {
      stopLoginPolling(providerId)
      const timer = window.setInterval(() => {
        void (async () => {
          try {
            const res = await api.getProviderLoginStatus(providerId)
            if (!mountedRef.current || !openRef.current) {
              stopLoginPolling(providerId)
              return
            }
            const status = res.login
            setLoginStates((prev) => ({ ...prev, [providerId]: status }))
            if (
              status.status === 'completed' ||
              status.status === 'failed' ||
              status.status === 'expired' ||
              status.status === 'idle'
            ) {
              stopLoginPolling(providerId)
              if (status.status === 'completed') {
                quotaFetchedRef.current.add(providerId)
                await onProvidersChanged(true)
                await fetchQuota(providerId, true)
              }
            }
          } catch (err) {
            if (!mountedRef.current || !openRef.current) {
              stopLoginPolling(providerId)
              return
            }
            if (err instanceof ApiError && err.status >= 400 && err.status < 500) {
              stopLoginPolling(providerId)
              setLoginStates((prev) => ({
                ...prev,
                [providerId]: {
                  provider_id: providerId,
                  status: 'failed',
                  message: err.message,
                },
              }))
            }
          }
        })()
      }, 3000)
      pollTimersRef.current[providerId] = timer
    },
    [stopLoginPolling, onProvidersChanged, fetchQuota],
  )

  const handleStartLogin = async (providerId: string, apiKeyOverride?: string) => {
    setLoginBusy((prev) => ({ ...prev, [providerId]: true }))
    setProviderError(null)
    try {
      const payload = apiKeyOverride ? { api_key: apiKeyOverride } : undefined
      const res = await api.startProviderLogin(providerId, payload)
      if (!mountedRef.current) return
      setLoginStates((prev) => ({ ...prev, [providerId]: res.login }))
      if (apiKeyOverride && res.login.status === 'completed') {
        setCodexApiKey('')
        setCodexKeyOpen(false)
      }
      if (res.login.status === 'pending') {
        startLoginPolling(providerId)
      } else if (res.login.status === 'completed') {
        quotaFetchedRef.current.add(providerId)
        await onProvidersChanged(true)
        await fetchQuota(providerId, true)
      }
    } catch (err) {
      if (!mountedRef.current) return
      setLoginStates((prev) => ({
        ...prev,
        [providerId]: {
          provider_id: providerId,
          status: 'failed',
          message: err instanceof Error ? err.message : '启动登录失败',
        },
      }))
    } finally {
      if (mountedRef.current) {
        setLoginBusy((prev) => ({ ...prev, [providerId]: false }))
      }
    }
  }

  const handleRefreshAll = async () => {
    setRefreshingAll(true)
    setProviderError(null)
    void api
      .refreshIcons()
      .then(() => bumpIconEpoch())
      .catch(() => bumpIconEpoch())
    try {
      await onProvidersChanged(true)
      quotaFetchedRef.current.clear()
      if (expandedId) {
        const target = providers.find((p) => p.id === expandedId)
        if (target && target.kind === 'cli' && target.installed && target.signed_in) {
          quotaFetchedRef.current.add(target.id)
          await fetchQuota(target.id, true)
        }
      }
    } catch (err) {
      if (mountedRef.current) {
        setProviderError(err instanceof Error ? err.message : '刷新智能体状态失败')
      }
    } finally {
      if (mountedRef.current) setRefreshingAll(false)
    }
  }

  const handleToggleEnabled = async (p: ProviderSpec) => {
    setTogglingId(p.id)
    setProviderError(null)
    try {
      await api.updateProvider(p.id, { enabled: !p.enabled })
      await onProvidersChanged(false)
    } catch (err) {
      if (mountedRef.current) {
        setProviderError(err instanceof Error ? err.message : '切换启用状态失败')
      }
    } finally {
      if (mountedRef.current) setTogglingId(null)
    }
  }

  const getModelDraft = (p: ProviderSpec): { model: string; effort?: string } => {
    const draft = modelDrafts[p.id]
    if (draft) return draft
    return {
      model: p.default_model || p.configured_model || p.models[0] || '',
      effort: p.default_effort || '',
    }
  }

  const handleSaveDefaultModel = async (p: ProviderSpec) => {
    const draft = getModelDraft(p)
    if (!draft.model) return
    setModelSaving((prev) => ({ ...prev, [p.id]: true }))
    setProviderError(null)
    try {
      await api.updateProvider(p.id, {
        default_model: draft.model,
        default_effort: draft.effort || '',
      })
      await onProvidersChanged(false)
      if (!mountedRef.current) return
      setModelDrafts((prev) => {
        const next = { ...prev }
        delete next[p.id]
        return next
      })
      setModelSavedFlash((prev) => ({ ...prev, [p.id]: true }))
      scheduleFlashReset(() => {
        setModelSavedFlash((prev) => ({ ...prev, [p.id]: false }))
      })
    } catch (err) {
      if (mountedRef.current) {
        setProviderError(err instanceof Error ? err.message : '保存默认模型失败')
      }
    } finally {
      if (mountedRef.current) {
        setModelSaving((prev) => ({ ...prev, [p.id]: false }))
      }
    }
  }

  const runTest = async (id: string) => {
    setTestingId(id)
    try {
      const res = await api.testProvider(id)
      if (!mountedRef.current) return
      setTestResults((prev) => ({ ...prev, [id]: res }))
    } catch (err) {
      if (!mountedRef.current) return
      setTestResults((prev) => ({
        ...prev,
        [id]: { ok: false, error: err instanceof Error ? err.message : '测试失败' },
      }))
    } finally {
      if (mountedRef.current) setTestingId(null)
    }
  }

  const handleFetchSavedModels = async (p: ProviderSpec) => {
    setFetchingSavedId(p.id)
    setSavedFetchMsg((prev) => {
      const next = { ...prev }
      delete next[p.id]
      return next
    })
    try {
      const res = await api.fetchProviderModels(p.id, {
        base_url: p.config?.base_url || undefined,
      })
      if (!mountedRef.current) return
      if (res.ok && res.models.length > 0) {
        const uniqueModels = Array.from(new Set(res.models.map((m) => m.trim()).filter(Boolean)))
        await api.updateProvider(p.id, {
          models: uniqueModels,
          ...(p.default_model ? {} : { default_model: uniqueModels[0] }),
        })
        await onProvidersChanged(false)
        setSavedFetchMsg((prev) => ({
          ...prev,
          [p.id]: { ok: true, text: `已同步 ${uniqueModels.length} 个模型` },
        }))
      } else {
        setSavedFetchMsg((prev) => ({
          ...prev,
          [p.id]: { ok: false, text: '未拉取到可用模型' },
        }))
      }
    } catch (err) {
      if (!mountedRef.current) return
      setSavedFetchMsg((prev) => ({
        ...prev,
        [p.id]: { ok: false, text: err instanceof Error ? err.message : '拉取模型失败' },
      }))
    } finally {
      if (mountedRef.current) setFetchingSavedId(null)
    }
  }

  const handleDeleteCustom = async (p: ProviderSpec) => {
    setProviderError(null)
    try {
      await api.deleteProvider(p.id)
      setConfirmDeleteId(null)
      if (expandedId === p.id) setExpandedId(null)
      await onProvidersChanged(false)
    } catch (err) {
      if (mountedRef.current) {
        setProviderError(err instanceof Error ? err.message : '删除智能体失败')
      }
    }
  }

  // Inline custom provider form helpers
  const openNewForm = () => {
    setEditingId(null)
    setKind('openai_api')
    setName('')
    setBaseUrl('')
    setApiKey('')
    setModel('')
    setModelsText('')
    setReadOnlyTools(true)
    setCliPath('')
    setArgsTemplate('-p "{prompt}" --model {model}')
    setFormError(null)
    setFormModelsMsg(null)
    setShowForm(true)
    window.setTimeout(() => formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 40)
  }

  const openEditForm = (p: ProviderSpec) => {
    setEditingId(p.id)
    setKind(p.kind)
    setName(p.name)
    setBaseUrl(p.config?.base_url || '')
    setApiKey('')
    setModel(p.default_model || '')
    setModelsText((p.models || []).join(', '))
    const rawTools = p.config?.read_only_tools
    setReadOnlyTools(Array.isArray(rawTools) ? rawTools.length > 0 : Boolean(rawTools ?? true))
    setCliPath(p.config?.cli_path || '')
    const rawArgs = p.config?.args_template
    setArgsTemplate(
      Array.isArray(rawArgs) ? rawArgs.join(' ') : rawArgs || '-p "{prompt}" --model {model}',
    )
    setFormError(null)
    setFormModelsMsg(null)
    setShowForm(true)
    window.setTimeout(() => formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 40)
  }

  const applyTemplate = (tpl: QuickTemplate) => {
    setKind(tpl.kind)
    setName(tpl.name)
    setBaseUrl(tpl.base_url)
    setModel(tpl.model)
    setModelsText(tpl.model)
    setFormModelsMsg(null)
    setFormError(null)
  }

  const handleFetchFormModels = async () => {
    if (!baseUrl.trim()) {
      setFormError('请先填写 Base URL 再拉取模型列表')
      return
    }
    setFetchingFormModels(true)
    setFormError(null)
    setFormModelsMsg(null)
    try {
      const res = await api.fetchProviderModels(editingId, {
        base_url: baseUrl.trim(),
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
      })
      if (!mountedRef.current) return
      if (res.ok && res.models.length > 0) {
        const unique = Array.from(new Set(res.models.map((m) => m.trim()).filter(Boolean)))
        setModelsText(unique.join(', '))
        if (!model.trim()) setModel(unique[0])
        setFormModelsMsg({ ok: true, text: `已拉取 ${unique.length} 个模型` })
      } else {
        setFormModelsMsg({ ok: false, text: '接口未返回模型列表' })
      }
    } catch (err) {
      if (!mountedRef.current) return
      setFormModelsMsg({
        ok: false,
        text: err instanceof Error ? err.message : '拉取模型列表失败',
      })
    } finally {
      if (mountedRef.current) setFetchingFormModels(false)
    }
  }

  const saveForm = async () => {
    if (!name.trim()) {
      setFormError('请输入智能体名称')
      return
    }
    if (kind !== 'custom_cli' && !baseUrl.trim()) {
      setFormError('请输入 API Base URL')
      return
    }
    if (kind === 'custom_cli' && !cliPath.trim()) {
      setFormError('请输入 CLI 可执行文件路径')
      return
    }

    const modelsList = modelsText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    if (model.trim() && !modelsList.includes(model.trim())) {
      modelsList.unshift(model.trim())
    }

    const config: Record<string, unknown> =
      kind === 'custom_cli'
        ? { cli_path: cliPath.trim(), args_template: argsTemplate.trim() }
        : {
            base_url: baseUrl.trim(),
            read_only_tools: readOnlyTools ? ['read_file', 'list_dir', 'search_text'] : [],
            ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
          }

    const payload: Record<string, unknown> = {
      name: name.trim(),
      kind,
      default_model: model.trim() || modelsList[0] || '',
      models: modelsList,
      enabled: true,
      config,
    }

    setSavingForm(true)
    setFormError(null)
    try {
      if (editingId) {
        await api.updateProvider(editingId, payload)
      } else {
        await api.createProvider(payload)
      }
      await onProvidersChanged(false)
      if (!mountedRef.current) return
      setShowForm(false)
      setEditingId(null)
    } catch (err) {
      if (mountedRef.current) {
        setFormError(err instanceof Error ? err.message : '保存失败')
      }
    } finally {
      if (mountedRef.current) setSavingForm(false)
    }
  }

  // General settings handlers
  const handlePickProjectsRoot = async () => {
    const picker = window.councilDesktop?.pickDirectory
    if (!picker) return
    try {
      const chosen = await picker()
      if (chosen && mountedRef.current) {
        setProjectsRoot(chosen)
      }
    } catch (err) {
      if (mountedRef.current) {
        setGeneralError(err instanceof Error ? err.message : '选择目录失败')
      }
    }
  }

  const handleSaveProjectsRoot = async () => {
    setSavingRoot(true)
    setGeneralError(null)
    try {
      const res = await api.updateSettings({ default_projects_root: projectsRoot.trim() })
      if (!mountedRef.current) return
      onSettingsChanged(res.settings)
      setRootSavedFlash(true)
      scheduleFlashReset(() => setRootSavedFlash(false))
    } catch (err) {
      if (mountedRef.current) {
        setGeneralError(err instanceof Error ? err.message : '保存默认目录失败')
      }
    } finally {
      if (mountedRef.current) setSavingRoot(false)
    }
  }

  const handleToggleNotif = async (key: keyof DesktopNotificationPrefs) => {
    const previous = notifPrefs
    const next: DesktopNotificationPrefs = { ...previous, [key]: !previous[key] }
    setNotifPrefs(next)
    setNotifSaving(true)
    setGeneralError(null)
    try {
      const res = await api.updateSettings({ desktop_notifications: next })
      if (!mountedRef.current) return
      onSettingsChanged(res.settings)
    } catch (err) {
      if (!mountedRef.current) return
      setNotifPrefs(previous)
      setGeneralError(err instanceof Error ? err.message : '保存通知设置失败')
    } finally {
      if (mountedRef.current) setNotifSaving(false)
    }
  }

  const updateUiPrefs = useCallback(
    (patch: Partial<UiPreferences>) => {
      setGeneralError(null)
      setLocalUiPrefs((prev) => {
        const next = normalizeUiPreferences({ ...prev, ...patch })
        if (onChangeUiPrefs) {
          onChangeUiPrefs(next)
        } else {
          applyUiPreferences(next)
        }
        pendingUiPrefsRef.current = next
        if (uiPrefsDebounceRef.current !== null) {
          window.clearTimeout(uiPrefsDebounceRef.current)
        }
        uiPrefsDebounceRef.current = window.setTimeout(() => {
          uiPrefsDebounceRef.current = null
          const toSave = pendingUiPrefsRef.current
          if (!toSave) return
          pendingUiPrefsRef.current = null
          void api
            .updateSettings({ ui_preferences: toSave })
            .then((res) => {
              if (mountedRef.current) {
                onSettingsChangedRef.current(res.settings)
              }
            })
            .catch((err) => {
              if (mountedRef.current) {
                setGeneralError(err instanceof Error ? err.message : '保存界面偏好失败')
              }
            })
        }, 300)
        return next
      })
    },
    [onChangeUiPrefs],
  )

  const handleResetTypography = () => {
    updateUiPrefs({
      font_family: DEFAULT_UI_PREFERENCES.font_family,
      msg_font_size: DEFAULT_UI_PREFERENCES.msg_font_size,
      code_font_size: DEFAULT_UI_PREFERENCES.code_font_size,
      density: DEFAULT_UI_PREFERENCES.density,
      chat_max_width: DEFAULT_UI_PREFERENCES.chat_max_width,
      zoom_percent: DEFAULT_UI_PREFERENCES.zoom_percent,
    })
  }

  const handleToggleSafety = async (key: keyof SafetyPreferences) => {
    const previous = safetyPrefs
    const next: SafetyPreferences = { ...previous, [key]: !previous[key] }
    setSafetyPrefs(next)
    setSafetySaving(true)
    setGeneralError(null)
    try {
      const res = await api.updateSettings({ safety_preferences: next })
      if (!mountedRef.current) return
      onSettingsChanged(res.settings)
    } catch (err) {
      if (!mountedRef.current) return
      setSafetyPrefs(previous)
      setGeneralError(err instanceof Error ? err.message : '保存安全护栏设置失败')
    } finally {
      if (mountedRef.current) setSafetySaving(false)
    }
  }

  const handleAddSlashTemplate = async () => {
    const cleanCmd = slashCommand.trim().replace(/^\/+/, '').toLowerCase()
    const cleanLabel = slashLabel.trim()
    const cleanPrompt = slashPrompt.trim()
    if (!SLASH_COMMAND_RE.test(cleanCmd)) {
      setSlashError('指令名仅支持小写字母、数字、- 和 _，长度 1–24 位')
      return
    }
    const builtinSet = new Set(BUILTIN_SLASH_COMMANDS.map((c) => c.command.replace(/^\//, '').toLowerCase()))
    if (builtinSet.has(cleanCmd)) {
      setSlashError(`/${cleanCmd} 为内置指令，请换一个名称`)
      return
    }
    if (slashTemplates.some((t) => t.command.replace(/^\//, '').toLowerCase() === cleanCmd)) {
      setSlashError(`指令 /${cleanCmd} 已存在`)
      return
    }
    if (!cleanLabel) {
      setSlashError('请输入指令标题')
      return
    }
    if (!cleanPrompt) {
      setSlashError('请输入指令提示词内容')
      return
    }

    const newItem: SlashTemplate = {
      id: `tpl_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
      command: cleanCmd,
      label: cleanLabel,
      description: cleanLabel,
      prompt: cleanPrompt,
    }
    const previous = slashTemplates
    const next = [...previous, newItem]
    setSlashTemplates(next)
    setSlashSaving(true)
    setSlashError(null)
    try {
      const res = await api.updateSettings({ slash_templates: next })
      if (!mountedRef.current) return
      onSettingsChanged(res.settings)
      setSlashCommand('')
      setSlashLabel('')
      setSlashPrompt('')
    } catch (err) {
      if (!mountedRef.current) return
      setSlashTemplates(previous)
      setSlashError(err instanceof Error ? err.message : '保存快捷指令模板失败')
    } finally {
      if (mountedRef.current) setSlashSaving(false)
    }
  }

  const handleDeleteSlashTemplate = async (id: string) => {
    const previous = slashTemplates
    const next = previous.filter((item) => item.id !== id)
    setSlashTemplates(next)
    setSlashSaving(true)
    setSlashError(null)
    try {
      const res = await api.updateSettings({ slash_templates: next })
      if (!mountedRef.current) return
      onSettingsChanged(res.settings)
    } catch (err) {
      if (!mountedRef.current) return
      setSlashTemplates(previous)
      setSlashError(err instanceof Error ? err.message : '删除快捷指令模板失败')
    } finally {
      if (mountedRef.current) setSlashSaving(false)
    }
  }

  const renderTestResult = (id: string) => {
    const res = testResults[id]
    if (!res) return null
    return (
      <div
        className="mt-2 px-3 py-2 rounded-xl border text-[12px] flex items-start gap-2"
        style={{
          background: res.ok ? 'var(--bg-surface)' : 'var(--red-soft)',
          borderColor: res.ok ? 'var(--border-strong)' : 'transparent',
          color: res.ok ? 'var(--text-primary)' : 'var(--red)',
        }}
      >
        {res.ok ? (
          <CheckCircle2 size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--accent)' }} />
        ) : (
          <XCircle size={14} className="mt-0.5 shrink-0" />
        )}
        <div className="min-w-0 break-words">
          {res.ok ? (
            <>
              连接成功
              {res.latency_ms ? ` · ${res.latency_ms}ms` : ''}
              {res.model ? ` · ${res.model}` : ''}
              {res.reply ? <div className="opacity-75 mt-0.5 truncate">{res.reply}</div> : null}
            </>
          ) : (
            <span>{res.error || '连接失败'}</span>
          )}
        </div>
      </div>
    )
  }

  const renderQuotaSection = (p: ProviderSpec) => {
    const quota = quotaMap[p.id] ?? p.quota ?? null
    const loading = Boolean(quotaLoading[p.id])

    return (
      <div
        className="rounded-xl border p-3 space-y-2.5"
        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-[12.5px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              订阅剩余额度
            </span>
            {quota?.plan && (
              <span
                className="px-2 py-0.5 rounded-full text-[10.5px] font-semibold"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
              >
                {quota.plan}
              </span>
            )}
          </div>
          <button
            type="button"
            disabled={loading || !p.signed_in}
            onClick={() => void fetchQuota(p.id, true)}
            aria-label={`刷新 ${p.name} 额度`}
            className="council-btn-surface inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11.5px] cursor-pointer"
            style={{ color: 'var(--text-secondary)' }}
          >
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
            刷新额度
          </button>
        </div>

        {loading && !quota ? (
          <div className="flex items-center gap-2 text-[12px] py-1" style={{ color: 'var(--text-muted)' }}>
            <Loader2 size={13} className="animate-spin" />
            正在查询订阅额度...
          </div>
        ) : !p.signed_in || quota?.status === 'signed_out' ? (
          <p className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
            请先完成登录以查看订阅剩余额度。
          </p>
        ) : quota?.status === 'unsupported' ? (
          <p className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
            {quota.error || '当前智能体暂不支持自动查询订阅额度。'}
          </p>
        ) : quota?.status === 'error' ? (
          <p className="text-[12px]" style={{ color: 'var(--amber)' }}>
            {quota.error || '暂时无法获取额度信息，可稍后点击刷新重试。'}
          </p>
        ) : quota && quota.windows.length > 0 ? (
          <div className="space-y-2.5">
            {quota.windows.map((w: QuotaWindow, idx: number) => {
              const pct = Math.max(0, Math.min(100, Number(w.remaining_percent) || 0))
              const color = quotaBarColor(pct)
              const resetText = formatResetTime(w.resets_at)
              return (
                <div key={`${w.label}-${w.model || idx}`} className="space-y-1">
                  <div className="flex items-center justify-between gap-2 text-[12px]">
                    <div className="min-w-0 flex items-center gap-1.5">
                      <span className="font-medium truncate" style={{ color: 'var(--text-primary)' }}>
                        {w.label}
                      </span>
                      {w.model && (
                        <span
                          className="px-1.5 py-[1px] rounded text-[10px] font-mono shrink-0"
                          style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                        >
                          {w.model}
                        </span>
                      )}
                    </div>
                    <span className="font-mono font-semibold shrink-0" style={{ color }}>
                      {Math.round(pct)}% 剩余
                    </span>
                  </div>
                  <div
                    className="h-2 w-full rounded-full overflow-hidden"
                    style={{ background: 'var(--bg-chip)' }}
                    role="progressbar"
                    aria-valuenow={Math.round(pct)}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-label={w.label}
                  >
                    <div
                      className="h-full rounded-full transition-all duration-300"
                      style={{ width: `${pct}%`, background: color }}
                    />
                  </div>
                  {resetText && (
                    <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                      {resetText}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        ) : (
          <p className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
            已连接，暂无可显示的额度窗口。
          </p>
        )}
      </div>
    )
  }

  const renderCliDrawer = (p: ProviderSpec) => {
    const login = loginStates[p.id]
    const isLoggingIn = Boolean(loginBusy[p.id]) || login?.status === 'pending'
    const draft = getModelDraft(p)
    const isCodex = p.id.toLowerCase() === 'codex'

    return (
      <div
        className="mt-3 pt-3 border-t space-y-3"
        style={{ borderColor: 'var(--border-subtle)' }}
      >
        {/* 登录与授权区 */}
        <div
          className="rounded-xl border p-3 space-y-2.5"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-[12.5px] font-semibold">登录与授权</span>
              <span
                className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10.5px] font-medium border"
                style={{
                  background: 'var(--bg-elevated)',
                  borderColor: 'var(--border-subtle)',
                  color: !p.installed ? 'var(--text-muted)' : 'var(--text-secondary)',
                }}
              >
                <span
                  className="inline-block w-1.5 h-1.5 rounded-full shrink-0"
                  style={{
                    background: !p.installed
                      ? 'var(--text-muted)'
                      : p.signed_in
                        ? 'var(--accent)'
                        : 'var(--amber)',
                  }}
                />
                {!p.installed ? '未安装' : p.signed_in ? '已登录' : '未登录'}
              </span>
              {p.auth_method && (
                <span
                  className="px-1.5 py-[1px] rounded text-[10.5px] font-mono"
                  style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                >
                  {p.auth_method}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={!p.installed || isLoggingIn}
                onClick={() => void handleStartLogin(p.id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-semibold cursor-pointer ${
                  p.signed_in ? 'council-btn-surface' : 'council-btn-primary'
                }`}
              >
                {isLoggingIn ? <Loader2 size={12} className="animate-spin" /> : <LogIn size={12} />}
                {isLoggingIn ? '等待授权...' : p.signed_in ? '重新登录' : '一键登录'}
              </button>
            </div>
          </div>

          {login && login.status !== 'idle' && (
            <div
              className="px-2.5 py-2 rounded-lg border text-[12px] space-y-1"
              style={{
                background:
                  login.status === 'failed' || login.status === 'expired'
                    ? 'var(--red-soft)'
                    : login.status === 'pending'
                      ? 'var(--blue-soft)'
                      : 'var(--bg-elevated)',
                borderColor:
                  login.status === 'completed' ? 'var(--border-strong)' : 'transparent',
                color:
                  login.status === 'failed' || login.status === 'expired'
                    ? 'var(--red)'
                    : login.status === 'pending'
                      ? 'var(--blue)'
                      : 'var(--text-primary)',
              }}
            >
              <div className="flex items-center gap-1.5">
                {login.status === 'pending' && <Loader2 size={12} className="animate-spin shrink-0" />}
                {login.status === 'completed' && (
                  <CheckCircle2 size={12} className="shrink-0" style={{ color: 'var(--accent)' }} />
                )}
                {(login.status === 'failed' || login.status === 'expired') && (
                  <XCircle size={12} className="shrink-0" />
                )}
                <span>
                  {login.message ||
                    (login.status === 'pending'
                      ? '请在弹出的浏览器或终端中完成授权登录...'
                      : login.status === 'completed'
                        ? '登录成功，已刷新模型与额度'
                        : login.status === 'expired'
                          ? '登录会话已过期，请重试'
                          : '登录失败')}
                </span>
              </div>
              {login.command && (
                <code
                  className="block px-2 py-1 rounded text-[11px] font-mono break-all"
                  style={{ background: 'rgba(0,0,0,0.06)' }}
                >
                  {login.command}
                </code>
              )}
            </div>
          )}

          {isCodex && (
            <div className="pt-1">
              <button
                type="button"
                onClick={() => setCodexKeyOpen((v) => !v)}
                className="text-[11.5px] font-medium cursor-pointer hover:underline"
                style={{ color: 'var(--text-secondary)' }}
              >
                {codexKeyOpen ? '收起 API Key 登录' : '改用 OpenAI API Key 登录'}
              </button>
              {codexKeyOpen && (
                <div className="mt-2 flex items-center gap-2">
                  <input
                    type="password"
                    value={codexApiKey}
                    onChange={(e) => setCodexApiKey(e.target.value)}
                    placeholder="sk-..."
                    autoComplete="off"
                    className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg border text-[12px] font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                  <button
                    type="button"
                    disabled={!codexApiKey.trim() || !p.installed || isLoggingIn}
                    onClick={() => void handleStartLogin('codex', codexApiKey.trim())}
                    className="council-btn-primary px-3 py-1.5 rounded-lg text-[12px] font-semibold shrink-0 cursor-pointer"
                  >
                    提交 Key 登录
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        {/* 订阅剩余额度区 */}
        {renderQuotaSection(p)}

        {/* 可用模型与默认模型 */}
        <div
          className="rounded-xl border p-3 space-y-2.5"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <span className="text-[12.5px] font-semibold">可用模型与默认模型</span>
            {p.configured_model && p.configured_model !== p.default_model && (
              <span className="text-[11px] font-mono" style={{ color: 'var(--text-muted)' }}>
                CLI 配置默认：{p.configured_model}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap">
            <div className="flex-1 min-w-0">
              <SettingsModelPicker
                provider={p}
                value={draft}
                disabled={p.models.length === 0 && !draft.model}
                onChange={(next) =>
                  setModelDrafts((prev) => ({ ...prev, [p.id]: next }))
                }
              />
            </div>
            <button
              type="button"
              disabled={!draft.model || Boolean(modelSaving[p.id])}
              onClick={() => void handleSaveDefaultModel(p)}
              className="council-btn-surface inline-flex items-center gap-1 px-3 h-[40px] rounded-xl text-[12px] font-medium shrink-0 cursor-pointer"
              style={
                modelSavedFlash[p.id]
                  ? { borderColor: 'var(--ink)', color: 'var(--text-primary)' }
                  : undefined
              }
            >
              {modelSaving[p.id] ? (
                <Loader2 size={12} className="animate-spin" />
              ) : modelSavedFlash[p.id] ? (
                <Check size={12} />
              ) : null}
              {modelSavedFlash[p.id] ? '已保存' : '保存默认模型'}
            </button>
          </div>

          <p className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
            共 {countUniqueProviderModels(p)} 个可用模型 · 悬停模型或使用底部栏切换推理强度
          </p>
        </div>

        {/* 测试连接 */}
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            disabled={testingId !== null || !p.installed}
            onClick={() => void runTest(p.id)}
            className="council-btn-surface inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-medium cursor-pointer"
          >
            {testingId === p.id ? <Loader2 size={12} className="animate-spin" /> : <Zap size={12} />}
            测试连接
          </button>
        </div>
        {renderTestResult(p.id)}
      </div>
    )
  }

  const renderCustomDrawer = (p: ProviderSpec) => {
    const fetchMsg = savedFetchMsg[p.id]
    const isApi = p.kind === 'openai_api' || p.kind === 'anthropic_api'
    const draft = getModelDraft(p)

    return (
      <div
        className="mt-3 pt-3 border-t space-y-2.5"
        style={{ borderColor: 'var(--border-subtle)' }}
      >
        <div
          className="rounded-xl border p-3 space-y-2 text-[12px]"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
        >
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <span className="font-mono break-all" style={{ color: 'var(--text-secondary)' }}>
              {p.kind === 'custom_cli' ? p.config?.cli_path || '—' : p.config?.base_url || '—'}
            </span>
            {p.config?.api_key_set && (
              <span
                className="px-2 py-0.5 rounded-full text-[10.5px] font-mono shrink-0"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
              >
                Key ****{p.config.api_key_suffix || ''}
              </span>
            )}
          </div>
          {p.kind === 'custom_cli' && p.config?.args_template && (
            <div className="font-mono text-[11px]" style={{ color: 'var(--text-muted)' }}>
              参数模板：{Array.isArray(p.config.args_template) ? p.config.args_template.join(' ') : p.config.args_template}
            </div>
          )}
          {p.models.length > 0 ? (
            <div className="space-y-1.5 pt-0.5">
              <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap">
                <div className="flex-1 min-w-0">
                  <SettingsModelPicker
                    provider={p}
                    value={draft}
                    onChange={(next) =>
                      setModelDrafts((prev) => ({ ...prev, [p.id]: next }))
                    }
                  />
                </div>
                <button
                  type="button"
                  disabled={!draft.model || Boolean(modelSaving[p.id])}
                  onClick={() => void handleSaveDefaultModel(p)}
                  className="council-btn-surface inline-flex items-center gap-1 px-3 h-[40px] rounded-xl text-[12px] font-medium shrink-0 cursor-pointer"
                  style={
                    modelSavedFlash[p.id]
                      ? { borderColor: 'var(--ink)', color: 'var(--text-primary)' }
                      : undefined
                  }
                >
                  {modelSaving[p.id] ? (
                    <Loader2 size={12} className="animate-spin" />
                  ) : modelSavedFlash[p.id] ? (
                    <Check size={12} />
                  ) : null}
                  {modelSavedFlash[p.id] ? '已保存' : '保存默认模型'}
                </button>
              </div>
              <p className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                共 {countUniqueProviderModels(p)} 个可用模型 · 悬停模型或使用底部栏切换推理强度
              </p>
            </div>
          ) : (
            <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
              默认模型：<span className="font-mono">{p.default_model || '—'}</span>
            </div>
          )}
        </div>

        <div className="flex items-center flex-wrap gap-2">
          {isApi && (
            <button
              type="button"
              disabled={fetchingSavedId === p.id}
              onClick={() => void handleFetchSavedModels(p)}
              className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer"
            >
              {fetchingSavedId === p.id ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <RefreshCw size={12} />
              )}
              拉取模型
            </button>
          )}
          <button
            type="button"
            onClick={() => openEditForm(p)}
            className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer"
          >
            <Edit3 size={12} />
            编辑
          </button>
          <button
            type="button"
            disabled={testingId !== null}
            onClick={() => void runTest(p.id)}
            className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer"
          >
            {testingId === p.id ? <Loader2 size={12} className="animate-spin" /> : <Zap size={12} />}
            测试连接
          </button>
          {confirmDeleteId === p.id ? (
            <div className="inline-flex items-center gap-1.5 ml-auto">
              <button
                type="button"
                onClick={() => void handleDeleteCustom(p)}
                className="px-2.5 py-1.5 rounded-lg text-[12px] font-semibold cursor-pointer"
                style={{ background: 'var(--red)', color: '#fff' }}
              >
                确认删除
              </button>
              <button
                type="button"
                onClick={() => setConfirmDeleteId(null)}
                className="px-2 py-1.5 rounded-lg border text-[12px] cursor-pointer"
                style={{ borderColor: 'var(--border-subtle)' }}
              >
                取消
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setConfirmDeleteId(p.id)}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[12px] cursor-pointer hover:bg-[var(--red-soft)] ml-auto"
              style={{ borderColor: 'var(--border-subtle)', color: 'var(--red)' }}
            >
              <Trash2 size={12} />
              删除
            </button>
          )}
        </div>

        {fetchMsg && (
          <div
            className="px-2.5 py-1.5 rounded-lg border text-[12px]"
            style={{
              background: fetchMsg.ok ? 'var(--bg-elevated)' : 'var(--red-soft)',
              borderColor: fetchMsg.ok ? 'var(--border-strong)' : 'transparent',
              color: fetchMsg.ok ? 'var(--text-primary)' : 'var(--red)',
            }}
          >
            {fetchMsg.text}
          </div>
        )}
        {renderTestResult(p.id)}
      </div>
    )
  }

  const navItems: Array<{ id: SettingsTab; label: string; icon: typeof Bot }> = [
    { id: 'agents', label: '智能体与模型', icon: Bot },
    { id: 'appearance', label: '外观与排版', icon: Palette },
    { id: 'general', label: '通用与安全', icon: SlidersHorizontal },
    { id: 'templates', label: '团队模板', icon: LayoutGrid },
  ]

  const notificationItems: Array<{
    key: keyof Omit<DesktopNotificationPrefs, 'enabled'>
    title: string
    desc: string
  }> = [
    { key: 'questions', title: '待回答与审批提醒', desc: '当智能体请求你的确认、决策或审批时推送通知' },
    { key: 'health', title: '异常与离线提醒', desc: '当驱动调用失败、登录过期或额度告急时提醒' },
    { key: 'conflicts', title: 'Git 冲突提醒', desc: '当并行工作树合并出现冲突需要处理时提醒' },
    { key: 'unattended_done', title: '后台任务完成提醒', desc: '当无人值守的长任务执行完成时通知' },
  ]

  const safetyItems: Array<{
    key: keyof SafetyPreferences
    title: string
    desc: string
  }> = [
    {
      key: 'auto_checkpoint_before_write',
      title: '改代码前自动创建隐藏 Git 快照',
      desc: '智能体写入工作区文件前自动保存可回滚检查点，避免误改难恢复。',
    },
    {
      key: 'auto_checkpoint_before_unattended',
      title: '开启无人值守前自动创建快照',
      desc: '启动长时间自动协作任务前保存基线状态，便于随时一键回退。',
    },
    {
      key: 'dangerous_command_guard',
      title: '危险命令安全护栏',
      desc: '拦截或二次确认高风险终端操作（如递归强删、覆盖历史提交等）。',
    },
  ]

  const previewFontStack = FONT_FAMILY_STACKS[localUiPrefs.font_family]
  const previewGap =
    localUiPrefs.density === 'compact' ? '8px' : localUiPrefs.density === 'spacious' ? '16px' : '12px'
  const previewLineHeight =
    localUiPrefs.density === 'compact' ? 1.58 : localUiPrefs.density === 'spacious' ? 1.82 : 1.7
  const previewWidthPct =
    localUiPrefs.chat_max_width === 'standard'
      ? '68%'
      : localUiPrefs.chat_max_width === 'wide'
        ? '84%'
        : '100%'

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="设置"
      subtitle="管理智能体、外观排版、安全护栏与团队模板"
      maxWidth={860}
    >
      <div className="flex flex-col sm:flex-row gap-5 min-h-[480px] text-[13px]">
        {/* Left vertical navigation */}
        <nav
          role="tablist"
          aria-orientation="vertical"
          aria-label="设置分类"
          className="flex sm:flex-col gap-1 sm:w-[172px] shrink-0 overflow-x-auto pb-2 sm:pb-0 sm:pr-4 border-b sm:border-b-0 sm:border-r"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          {navItems.map((item) => {
            const Icon = item.icon
            const selected = activeTab === item.id
            return (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveTab(item.id)}
                className={`inline-flex items-center gap-2.5 px-3 py-2 rounded-xl text-[13px] whitespace-nowrap text-left transition-colors cursor-pointer border ${
                  selected
                    ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)] font-semibold border-[var(--border-subtle)] shadow-[var(--shadow-xs)]'
                    : 'bg-transparent text-[var(--text-secondary)] font-medium border-transparent hover:bg-[var(--bg-hover)]'
                }`}
              >
                <Icon size={15} className="shrink-0" />
                <span>{item.label}</span>
              </button>
            )
          })}
        </nav>

        {/* Right content panel */}
        <div className="flex-1 min-w-0">
          {activeTab === 'agents' && (
            <div className="space-y-3.5" role="tabpanel">
              {/* Top toolbar */}
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={openNewForm}
                    className="council-btn-surface inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-medium cursor-pointer"
                  >
                    <Plus size={14} />
                    添加智能体
                  </button>
                  <button
                    type="button"
                    disabled={refreshingAll}
                    onClick={() => void handleRefreshAll()}
                    className="council-btn-surface inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-medium cursor-pointer"
                    style={{ color: 'var(--text-secondary)' }}
                  >
                    <RefreshCw size={13} className={refreshingAll ? 'animate-spin' : ''} />
                    刷新
                  </button>
                </div>
                <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
                  共 {orderedProviders.length} 个智能体
                </span>
              </div>

              {providerError && (
                <div
                  className="px-3 py-2 rounded-xl text-[12px]"
                  style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                >
                  {providerError}
                </div>
              )}

              {/* Provider cards stack */}
              <div className="space-y-2.5">
                {orderedProviders.map((p) => {
                  const isExpanded = expandedId === p.id
                  const subtitle = providerSubtitle(p)
                  const plan = quotaMap[p.id]?.plan || p.quota?.plan

                  return (
                    <div
                      key={p.id}
                      className="rounded-2xl border px-4 py-3.5 transition-colors"
                      style={{
                        background: isExpanded ? 'var(--bg-elevated)' : 'var(--bg-surface)',
                        borderColor: isExpanded ? 'var(--border-strong)' : 'var(--border-subtle)',
                        boxShadow: 'var(--shadow-sm)',
                      }}
                    >
                      <div className="flex items-center gap-3.5">
                        <button
                          type="button"
                          onClick={() => setExpandedId(isExpanded ? null : p.id)}
                          className="flex items-center gap-3.5 min-w-0 flex-1 text-left cursor-pointer"
                        >
                          <ProviderBadge provider={p} />
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2 min-w-0">
                              <span
                                className="text-[14px] font-semibold truncate"
                                style={{ color: 'var(--text-primary)' }}
                              >
                                {p.name}
                              </span>
                              {plan && (
                                <span
                                  className="px-1.5 py-[1px] rounded-full text-[10px] font-semibold shrink-0"
                                  style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                                >
                                  {plan}
                                </span>
                              )}
                              {!p.builtin && (
                                <span
                                  className="px-1.5 py-[1px] rounded text-[10px] font-mono shrink-0"
                                  style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                                >
                                  {p.kind === 'custom_cli' ? 'CLI' : 'API'}
                                </span>
                              )}
                            </div>
                            <div
                              className="text-[12.5px] mt-0.5 truncate flex items-center gap-1.5"
                              style={{ color: 'var(--text-secondary)' }}
                            >
                              {p.kind === 'cli' && (
                                <span
                                  className="inline-block w-1.5 h-1.5 rounded-full shrink-0"
                                  style={{
                                    background: !p.installed
                                      ? 'var(--text-muted)'
                                      : p.signed_in
                                        ? 'var(--accent)'
                                        : 'var(--amber)',
                                  }}
                                />
                              )}
                              <span className="truncate">{subtitle}</span>
                            </div>
                          </div>
                        </button>

                        <div className="flex items-center gap-2 shrink-0">
                          <ToggleSwitch
                            checked={p.enabled}
                            disabled={togglingId === p.id}
                            label={`启用 ${p.name}`}
                            onChange={() => void handleToggleEnabled(p)}
                          />
                          <button
                            type="button"
                            aria-label={`${isExpanded ? '收起' : '展开'} ${p.name}`}
                            aria-expanded={isExpanded}
                            onClick={() => setExpandedId(isExpanded ? null : p.id)}
                            className="p-1.5 rounded-lg cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                            style={{ color: 'var(--text-secondary)' }}
                          >
                            {isExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                          </button>
                        </div>
                      </div>

                      {isExpanded && (p.kind === 'cli' ? renderCliDrawer(p) : renderCustomDrawer(p))}
                    </div>
                  )
                })}
              </div>

              {/* Inline Add / Edit Custom Agent Form */}
              {showForm && (
                <section
                  ref={formRef}
                  className="rounded-2xl border p-4 space-y-3"
                  style={{ background: 'var(--bg-elevated)', borderColor: 'var(--ink)' }}
                >
                  <div className="flex items-center justify-between">
                    <h3 className="text-[13.5px] font-semibold">
                      {editingId ? '编辑自定义智能体' : '添加自定义智能体'}
                    </h3>
                    <button
                      type="button"
                      onClick={() => {
                        setShowForm(false)
                        setEditingId(null)
                      }}
                      className="text-[12px] cursor-pointer hover:underline"
                      style={{ color: 'var(--text-secondary)' }}
                    >
                      收起
                    </button>
                  </div>

                  {formError && (
                    <div
                      className="px-3 py-1.5 rounded-lg text-[12px]"
                      style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                    >
                      {formError}
                    </div>
                  )}

                  {/* Quick Fill Templates */}
                  <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
                    <span style={{ color: 'var(--text-muted)' }}>快捷填充：</span>
                    {API_TEMPLATES.map((tpl) => (
                      <button
                        key={tpl.name}
                        type="button"
                        onClick={() => applyTemplate(tpl)}
                        className="px-2 py-0.5 rounded-md border cursor-pointer hover:bg-[var(--bg-hover)]"
                        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                      >
                        {tpl.name}
                      </button>
                    ))}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[12.5px]">
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>协议类型</span>
                      <select
                        value={kind}
                        onChange={(e) => setKind(e.target.value as ProviderKind)}
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      >
                        <option value="openai_api">OpenAI 兼容 API</option>
                        <option value="anthropic_api">Anthropic 兼容 API</option>
                        <option value="custom_cli">自定义 CLI 模板</option>
                      </select>
                    </label>

                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>显示名称</span>
                      <input
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        placeholder="例如：DeepSeek Reasoner"
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      />
                    </label>
                  </div>

                  {kind === 'custom_cli' ? (
                    <div className="space-y-2.5 text-[12.5px]">
                      <label className="block space-y-1">
                        <span style={{ color: 'var(--text-secondary)' }}>CLI 可执行路径</span>
                        <input
                          value={cliPath}
                          onChange={(e) => setCliPath(e.target.value)}
                          placeholder="例如：C:\tools\my-agent.exe"
                          className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                        />
                      </label>
                      <label className="block space-y-1">
                        <span style={{ color: 'var(--text-secondary)' }}>
                          参数模板（支持 {'{prompt}'}, {'{model}'}, {'{cwd}'}）
                        </span>
                        <input
                          value={argsTemplate}
                          onChange={(e) => setArgsTemplate(e.target.value)}
                          className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                        />
                      </label>
                    </div>
                  ) : (
                    <div className="space-y-2.5 text-[12.5px]">
                      <label className="block space-y-1">
                        <span style={{ color: 'var(--text-secondary)' }}>Base URL</span>
                        <input
                          value={baseUrl}
                          onChange={(e) => setBaseUrl(e.target.value)}
                          placeholder="https://api.deepseek.com/v1"
                          className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                        />
                      </label>
                      <label className="block space-y-1">
                        <span style={{ color: 'var(--text-secondary)' }}>
                          API Key {editingId ? '（留空保留现有密钥）' : ''}
                        </span>
                        <input
                          type="password"
                          value={apiKey}
                          onChange={(e) => setApiKey(e.target.value)}
                          placeholder="sk-..."
                          autoComplete="off"
                          className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                        />
                      </label>

                      <div className="flex items-center flex-wrap gap-2">
                        <button
                          type="button"
                          disabled={fetchingFormModels}
                          onClick={() => void handleFetchFormModels()}
                          className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[12px] cursor-pointer"
                        >
                          {fetchingFormModels ? (
                            <Loader2 size={12} className="animate-spin" />
                          ) : (
                            <RefreshCw size={12} />
                          )}
                          拉取模型列表
                        </button>
                        {formModelsMsg && (
                          <span
                            className="text-[12px]"
                            style={{ color: formModelsMsg.ok ? 'var(--text-primary)' : 'var(--red)' }}
                          >
                            {formModelsMsg.text}
                          </span>
                        )}
                      </div>

                      {kind === 'openai_api' && (
                        <label className="inline-flex items-center gap-2 cursor-pointer text-[12px]">
                          <input
                            type="checkbox"
                            checked={readOnlyTools}
                            onChange={(e) => setReadOnlyTools(e.target.checked)}
                            className="accent-[var(--ink)]"
                          />
                          <span>启用只读工作区工具（read_file / list_dir / search_text）</span>
                        </label>
                      )}
                    </div>
                  )}

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[12.5px]">
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>默认模型</span>
                      <input
                        value={model}
                        onChange={(e) => setModel(e.target.value)}
                        placeholder="deepseek-chat"
                        className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      />
                    </label>
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>可选模型列表（逗号分隔）</span>
                      <input
                        value={modelsText}
                        onChange={(e) => setModelsText(e.target.value)}
                        placeholder="deepseek-chat, deepseek-reasoner"
                        className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      />
                    </label>
                  </div>

                  <div className="flex justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => {
                        setShowForm(false)
                        setEditingId(null)
                      }}
                      className="council-btn-surface px-3.5 py-1.5 rounded-lg text-[12.5px] cursor-pointer"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={savingForm}
                      onClick={() => void saveForm()}
                      className="council-btn-primary px-4 py-1.5 rounded-lg text-[12.5px] font-semibold cursor-pointer"
                    >
                      {savingForm ? '保存中...' : editingId ? '保存修改' : '添加并保存'}
                    </button>
                  </div>
                </section>
              )}
            </div>
          )}

          {activeTab === 'appearance' && (
            <div className="space-y-4" role="tabpanel">
              {generalError && (
                <div
                  className="px-3 py-2 rounded-xl text-[12px]"
                  style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                >
                  {generalError}
                </div>
              )}

              {/* 外观主题 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div>
                  <h3 className="text-[13.5px] font-semibold">外观主题</h3>
                  <p className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                    在纯纸浅色、黑曜石深色与跟随系统之间切换。
                  </p>
                </div>
                <div
                  className="grid grid-cols-3 gap-1 p-1 rounded-xl border"
                  style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                >
                  {(
                    [
                      { id: 'light', label: '浅色纯纸', icon: Sun },
                      { id: 'dark', label: '深色黑曜石', icon: Moon },
                      { id: 'system', label: '跟随系统', icon: Monitor },
                    ] as const
                  ).map((opt) => {
                    const Icon = opt.icon
                    const active = themePref === opt.id
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        disabled={!onChangeTheme}
                        onClick={() => onChangeTheme?.(opt.id)}
                        className={`inline-flex items-center justify-center gap-2 px-3 py-2 rounded-lg text-[12.5px] cursor-pointer transition-colors disabled:cursor-default ${
                          active
                            ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-semibold shadow-[var(--shadow-xs)]'
                            : 'text-[var(--text-secondary)] font-medium hover:text-[var(--text-primary)]'
                        }`}
                      >
                        <Icon size={14} />
                        <span>{opt.label}</span>
                      </button>
                    )
                  })}
                </div>
              </section>

              {/* 界面字体预设 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div>
                  <h3 className="text-[13.5px] font-semibold">界面字体预设</h3>
                  <p className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                    实时调整正文与界面的默认字体风格。
                  </p>
                </div>
                <div className="grid grid-cols-2 gap-2.5">
                  {FONT_PRESET_OPTIONS.map((opt) => {
                    const active = localUiPrefs.font_family === opt.id
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => updateUiPrefs({ font_family: opt.id })}
                        className={`p-3 rounded-xl border text-left cursor-pointer transition-colors ${
                          active
                            ? 'border-[var(--ink)] bg-[var(--bg-elevated)] shadow-[var(--shadow-xs)]'
                            : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-hover)]'
                        }`}
                      >
                        <div className="flex items-baseline justify-between gap-2">
                          <span className="text-[12.5px] font-semibold" style={{ color: 'var(--text-primary)' }}>
                            {opt.label}
                          </span>
                          <span
                            className="text-[16px] leading-none"
                            style={{ fontFamily: FONT_FAMILY_STACKS[opt.id], color: 'var(--text-primary)' }}
                          >
                            {opt.sample}
                          </span>
                        </div>
                        <div
                          className="text-[11.5px] mt-1.5 leading-snug"
                          style={{
                            fontFamily: FONT_FAMILY_STACKS[opt.id],
                            color: 'var(--text-secondary)',
                          }}
                        >
                          {opt.desc}
                        </div>
                      </button>
                    )
                  })}
                </div>
              </section>

              {/* 字号、密度、阅读宽度与缩放 */}
              <section
                className="rounded-2xl border p-4 space-y-4"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <label className="block space-y-2">
                    <div className="flex items-center justify-between text-[12.5px]">
                      <span className="font-medium">正文字号</span>
                      <span className="font-mono font-semibold tabular-nums" style={{ color: 'var(--text-primary)' }}>
                        {localUiPrefs.msg_font_size.toFixed(1).replace(/\.0$/, '')}px
                      </span>
                    </div>
                    <input
                      type="range"
                      min={12}
                      max={18}
                      step={0.5}
                      value={Math.min(18, Math.max(12, localUiPrefs.msg_font_size))}
                      onChange={(e) => updateUiPrefs({ msg_font_size: Number(e.target.value) })}
                      className="w-full accent-[var(--ink)] cursor-pointer"
                    />
                    <div className="flex justify-between text-[10.5px] font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
                      <span>12px</span>
                      <span>15px</span>
                      <span>18px</span>
                    </div>
                  </label>

                  <label className="block space-y-2">
                    <div className="flex items-center justify-between text-[12.5px]">
                      <span className="font-medium">代码字号</span>
                      <span className="font-mono font-semibold tabular-nums" style={{ color: 'var(--text-primary)' }}>
                        {localUiPrefs.code_font_size.toFixed(1).replace(/\.0$/, '')}px
                      </span>
                    </div>
                    <input
                      type="range"
                      min={11}
                      max={16}
                      step={0.5}
                      value={Math.min(16, Math.max(11, localUiPrefs.code_font_size))}
                      onChange={(e) => updateUiPrefs({ code_font_size: Number(e.target.value) })}
                      className="w-full accent-[var(--ink)] cursor-pointer"
                    />
                    <div className="flex justify-between text-[10.5px] font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
                      <span>11px</span>
                      <span>13.5px</span>
                      <span>16px</span>
                    </div>
                  </label>
                </div>

                <div
                  className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-3 border-t"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <div className="space-y-1.5">
                    <span className="text-[12.5px] font-medium block">排版密度</span>
                    <div
                      className="grid grid-cols-3 gap-1 p-1 rounded-xl border"
                      style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                    >
                      {DENSITY_OPTIONS.map((opt) => {
                        const active = localUiPrefs.density === opt.id
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            onClick={() => updateUiPrefs({ density: opt.id })}
                            className={`px-2 py-1.5 rounded-lg text-[12px] cursor-pointer transition-colors ${
                              active
                                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-semibold shadow-[var(--shadow-xs)]'
                                : 'text-[var(--text-secondary)] font-medium hover:text-[var(--text-primary)]'
                            }`}
                          >
                            {opt.label}
                          </button>
                        )
                      })}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <span className="text-[12.5px] font-medium block">阅读栏宽度</span>
                    <div
                      className="grid grid-cols-3 gap-1 p-1 rounded-xl border"
                      style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                    >
                      {WIDTH_OPTIONS.map((opt) => {
                        const active = localUiPrefs.chat_max_width === opt.id
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            onClick={() => updateUiPrefs({ chat_max_width: opt.id })}
                            className={`px-2 py-1.5 rounded-lg text-[12px] cursor-pointer transition-colors whitespace-nowrap ${
                              active
                                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-semibold shadow-[var(--shadow-xs)]'
                                : 'text-[var(--text-secondary)] font-medium hover:text-[var(--text-primary)]'
                            }`}
                          >
                            {opt.label}
                          </button>
                        )
                      })}
                    </div>
                  </div>
                </div>

                <div
                  className="space-y-1.5 pt-3 border-t"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[12.5px] font-medium">界面缩放</span>
                    <span className="text-[11.5px] font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
                      当前 {localUiPrefs.zoom_percent}%
                    </span>
                  </div>
                  <div
                    className="grid grid-cols-5 gap-1 p-1 rounded-xl border"
                    style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                  >
                    {ZOOM_OPTIONS.map((pct) => {
                      const active = localUiPrefs.zoom_percent === pct
                      return (
                        <button
                          key={pct}
                          type="button"
                          onClick={() => updateUiPrefs({ zoom_percent: pct })}
                          className={`px-2 py-1.5 rounded-lg text-[12px] font-mono tabular-nums cursor-pointer transition-colors ${
                            active
                              ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-semibold shadow-[var(--shadow-xs)]'
                              : 'text-[var(--text-secondary)] font-medium hover:text-[var(--text-primary)]'
                          }`}
                        >
                          {pct}%
                        </button>
                      )
                    })}
                  </div>
                </div>
              </section>

              {/* 实时排版预览卡片 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="flex items-center gap-2">
                    <h3 className="text-[13px] font-semibold">实时排版预览</h3>
                    <span
                      className="text-[11px] font-mono tabular-nums px-1.5 py-0.5 rounded"
                      style={{ background: 'var(--bg-surface)', color: 'var(--text-muted)' }}
                    >
                      {localUiPrefs.msg_font_size}px / {localUiPrefs.code_font_size}px · {localUiPrefs.zoom_percent}%
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={handleResetTypography}
                    className="council-btn-surface inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
                  >
                    <RotateCcw size={12} />
                    <span>恢复默认排版</span>
                  </button>
                </div>

                <div
                  className="rounded-xl border p-3.5 transition-all"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                    maxWidth: previewWidthPct,
                    marginInline: 'auto',
                  }}
                >
                  <div style={{ display: 'flex', flexDirection: 'column', gap: previewGap }}>
                    <p
                      className="m-0"
                      style={{
                        fontFamily: previewFontStack,
                        fontSize: `${localUiPrefs.msg_font_size}px`,
                        lineHeight: previewLineHeight,
                        color: 'var(--text-primary)',
                      }}
                    >
                      架构小组已达成一致：优先保留清晰的接口边界，通过{' '}
                      <code
                        className="font-mono px-1 py-0.5 rounded border"
                        style={{
                          fontSize: `${localUiPrefs.code_font_size}px`,
                          background: 'var(--bg-chip)',
                          borderColor: 'var(--border-subtle)',
                        }}
                      >
                        applyUiPreferences()
                      </code>{' '}
                      实时同步变量，确保浅色纯纸与深色黑曜石模式都舒适耐读。
                    </p>
                    <pre
                      className="m-0 px-3 py-2 rounded-lg border font-mono overflow-x-auto"
                      style={{
                        fontSize: `${localUiPrefs.code_font_size}px`,
                        lineHeight: 1.55,
                        background: 'var(--bg-code)',
                        borderColor: 'var(--border-subtle)',
                        color: 'var(--text-primary)',
                      }}
                    >
{`const summary = {
  density: "${localUiPrefs.density}",
  maxWidth: "${WIDTH_OPTIONS.find((w) => w.id === localUiPrefs.chat_max_width)?.hint ?? '780px'}",
}`}
                    </pre>
                  </div>
                </div>
              </section>
            </div>
          )}

          {activeTab === 'general' && (
            <div className="space-y-4" role="tabpanel">
              {generalError && (
                <div
                  className="px-3 py-2 rounded-xl text-[12px]"
                  style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                >
                  {generalError}
                </div>
              )}

              {/* 交互与体验 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div>
                  <h3 className="text-[13.5px] font-semibold">交互与体验</h3>
                  <p className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                    调整消息发送方式与阅读器默认行为。
                  </p>
                </div>

                <div className="flex items-center justify-between gap-3 flex-wrap pt-1">
                  <div>
                    <div className="text-[12.5px] font-medium">发送快捷键</div>
                    <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                      选择在输入框中直接按回车发送，或使用组合键发送。
                    </div>
                  </div>
                  <div
                    className="inline-grid grid-cols-2 gap-1 p-1 rounded-xl border shrink-0"
                    style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                  >
                    {(
                      [
                        { id: 'enter' as SendKeyPreset, label: 'Enter 发送' },
                        { id: 'ctrl_enter' as SendKeyPreset, label: 'Ctrl+Enter 发送' },
                      ]
                    ).map((opt) => {
                      const active = localUiPrefs.send_key === opt.id
                      return (
                        <button
                          key={opt.id}
                          type="button"
                          onClick={() => updateUiPrefs({ send_key: opt.id })}
                          className={`px-2.5 py-1 rounded-lg text-[12px] cursor-pointer transition-colors whitespace-nowrap ${
                            active
                              ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-semibold shadow-[var(--shadow-xs)]'
                              : 'text-[var(--text-secondary)] font-medium hover:text-[var(--text-primary)]'
                          }`}
                        >
                          {opt.label}
                        </button>
                      )
                    })}
                  </div>
                </div>

                <div
                  className="pt-2.5 border-t space-y-2.5"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-[12.5px] font-medium">默认展开思考与工具步骤</div>
                      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                        自动展开每条回复中的推理过程与工具调用明细。
                      </div>
                    </div>
                    <ToggleSwitch
                      checked={localUiPrefs.default_expand_thinking}
                      label="默认展开思考与工具步骤"
                      onChange={() =>
                        updateUiPrefs({ default_expand_thinking: !localUiPrefs.default_expand_thinking })
                      }
                    />
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-[12.5px] font-medium">新消息自动滚动到底部</div>
                      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                        接收流式回复或新发言时自动跟随最新消息。
                      </div>
                    </div>
                    <ToggleSwitch
                      checked={localUiPrefs.auto_scroll}
                      label="新消息自动滚动到底部"
                      onChange={() => updateUiPrefs({ auto_scroll: !localUiPrefs.auto_scroll })}
                    />
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-[12.5px] font-medium">显示回复耗时与 Token 统计</div>
                      <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                        在消息元信息区域显示生成耗时、输入/输出 Token 与消耗。
                      </div>
                    </div>
                    <ToggleSwitch
                      checked={localUiPrefs.show_telemetry}
                      label="显示回复耗时与 Token 统计"
                      onChange={() => updateUiPrefs({ show_telemetry: !localUiPrefs.show_telemetry })}
                    />
                  </div>
                </div>
              </section>

              {/* 安全护栏与自动快照 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="flex items-center gap-2.5">
                  <div
                    className="w-8 h-8 rounded-xl flex items-center justify-center shrink-0"
                    style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                  >
                    <ShieldCheck size={15} />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-[13.5px] font-semibold">安全护栏与自动快照</h3>
                    <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                      降低多智能体自动改写代码与执行命令时的误操作风险。
                    </p>
                  </div>
                </div>

                <div
                  className="pt-2.5 border-t space-y-2.5"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  {safetyItems.map((item) => (
                    <div key={item.key} className="flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <div className="text-[12.5px] font-medium">{item.title}</div>
                        <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                          {item.desc}
                        </div>
                      </div>
                      <ToggleSwitch
                        checked={safetyPrefs[item.key]}
                        disabled={safetySaving}
                        label={item.title}
                        onChange={() => void handleToggleSafety(item.key)}
                      />
                    </div>
                  ))}
                </div>
              </section>

              {/* 自定义 / 快捷指令模板 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div>
                  <h3 className="text-[13.5px] font-semibold">自定义 / 快捷指令模板</h3>
                  <p className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                    在聊天输入框中输入 <code className="font-mono">/指令名</code> 即可快速插入常用提示词。
                  </p>
                </div>

                {slashError && (
                  <div
                    className="px-3 py-1.5 rounded-lg text-[12px]"
                    style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                  >
                    {slashError}
                  </div>
                )}

                {slashTemplates.length > 0 ? (
                  <div className="space-y-2">
                    {slashTemplates.map((tpl) => {
                      const cmdDisplay = tpl.command.startsWith('/') ? tpl.command : `/${tpl.command}`
                      return (
                        <div
                          key={tpl.id}
                          className="rounded-xl border px-3 py-2.5 flex items-start justify-between gap-2.5"
                          style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                        >
                          <div className="min-w-0 space-y-0.5">
                            <div className="flex items-center gap-2 flex-wrap">
                              <code
                                className="px-1.5 py-0.5 rounded font-mono text-[11.5px] font-semibold border"
                                style={{
                                  background: 'var(--bg-surface)',
                                  borderColor: 'var(--border-strong)',
                                  color: 'var(--text-primary)',
                                }}
                              >
                                {cmdDisplay}
                              </code>
                              <span className="text-[12.5px] font-medium truncate">{tpl.label}</span>
                            </div>
                            <div
                              className="text-[11.5px] line-clamp-2 break-words"
                              style={{ color: 'var(--text-secondary)' }}
                            >
                              {tpl.prompt}
                            </div>
                          </div>
                          <button
                            type="button"
                            disabled={slashSaving}
                            onClick={() => void handleDeleteSlashTemplate(tpl.id)}
                            aria-label={`删除指令 ${cmdDisplay}`}
                            title="删除"
                            className="p-1.5 rounded-lg cursor-pointer hover:bg-[var(--red-soft)] shrink-0 disabled:opacity-45"
                            style={{ color: 'var(--red)' }}
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <div
                    className="rounded-xl border border-dashed px-3 py-3 text-[12px] text-center"
                    style={{
                      borderColor: 'var(--border-strong)',
                      background: 'var(--bg-elevated)',
                      color: 'var(--text-muted)',
                    }}
                  >
                    暂无自定义快捷指令，可在下方新增（如 <code className="font-mono">/audit</code>）。
                  </div>
                )}

                <div
                  className="rounded-xl border p-3 space-y-2.5"
                  style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                >
                  <div className="grid grid-cols-1 sm:grid-cols-[160px_1fr] gap-2 text-[12.5px]">
                    <input
                      value={slashCommand}
                      onChange={(e) => {
                        setSlashCommand(e.target.value)
                        if (slashError) setSlashError(null)
                      }}
                      placeholder="指令名，如 audit"
                      className="px-2.5 py-1.5 rounded-lg border font-mono"
                      style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                    />
                    <input
                      value={slashLabel}
                      onChange={(e) => {
                        setSlashLabel(e.target.value)
                        if (slashError) setSlashError(null)
                      }}
                      placeholder="显示标题，如 安全审计清单"
                      className="px-2.5 py-1.5 rounded-lg border"
                      style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                    />
                  </div>
                  <textarea
                    value={slashPrompt}
                    onChange={(e) => {
                      setSlashPrompt(e.target.value)
                      if (slashError) setSlashError(null)
                    }}
                    rows={2}
                    placeholder="输入触发后插入的提示词模板..."
                    className="w-full px-2.5 py-1.5 rounded-lg border text-[12.5px] resize-y"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                      规则：仅限 <code className="font-mono">[a-z0-9_-]</code>，长度 1–24 位
                    </span>
                    <button
                      type="button"
                      disabled={slashSaving}
                      onClick={() => void handleAddSlashTemplate()}
                      className="council-btn-primary inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-[12px] font-semibold cursor-pointer"
                    >
                      {slashSaving ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />}
                      <span>添加指令</span>
                    </button>
                  </div>
                </div>
              </section>

              {/* 默认自动创建项目目录 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div>
                  <h3 className="text-[13.5px] font-semibold">默认自动创建项目目录</h3>
                  <p className="text-[12px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                    新建协作房间且未手动选择项目路径时，系统将在此目录下自动创建独立工作区。
                  </p>
                </div>
                <div className="flex items-center gap-2 flex-wrap sm:flex-nowrap">
                  <input
                    value={projectsRoot}
                    onChange={(e) => setProjectsRoot(e.target.value)}
                    placeholder="例如：D:\LSC\council-projects"
                    className="flex-1 min-w-0 px-3 py-2 rounded-xl border text-[12.5px] font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                  {window.councilDesktop?.pickDirectory && (
                    <button
                      type="button"
                      onClick={() => void handlePickProjectsRoot()}
                      className="council-btn-surface inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-[12.5px] shrink-0 cursor-pointer"
                    >
                      <FolderOpen size={14} />
                      选择目录
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={savingRoot}
                    onClick={() => void handleSaveProjectsRoot()}
                    className="council-btn-primary inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-[12.5px] font-semibold shrink-0 cursor-pointer"
                  >
                    {savingRoot ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : rootSavedFlash ? (
                      <Check size={13} />
                    ) : null}
                    {rootSavedFlash ? '已保存' : '保存'}
                  </button>
                </div>
              </section>

              {/* 桌面通知偏好 */}
              <section
                className="rounded-2xl border p-4 space-y-3"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div
                      className="w-8 h-8 rounded-xl flex items-center justify-center shrink-0"
                      style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                    >
                      <Bell size={15} />
                    </div>
                    <div className="min-w-0">
                      <h3 className="text-[13.5px] font-semibold">桌面通知偏好</h3>
                      <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                        仅在桌面端或允许浏览器通知的环境下弹窗提醒。
                      </p>
                    </div>
                  </div>
                  <ToggleSwitch
                    checked={notifPrefs.enabled}
                    disabled={notifSaving}
                    label="启用桌面通知"
                    onChange={() => void handleToggleNotif('enabled')}
                  />
                </div>

                <div
                  className="pt-2 border-t space-y-2.5"
                  style={{
                    borderColor: 'var(--border-subtle)',
                    opacity: notifPrefs.enabled ? 1 : 0.55,
                  }}
                >
                  {notificationItems.map((item) => (
                    <div key={item.key} className="flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <div className="text-[12.5px] font-medium">{item.title}</div>
                        <div className="text-[11.5px]" style={{ color: 'var(--text-muted)' }}>
                          {item.desc}
                        </div>
                      </div>
                      <ToggleSwitch
                        checked={notifPrefs[item.key]}
                        disabled={!notifPrefs.enabled || notifSaving}
                        label={item.title}
                        onChange={() => void handleToggleNotif(item.key)}
                      />
                    </div>
                  ))}
                </div>
              </section>
            </div>
          )}

          {activeTab === 'templates' && (
            <div className="space-y-3.5" role="tabpanel">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <button
                  type="button"
                  onClick={() => {
                    setTplError(null)
                    setTplName('')
                    setTplDesc('')
                    setTplMode('board')
                    setTplDispatch('lead')
                    setTplMembers([
                      {
                        name: '架构主管',
                        handle: 'lead',
                        driver_preference: '',
                        model_preference: '',
                        role_prompt: '',
                        read_only: false,
                        is_lead: true,
                      },
                    ])
                    setShowTplForm((v) => !v)
                  }}
                  className="council-btn-surface inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-medium cursor-pointer"
                >
                  <Plus size={14} />
                  <span>{showTplForm ? '收起表单' : '新建自定义模板'}</span>
                </button>
                <span className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
                  共 {(templates || []).length} 个团队模板
                </span>
              </div>

              {tplError && (
                <div
                  className="px-3 py-2 rounded-xl text-[12px]"
                  style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
                >
                  {tplError}
                </div>
              )}

              {/* Create Custom Template Form */}
              {showTplForm && (
                <section
                  className="rounded-2xl border p-4 space-y-3"
                  style={{ background: 'var(--bg-elevated)', borderColor: 'var(--ink)' }}
                >
                  <div className="flex items-center justify-between">
                    <h3 className="text-[13.5px] font-semibold">新建自定义团队模板</h3>
                    <button
                      type="button"
                      onClick={() => setShowTplForm(false)}
                      className="p-1 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                      aria-label="收起模板表单"
                    >
                      <X size={14} />
                    </button>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[12.5px]">
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>模板名称 *</span>
                      <input
                        value={tplName}
                        onChange={(e) => setTplName(e.target.value)}
                        placeholder="例如：代码审计三人组"
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      />
                    </label>
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>调度策略</span>
                      <select
                        value={tplDispatch}
                        onChange={(e) => setTplDispatch(e.target.value as PresenceDispatch)}
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      >
                        <option value="lead">主管统筹 (lead)</option>
                        <option value="roundtable">全员圆桌 (roundtable)</option>
                      </select>
                    </label>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-[1fr_140px] gap-2.5 text-[12.5px]">
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>模板简介</span>
                      <input
                        value={tplDesc}
                        onChange={(e) => setTplDesc(e.target.value)}
                        placeholder="简述适合的任务场景与成员分工..."
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      />
                    </label>
                    <label className="block space-y-1">
                      <span style={{ color: 'var(--text-secondary)' }}>协作模式</span>
                      <select
                        value={tplMode}
                        onChange={(e) => setTplMode(e.target.value as RoutingMode)}
                        className="w-full px-2.5 py-1.5 rounded-lg border"
                        style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                      >
                        <option value="board">协作留言板</option>
                        <option value="compare">平行对比</option>
                      </select>
                    </label>
                  </div>

                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-[12px] font-medium" style={{ color: 'var(--text-secondary)' }}>
                        成员角色配置 ({tplMembers.length})
                      </span>
                      <button
                        type="button"
                        onClick={() =>
                          setTplMembers((prev) => [
                            ...prev,
                            {
                              name: '',
                              handle: '',
                              driver_preference: '',
                              model_preference: '',
                              role_prompt: '',
                              read_only: false,
                              is_lead: prev.length === 0,
                            },
                          ])
                        }
                        className="council-btn-surface inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11.5px] cursor-pointer"
                      >
                        <Plus size={12} />
                        <span>添加成员</span>
                      </button>
                    </div>

                    <div className="space-y-2 max-h-[260px] overflow-y-auto scroller pr-1">
                      {tplMembers.map((mem, idx) => (
                        <div
                          key={idx}
                          className="rounded-xl border p-2.5 space-y-2 text-[12px]"
                          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                        >
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            <input
                              value={mem.name}
                              onChange={(e) =>
                                setTplMembers((prev) =>
                                  prev.map((m, i) => (i === idx ? { ...m, name: e.target.value } : m)),
                                )
                              }
                              placeholder="成员名称，如：安全审查官"
                              className="px-2.5 py-1 rounded-lg border"
                              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                            />
                            <input
                              value={mem.handle || ''}
                              onChange={(e) =>
                                setTplMembers((prev) =>
                                  prev.map((m, i) => (i === idx ? { ...m, handle: e.target.value } : m)),
                                )
                              }
                              placeholder="ASCII handle，如：reviewer"
                              className="px-2.5 py-1 rounded-lg border font-mono"
                              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                            />
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            <select
                              value={mem.driver_preference || ''}
                              onChange={(e) =>
                                setTplMembers((prev) =>
                                  prev.map((m, i) =>
                                    i === idx ? { ...m, driver_preference: e.target.value } : m,
                                  ),
                                )
                              }
                              className="px-2 py-1 rounded-lg border"
                              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                            >
                              <option value="">自动匹配可用智能体</option>
                              {providers.map((p) => (
                                <option key={p.id} value={p.id}>
                                  {p.name} ({p.id})
                                </option>
                              ))}
                            </select>
                            <input
                              value={mem.model_preference || ''}
                              onChange={(e) =>
                                setTplMembers((prev) =>
                                  prev.map((m, i) =>
                                    i === idx ? { ...m, model_preference: e.target.value } : m,
                                  ),
                                )
                              }
                              placeholder="模型关键词（可选，如 deepseek）"
                              className="px-2.5 py-1 rounded-lg border font-mono"
                              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                            />
                          </div>
                          <input
                            value={mem.role_prompt || ''}
                            onChange={(e) =>
                              setTplMembers((prev) =>
                                prev.map((m, i) => (i === idx ? { ...m, role_prompt: e.target.value } : m)),
                              )
                            }
                            placeholder="角色职责 Prompt（可选）"
                            className="w-full px-2.5 py-1 rounded-lg border"
                            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                          />
                          <div className="flex items-center justify-between gap-2 pt-0.5">
                            <div className="flex items-center gap-3">
                              <label className="inline-flex items-center gap-1 cursor-pointer">
                                <input
                                  type="checkbox"
                                  checked={Boolean(mem.is_lead)}
                                  onChange={(e) =>
                                    setTplMembers((prev) =>
                                      prev.map((m, i) => ({
                                        ...m,
                                        is_lead: i === idx ? e.target.checked : e.target.checked ? false : m.is_lead,
                                      })),
                                    )
                                  }
                                  className="accent-[var(--ink)]"
                                />
                                <span>设为主管</span>
                              </label>
                              <label className="inline-flex items-center gap-1 cursor-pointer">
                                <input
                                  type="checkbox"
                                  checked={Boolean(mem.read_only)}
                                  onChange={(e) =>
                                    setTplMembers((prev) =>
                                      prev.map((m, i) => (i === idx ? { ...m, read_only: e.target.checked } : m)),
                                    )
                                  }
                                  className="accent-[var(--ink)]"
                                />
                                <span>只读</span>
                              </label>
                            </div>
                            {tplMembers.length > 1 && (
                              <button
                                type="button"
                                onClick={() => setTplMembers((prev) => prev.filter((_, i) => i !== idx))}
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] cursor-pointer hover:bg-[var(--red-soft)]"
                                style={{ color: 'var(--red)' }}
                              >
                                <Trash2 size={11} />
                                <span>移除</span>
                              </button>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="flex justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => setShowTplForm(false)}
                      className="council-btn-surface px-3.5 py-1.5 rounded-lg text-[12.5px] cursor-pointer"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={tplSaving}
                      onClick={async () => {
                        const cleanName = tplName.trim()
                        if (!cleanName) {
                          setTplError('请输入模板名称')
                          return
                        }
                        const validMembers = tplMembers
                          .filter((m) => m.name.trim())
                          .map((m) => ({
                            ...m,
                            name: m.name.trim(),
                            handle: m.handle?.trim() || undefined,
                            driver_preference: m.driver_preference?.trim() || undefined,
                            model_preference: m.model_preference?.trim() || undefined,
                            role_prompt: m.role_prompt?.trim() || undefined,
                          }))
                        if (validMembers.length === 0) {
                          setTplError('请至少填写一位有效成员名称')
                          return
                        }
                        setTplSaving(true)
                        setTplError(null)
                        try {
                          await api.createTemplate({
                            name: cleanName,
                            description: tplDesc.trim() || undefined,
                            routing_mode: tplMode,
                            presence_dispatch: tplDispatch,
                            members: validMembers,
                          })
                          await onTemplatesChanged?.()
                          if (mountedRef.current) {
                            setShowTplForm(false)
                            setTplName('')
                            setTplDesc('')
                          }
                        } catch (err) {
                          if (mountedRef.current) {
                            setTplError(err instanceof Error ? err.message : '创建模板失败')
                          }
                        } finally {
                          if (mountedRef.current) setTplSaving(false)
                        }
                      }}
                      className="council-btn-primary px-4 py-1.5 rounded-lg text-[12.5px] font-semibold cursor-pointer"
                    >
                      {tplSaving ? '保存中...' : '保存模板'}
                    </button>
                  </div>
                </section>
              )}

              {/* Template List */}
              {(templates || []).length === 0 ? (
                <div
                  className="rounded-2xl border border-dashed p-8 text-center text-[12.5px]"
                  style={{
                    background: 'var(--bg-elevated)',
                    borderColor: 'var(--border-strong)',
                    color: 'var(--text-secondary)',
                  }}
                >
                  暂无可用团队模板，点击上方「新建自定义模板」创建你的第一套团队预设。
                </div>
              ) : (
                <div className="space-y-2.5">
                  {(templates || []).map((tpl) => {
                    const isBuiltin = Boolean(tpl.builtin)
                    const isDeleting = tplDeletingId === tpl.id
                    return (
                      <div
                        key={tpl.id}
                        className="rounded-2xl border p-3.5 space-y-2"
                        style={{
                          background: 'var(--bg-surface)',
                          borderColor: 'var(--border-subtle)',
                          boxShadow: 'var(--shadow-sm)',
                        }}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2 flex-wrap">
                              <span className="text-[13.5px] font-semibold truncate">{tpl.name}</span>
                              <span
                                className="px-1.5 py-[1px] rounded-full text-[10px] font-semibold shrink-0 border"
                                style={{
                                  background: isBuiltin ? 'var(--bg-chip)' : 'var(--bg-elevated)',
                                  borderColor: isBuiltin ? 'transparent' : 'var(--border-strong)',
                                  color: isBuiltin ? 'var(--text-secondary)' : 'var(--text-primary)',
                                }}
                              >
                                {isBuiltin ? '内置' : '自定义'}
                              </span>
                              <span
                                className="px-1.5 py-[1px] rounded text-[10px]"
                                style={{ background: 'var(--bg-elevated)', color: 'var(--text-muted)' }}
                              >
                                {tpl.presence_dispatch === 'roundtable' ? '全员圆桌' : '主管统筹'}
                              </span>
                            </div>
                            {tpl.description && (
                              <p className="text-[12px] mt-0.5 leading-snug" style={{ color: 'var(--text-secondary)' }}>
                                {tpl.description}
                              </p>
                            )}
                          </div>

                          {!isBuiltin && (
                            <div className="shrink-0 flex items-center gap-1.5">
                              {tplConfirmDeleteId === tpl.id ? (
                                <>
                                  <button
                                    type="button"
                                    disabled={isDeleting}
                                    onClick={async () => {
                                      setTplDeletingId(tpl.id)
                                      setTplError(null)
                                      try {
                                        await api.deleteTemplate(tpl.id)
                                        setTplConfirmDeleteId(null)
                                        await onTemplatesChanged?.()
                                      } catch (err) {
                                        if (mountedRef.current) {
                                          setTplError(err instanceof Error ? err.message : '删除模板失败')
                                        }
                                      } finally {
                                        if (mountedRef.current) setTplDeletingId(null)
                                      }
                                    }}
                                    className="px-2 py-1 rounded-lg text-[11.5px] font-semibold cursor-pointer disabled:opacity-50"
                                    style={{ background: 'var(--red)', color: '#fff' }}
                                  >
                                    {isDeleting ? '删除中...' : '确认删除'}
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setTplConfirmDeleteId(null)}
                                    className="px-2 py-1 rounded-lg border text-[11.5px] cursor-pointer"
                                    style={{ borderColor: 'var(--border-subtle)' }}
                                  >
                                    取消
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => setTplConfirmDeleteId(tpl.id)}
                                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[11.5px] cursor-pointer hover:bg-[var(--red-soft)]"
                                  style={{ borderColor: 'var(--border-subtle)', color: 'var(--red)' }}
                                >
                                  <Trash2 size={11.5} />
                                  <span>删除</span>
                                </button>
                              )}
                            </div>
                          )}
                        </div>

                        <div className="flex flex-wrap gap-1.5 pt-0.5">
                          {(tpl.members || []).map((m, idx) => (
                            <span
                              key={`${tpl.id}-m-${idx}`}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg border text-[11px]"
                              style={{
                                background: 'var(--bg-elevated)',
                                borderColor: 'var(--border-subtle)',
                                color: 'var(--text-secondary)',
                              }}
                            >
                              {m.is_lead && <Crown size={10} style={{ color: 'var(--amber)' }} />}
                              {m.read_only && <Shield size={10} style={{ color: 'var(--blue)' }} />}
                              <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
                                {m.name}
                              </span>
                              {m.handle && <span className="font-mono text-[10px]">@{m.handle}</span>}
                            </span>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}
