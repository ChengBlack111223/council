import type { ProviderSpec } from './types'

export type ModelCompanyId =
  | 'starred'
  | 'anthropic'
  | 'openai'
  | 'google'
  | 'xai'
  | 'deepseek'
  | 'moonshot'
  | 'zhipu'
  | 'qwen'
  | 'minimax'
  | 'xiaomi'
  | 'tencent'
  | 'stepfun'
  | 'meta'
  | 'mistral'
  | 'bytedance'
  | 'baidu'
  | 'nvidia'
  | 'cohere'
  | 'perplexity'
  | 'other'

export type ProviderCompanyId = Exclude<ModelCompanyId, 'starred'>

export const COMPANY_ORDER: ProviderCompanyId[] = [
  'anthropic',
  'openai',
  'google',
  'xai',
  'deepseek',
  'moonshot',
  'zhipu',
  'qwen',
  'minimax',
  'xiaomi',
  'tencent',
  'stepfun',
  'meta',
  'mistral',
  'bytedance',
  'baidu',
  'nvidia',
  'cohere',
  'perplexity',
  'other',
]

export const COMPANY_META: Record<ModelCompanyId, { label: string; searchAliases: string[] }> = {
  starred: {
    label: '已收藏',
    searchAliases: ['star', 'starred', 'favorite', 'fav', 'pin', '收藏', '常用', '置顶'],
  },
  anthropic: {
    label: 'Anthropic',
    searchAliases: ['anthropic', 'claude', 'sonnet', 'opus', 'haiku', '克劳德'],
  },
  openai: {
    label: 'OpenAI',
    searchAliases: ['openai', 'gpt', 'chatgpt', 'codex', 'o1', 'o3', 'o4', '开放人工智能'],
  },
  google: {
    label: 'Google',
    searchAliases: ['google', 'gemini', 'gemma', 'antigravity', 'agy', '谷歌'],
  },
  xai: {
    label: 'xAI',
    searchAliases: ['xai', 'x.ai', 'grok', '马斯克'],
  },
  deepseek: {
    label: 'DeepSeek',
    searchAliases: ['deepseek', 'ds', 'r1', '深度求索'],
  },
  moonshot: {
    label: 'Moonshot AI',
    searchAliases: ['moonshot', 'kimi', '月之暗面'],
  },
  zhipu: {
    label: 'Z.ai',
    searchAliases: ['z.ai', 'zai', 'zhipu', 'glm', 'chatglm', '智谱', '清言'],
  },
  qwen: {
    label: 'Qwen',
    searchAliases: ['qwen', 'dashscope', 'alibaba', 'tongyi', '通义', '千问', '阿里'],
  },
  minimax: {
    label: 'MiniMax',
    searchAliases: ['minimax', 'abab', '海螺', '稀宇'],
  },
  xiaomi: {
    label: 'Xiaomi',
    searchAliases: ['xiaomi', 'mimo', 'mi', '小米'],
  },
  tencent: {
    label: 'Tencent',
    searchAliases: ['tencent', 'hunyuan', 'hy', '腾讯', '混元'],
  },
  stepfun: {
    label: 'StepFun',
    searchAliases: ['stepfun', 'step', '阶跃', '阶跃星辰'],
  },
  meta: {
    label: 'Meta',
    searchAliases: ['meta', 'llama', 'facebook', '羊驼'],
  },
  mistral: {
    label: 'Mistral',
    searchAliases: ['mistral', 'mixtral', 'codestral', 'pixtral', '米斯特拉尔'],
  },
  bytedance: {
    label: 'ByteDance',
    searchAliases: ['bytedance', 'doubao', 'seed', 'volcengine', 'ark', '字节', '字节跳动', '豆包', '火山'],
  },
  baidu: {
    label: 'Baidu',
    searchAliases: ['baidu', 'ernie', 'wenxin', 'qianfan', '百度', '文心', '文心一言', '千帆'],
  },
  nvidia: {
    label: 'NVIDIA',
    searchAliases: ['nvidia', 'nemotron', '英伟达', '辉达'],
  },
  cohere: {
    label: 'Cohere',
    searchAliases: ['cohere', 'command', 'aya'],
  },
  perplexity: {
    label: 'Perplexity',
    searchAliases: ['perplexity', 'sonar', 'pplx'],
  },
  other: {
    label: '其他',
    searchAliases: ['other', 'custom', 'misc', '其他', '自定义'],
  },
}

export function inferModelCompany(
  modelId: string,
  driverId?: string,
  providerName?: string,
): ProviderCompanyId {
  const m = (modelId || '').trim().toLowerCase()

  if (m) {
    if (m.includes('claude')) return 'anthropic'
    if (m.includes('gpt') || m.includes('codex') || /\bo[134](?:[-.]|$)/.test(m)) return 'openai'
    if (m.includes('gemini') || m.includes('gemma')) return 'google'
    if (m.includes('grok')) return 'xai'
    if (m.includes('deepseek')) return 'deepseek'
    if (m.includes('kimi') || m.includes('moonshot')) return 'moonshot'
    if (m.includes('glm') || m.includes('chatglm')) return 'zhipu'
    if (m.includes('qwen')) return 'qwen'
    if (m.includes('minimax')) return 'minimax'
    if (m.includes('mimo')) return 'xiaomi'
    if (/(?:^|\/)hy\d/.test(m) || m.includes('hunyuan')) return 'tencent'
    if (m.includes('step-') || m.includes('stepfun')) return 'stepfun'
    if (m.includes('llama') || m.includes('meta')) return 'meta'
    if (m.includes('mistral') || m.includes('mixtral') || m.includes('codestral')) return 'mistral'
    if (m.includes('doubao') || m.includes('bytedance')) return 'bytedance'
    if (m.includes('ernie') || m.includes('wenxin') || m.includes('baidu')) return 'baidu'
    if (m.includes('nemotron') || m.includes('nvidia')) return 'nvidia'
    if (m.includes('command') || m.includes('cohere')) return 'cohere'
    if (m.includes('sonar') || m.includes('perplexity')) return 'perplexity'
    if (m.startsWith('google/')) return 'google'
    if (m.startsWith('deepseek/')) return 'deepseek'
  }

  const fallback = `${driverId || ''} ${providerName || ''}`.trim().toLowerCase()
  if (fallback) {
    if (fallback.includes('claude') || fallback.includes('anthropic')) return 'anthropic'
    if (fallback.includes('codex') || fallback.includes('openai') || fallback.includes('chatgpt')) {
      return 'openai'
    }
    if (
      fallback.includes('gemini') ||
      fallback.includes('agy') ||
      fallback.includes('antigravity') ||
      fallback.includes('google')
    ) {
      return 'google'
    }
    if (fallback.includes('xai') || fallback.includes('grok')) return 'xai'
    if (fallback.includes('deepseek')) return 'deepseek'
    if (fallback.includes('moonshot') || fallback.includes('kimi')) return 'moonshot'
    if (fallback.includes('zhipu') || fallback.includes('glm')) return 'zhipu'
    if (fallback.includes('qwen') || fallback.includes('dashscope')) return 'qwen'
    if (fallback.includes('minimax')) return 'minimax'
    if (fallback.includes('xiaomi') || fallback.includes('mimo')) return 'xiaomi'
    if (fallback.includes('tencent') || fallback.includes('hunyuan')) return 'tencent'
    if (fallback.includes('step')) return 'stepfun'
    if (fallback.includes('llama') || fallback.includes('meta')) return 'meta'
    if (
      fallback.includes('mistral') ||
      fallback.includes('mixtral') ||
      fallback.includes('codestral')
    ) {
      return 'mistral'
    }
    if (fallback.includes('doubao') || fallback.includes('bytedance')) return 'bytedance'
    if (fallback.includes('ernie') || fallback.includes('wenxin') || fallback.includes('baidu')) {
      return 'baidu'
    }
    if (fallback.includes('nemotron') || fallback.includes('nvidia')) return 'nvidia'
    if (fallback.includes('command') || fallback.includes('cohere')) return 'cohere'
    if (fallback.includes('sonar') || fallback.includes('perplexity')) return 'perplexity'
  }

  return 'other'
}

export function isProviderUsable(p: ProviderSpec): boolean {
  return (
    p.enabled !== false &&
    p.installed === true &&
    p.signed_in === true &&
    Array.isArray(p.models) &&
    p.models.some((m) => typeof m === 'string' && m.trim().length > 0)
  )
}

export const COMPANY_BRAND_ACCENT: Record<ProviderCompanyId, string> = {
  openai: '#10a37f',
  anthropic: '#d97757',
  google: '#4285f4',
  xai: '#64748b',
  deepseek: '#4d6bfe',
  moonshot: '#6366f1',
  zhipu: '#3b82f6',
  qwen: '#615ced',
  minimax: '#e11d48',
  xiaomi: '#ff6900',
  tencent: '#0284c7',
  stepfun: '#4f46e5',
  meta: '#0668e1',
  mistral: '#f97316',
  bytedance: '#3b82f6',
  baidu: '#2932e1',
  nvidia: '#76b900',
  cohere: '#39594d',
  perplexity: '#20808d',
  other: '#059669',
}

export interface AvatarBrandResolution {
  company: ProviderCompanyId
  iconSlug: string | null
  accent: string
  hasBrandIcon: boolean
  driverOverlaySlug: string | null
}

export function resolveAvatarBrand(opts: {
  model?: string | null
  driverId?: string | null
  name?: string | null
}): AvatarBrandResolution {
  const model = (opts.model || '').trim()
  const name = (opts.name || '').trim()
  const driverId = (opts.driverId || '').trim()
  const d = driverId.toLowerCase()

  let company: ProviderCompanyId = 'other'
  let iconSlug: string | null = null

  const fromModel = inferModelCompany(model, undefined, undefined)
  if (fromModel !== 'other') {
    company = fromModel
    iconSlug = inferModelIconSlug(model, company, driverId || undefined)
  } else {
    const fromName = inferModelCompany(name, undefined, undefined)
    if (fromName !== 'other') {
      company = fromName
      iconSlug = inferModelIconSlug(name, company, driverId || undefined)
    } else {
      const fromDriver = inferModelCompany('', driverId || undefined, undefined)
      if (fromDriver !== 'other') {
        company = fromDriver
        iconSlug = d === 'gemini' || d === 'agy' ? 'gemini' : inferCompanyIconSlug(company)
      } else if (d === 'codebuddy') {
        company = 'tencent'
        iconSlug = 'codebuddy'
      } else if (d === 'opencode') {
        company = 'other'
        iconSlug = 'opencode'
      } else {
        const fallbackSlug = inferModelIconSlug(model || name, 'other', driverId || undefined)
        if (fallbackSlug) {
          company = 'other'
          iconSlug = fallbackSlug
        }
      }
    }
  }

  const hasBrandIcon = Boolean(iconSlug) || company !== 'other'
  let driverOverlaySlug: string | null = null
  if (d === 'codebuddy' && company !== 'tencent') {
    driverOverlaySlug = 'codebuddy'
  } else if ((d === 'gemini' || d === 'agy') && company !== 'google') {
    driverOverlaySlug = 'antigravity'
  } else if (d === 'opencode' && iconSlug !== 'opencode') {
    driverOverlaySlug = 'opencode'
  }

  return {
    company,
    iconSlug,
    accent: COMPANY_BRAND_ACCENT[company],
    hasBrandIcon,
    driverOverlaySlug,
  }
}

export function inferCompanyIconSlug(company: ModelCompanyId): string | null {
  if (company === 'starred' || company === 'other') return null
  if (company === 'zhipu') return 'zai'
  return company
}

const GENERIC_ICON_TOKENS = new Set([
  'gpt',
  'pro',
  'chat',
  'model',
  'space',
  'test',
  'auto',
  'default',
  'base',
  'mini',
  'flash',
  'turbo',
  'max',
  'fast',
])

export function inferModelIconSlug(
  modelId: string,
  company: ProviderCompanyId,
  _driverId?: string,
): string | null {
  const m = (modelId || '').trim().toLowerCase()

  if (m) {
    if (m.includes('kimi')) return 'kimi'
    if (m.includes('claude')) return 'claude'
    if (m.includes('gemini') || m.includes('orchestrator')) return 'gemini'
    if (m.includes('gemma')) return 'gemma'
    if (m.includes('grok')) return 'grok'
    if (m.includes('glm') || m.includes('chatglm')) return 'zai'
    if (/(?:^|\/)hy\d/.test(m) || m.includes('hunyuan')) return 'hunyuan'
    if (m.includes('doubao')) return 'doubao'
    if (m.includes('mimo')) return 'xiaomi'
    if (m.includes('longcat')) return 'longcat'
  }

  if (company !== 'other') {
    return inferCompanyIconSlug(company)
  }

  if (!m) return null
  const bare = m.replace(/^[^/]+\//, '')
  const match = bare.match(/^([a-z][a-z0-9]{2,20})(?:[-_/:.]|$)/)
  if (!match) return null
  const token = match[1].toLowerCase()
  if (GENERIC_ICON_TOKENS.has(token)) return null
  return token
}

const KNOWN_DISPLAY_NAMES: Record<string, string> = {
  'kimi-k3.2-flash': 'Kimi K3.2 Flash',
  'glm-5.4': 'GLM-5.4',
  'glm-5.3-flashx': 'GLM-5.3 FlashX',
  'qwen4-max': 'Qwen4 Max',
  'minimax-m4': 'MiniMax M4',
  'minimax-m4-highspeed': 'MiniMax M4 Highspeed',
  'deepseek-v4-pro': 'DeepSeek V4 Pro',
  'deepseek-v4.1-flash': 'DeepSeek V4.1 Flash',
  'mimo-v2.6-pro': 'MiMo V2.6 Pro',
  hy4std: 'Hunyuan 4 Standard',
  'hy4.1-flash': 'Hunyuan 4.1 Flash',
  'hy4.1-flash-paid': 'Hunyuan 4.1 Flash Paid',
  'step-5': 'Step-5',
  'space-bunny': 'Space Bunny',
}

const TOKEN_MAP: Record<string, string> = {
  gpt: 'GPT',
  glm: 'GLM',
  deepseek: 'DeepSeek',
  kimi: 'Kimi',
  minimax: 'MiniMax',
  mimo: 'MiMo',
  qwen: 'Qwen',
  hunyuan: 'Hunyuan',
  claude: 'Claude',
  gemini: 'Gemini',
  gemma: 'Gemma',
  grok: 'Grok',
  codex: 'Codex',
  step: 'Step',
  stepfun: 'StepFun',
  flashx: 'FlashX',
  highspeed: 'Highspeed',
  std: 'Standard',
  ai: 'AI',
  api: 'API',
  vl: 'VL',
  hd: 'HD',
  fp8: 'FP8',
  oss: 'OSS',
}

function titleToken(tok: string): string {
  if (!tok) return tok
  const lower = tok.toLowerCase()
  if (TOKEN_MAP[lower]) return TOKEN_MAP[lower]
  if (/^v\d+(?:\.\d+)*$/i.test(tok)) return `V${tok.slice(1)}`
  if (/^[rkm]\d+(?:\.\d+)*$/i.test(tok)) return `${tok[0].toUpperCase()}${tok.slice(1)}`
  if (/^qwen\d/i.test(tok)) return `Qwen${tok.slice(4)}`
  if (/^o[134](?:mini|pro)?$/i.test(tok)) return lower
  if (/^\d+(?:\.\d+)*[a-z]?$/i.test(tok)) return tok
  if (/^\d+[bt]$/i.test(tok)) return tok.toUpperCase()
  return tok[0].toUpperCase() + tok.slice(1)
}

export function formatModelDisplayName(
  modelId: string,
  modelLabels?: Record<string, string>,
): string {
  const raw = (modelId || '').trim()
  if (!raw) return '默认模型'

  if (modelLabels && modelLabels[raw]) {
    return modelLabels[raw]
  }
  if (modelLabels && modelLabels[modelId]) {
    return modelLabels[modelId]
  }

  const lower = raw.toLowerCase()
  if (KNOWN_DISPLAY_NAMES[lower]) {
    return KNOWN_DISPLAY_NAMES[lower]
  }

  // Strip provider namespace prefix for display when present (e.g. "openai/gpt-5")
  const slashIdx = raw.lastIndexOf('/')
  const bare = slashIdx >= 0 ? raw.slice(slashIdx + 1) : raw
  const bareLower = bare.toLowerCase()
  if (KNOWN_DISPLAY_NAMES[bareLower]) {
    return KNOWN_DISPLAY_NAMES[bareLower]
  }

  // GPT-*
  if (bareLower.startsWith('gpt-')) {
    const rest = bare.slice(4).split('-').filter(Boolean)
    if (rest.length === 0) return 'GPT'
    const [head, ...tail] = rest
    return `GPT-${head}${tail.length ? ` ${tail.map(titleToken).join(' ')}` : ''}`
  }

  // GLM-*
  if (bareLower.startsWith('glm-')) {
    const rest = bare.slice(4).split('-').filter(Boolean)
    if (rest.length === 0) return 'GLM'
    const [head, ...tail] = rest
    return `GLM-${head}${tail.length ? ` ${tail.map(titleToken).join(' ')}` : ''}`
  }

  // Step-*
  if (bareLower.startsWith('step-')) {
    const rest = bare.slice(5).split('-').filter(Boolean)
    if (rest.length === 0) return 'Step'
    const [head, ...tail] = rest
    return `Step-${head}${tail.length ? ` ${tail.map(titleToken).join(' ')}` : ''}`
  }

  // Hunyuan hy* shorthand
  const hyMatch = bareLower.match(/^hy(\d+(?:\.\d+)*)(.*)$/)
  if (hyMatch) {
    const version = hyMatch[1]
    const suffix = hyMatch[2].replace(/^-+/, '')
    const suffixParts = suffix ? suffix.split('-').filter(Boolean).map(titleToken) : []
    return ['Hunyuan', version, ...suffixParts].join(' ')
  }

  // Claude *
  if (bareLower.startsWith('claude-')) {
    const parts = bare.slice(7).split('-').filter(Boolean).map(titleToken)
    return `Claude${parts.length ? ` ${parts.join(' ')}` : ''}`
  }

  // Gemini *
  if (bareLower.startsWith('gemini-')) {
    const parts = bare.slice(7).split('-').filter(Boolean).map(titleToken)
    return `Gemini${parts.length ? ` ${parts.join(' ')}` : ''}`
  }

  return bare
    .split(/[-_]+/)
    .filter(Boolean)
    .map(titleToken)
    .join(' ')
}

export interface ModelCatalogItem {
  key: string
  driverId: string
  providerName: string
  modelId: string
  displayName: string
  company: ProviderCompanyId
  iconSlug: string | null
  available: boolean
}

export type EffortTierId =
  | 'default'
  | 'minimal'
  | 'low'
  | 'medium'
  | 'high'
  | 'xhigh'
  | 'max'
  | 'ultra'
  | 'persistent'

export const EFFORT_ORDER: EffortTierId[] = [
  'default',
  'minimal',
  'low',
  'medium',
  'high',
  'xhigh',
  'max',
  'ultra',
  'persistent',
]

export const EFFORT_META: Record<EffortTierId, { label: string; hint: string }> = {
  default: { label: '默认', hint: '跟随模型' },
  minimal: { label: 'Minimal', hint: '极简' },
  low: { label: 'Low', hint: '低' },
  medium: { label: 'Medium', hint: '中' },
  high: { label: 'High', hint: '高' },
  xhigh: { label: 'XHigh', hint: '极高' },
  max: { label: 'Max', hint: '最高' },
  ultra: { label: 'Ultra', hint: '超强' },
  persistent: { label: 'Persistent', hint: '持续深度' },
}

const EFFORT_SUFFIX_RE = /^(.+?)-(minimal|low|medium|high|xhigh|max)$/i
const EFFORT_LABEL_RE = /^(.+?)\s*\((Minimal|Low|Medium|High|XHigh|Max)\)\s*$/i
const DEFAULT_PREFERRED_TIERS: EffortTierId[] = ['high', 'medium', 'xhigh', 'low', 'max', 'minimal', 'default']
const FLAG_EFFORT_DRIVERS: Record<string, EffortTierId[]> = {
  codebuddy: ['default', 'low', 'medium', 'high', 'xhigh'],
  codex: ['default', 'low', 'medium', 'high', 'xhigh', 'max'],
  claude: ['default', 'low', 'medium', 'high'],
  opencode: ['default', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'],
}

const OPENCODE_CHANNEL_LABELS: Record<string, string> = {
  'opencode-go': 'OpenCode Go',
  opencode: 'OpenCode API',
  google: 'Google',
  deepseek: 'DeepSeek',
  anthropic: 'Anthropic',
  openai: 'OpenAI',
}

const OPENCODE_TAG_RE = /\s+\((?:Go|Free|OpenCode|Google|DeepSeek|Anthropic|OpenAI|[^)]+)\)$/i

function parseOpenCodeChannelMeta(
  driverId: string,
  modelId: string,
  displayName: string,
): { channelLabel?: string; isFree?: boolean; cleanDisplayName: string } {
  if (driverId !== 'opencode') {
    return { cleanDisplayName: displayName }
  }
  const trimmed = (modelId || '').trim()
  const slashIdx = trimmed.indexOf('/')
  let channelLabel: string | undefined
  if (slashIdx > 0) {
    const ns = trimmed.slice(0, slashIdx).toLowerCase()
    channelLabel = OPENCODE_CHANNEL_LABELS[ns] || ns[0].toUpperCase() + ns.slice(1)
  }
  const lastSlash = trimmed.lastIndexOf('/')
  const bareLower = (lastSlash >= 0 ? trimmed.slice(lastSlash + 1) : trimmed).toLowerCase()
  const isFree = bareLower.endsWith('-free') || /\(Free\)$/i.test(displayName)
  const stripped = displayName.replace(OPENCODE_TAG_RE, '').trim()
  return {
    ...(channelLabel ? { channelLabel } : {}),
    isFree,
    cleanDisplayName: stripped || displayName,
  }
}

function getEffortMeta(tier: string): { label: string; hint?: string } {
  const known = EFFORT_META[tier as EffortTierId]
  if (known) return known
  const label = tier
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((w) => w[0].toUpperCase() + w.slice(1))
    .join(' ')
  return { label: label || tier }
}

export interface ModelEffortOption {
  key: string
  driverId: string
  modelId: string
  effort?: string
  tier: EffortTierId
  label: string
  hint?: string
  fullDisplayName: string
}

export interface ModelGroupItem {
  groupKey: string
  driverId: string
  providerName: string
  company: ProviderCompanyId
  iconSlug: string | null
  baseDisplayName: string
  channelLabel?: string
  isFree?: boolean
  cleanDisplayName?: string
  defaultOption: ModelEffortOption
  efforts: ModelEffortOption[]
  searchableModelIds: string[]
  available: boolean
}

export function makeModelKey(driverId: string, modelId: string): string {
  return `${driverId}::${modelId}`
}

export function makeSelectionKey(driverId: string, modelId: string, effort?: string): string {
  const eff = (effort || '').trim().toLowerCase()
  return eff ? `${driverId}::${modelId}::${eff}` : `${driverId}::${modelId}`
}

export function formatModelWithEffort(
  modelId: string,
  effort?: string,
  modelLabels?: Record<string, string>,
): string {
  const base = modelId ? formatModelDisplayName(modelId, modelLabels) : '默认模型'
  const eff = (effort || '').trim().toLowerCase() as EffortTierId
  if (!eff || eff === 'default') return base
  const meta = EFFORT_META[eff]
  const label = meta ? meta.label : effort!.trim()
  if (new RegExp(`\\(${label}\\)`, 'i').test(base)) return base
  return `${base} (${label})`
}

function parseEffortFromModel(
  driverId: string,
  modelId: string,
  displayName: string,
): { baseKey: string; baseName: string; tier: EffortTierId } | null {
  const idMatch = driverId === 'gemini' ? modelId.match(EFFORT_SUFFIX_RE) : null
  const labelMatch = displayName.match(EFFORT_LABEL_RE)
  if (!idMatch && !labelMatch) return null
  const rawTier = ((labelMatch && labelMatch[2]) || (idMatch && idMatch[2]) || '').toLowerCase() as EffortTierId
  if (!EFFORT_META[rawTier] || rawTier === 'default') return null
  const baseName = (
    (labelMatch && labelMatch[1]) ||
    formatModelDisplayName(idMatch![1])
  ).trim()
  const baseKey = ((idMatch && idMatch[1]) || baseName).trim().toLowerCase()
  return { baseKey, baseName, tier: rawTier }
}

export function buildModelCatalog(
  providers: ProviderSpec[],
  opts?: { restrictDriverId?: string; includeDisabled?: boolean },
): ModelCatalogItem[] {
  const restrict = opts?.restrictDriverId?.trim() || ''
  const includeDisabled = Boolean(opts?.includeDisabled)
  const items: ModelCatalogItem[] = []

  for (const p of providers) {
    if (restrict && p.id !== restrict) continue
    const hasModels =
      Array.isArray(p.models) && p.models.some((m) => typeof m === 'string' && m.trim().length > 0)
    if (includeDisabled ? !hasModels : !isProviderUsable(p)) continue

    const providerName = p.name || p.id

    const seen = new Set<string>()
    const rawModels: string[] = []
    for (const m of p.models || []) {
      if (typeof m !== 'string') continue
      const trimmed = m.trim()
      if (!trimmed || seen.has(trimmed)) continue
      seen.add(trimmed)
      rawModels.push(trimmed)
    }

    for (const modelId of rawModels) {
      const company = inferModelCompany(modelId, p.id, providerName)
      const displayName = formatModelDisplayName(modelId, p.model_labels)
      items.push({
        key: makeModelKey(p.id, modelId),
        driverId: p.id,
        providerName,
        modelId,
        displayName,
        company,
        iconSlug: inferModelIconSlug(modelId, company, p.id),
        available: true,
      })
    }
  }

  return items
}

export function buildModelGroups(
  providers: ProviderSpec[],
  opts?: { restrictDriverId?: string; includeDisabled?: boolean },
): ModelGroupItem[] {
  const flatItems = buildModelCatalog(providers, opts)
  const groups: ModelGroupItem[] = []

  const providerById = new Map<string, ProviderSpec>()
  for (const p of providers) {
    providerById.set(p.id, p)
  }

  // Group flat items per provider to detect effort-suffixed sibling sets without cross-provider collisions.
  const byDriver = new Map<string, ModelCatalogItem[]>()
  for (const item of flatItems) {
    const arr = byDriver.get(item.driverId)
    if (arr) arr.push(item)
    else byDriver.set(item.driverId, [item])
  }

  for (const [driverId, items] of byDriver) {
    const prov = providerById.get(driverId)
    const parsedList = items.map((item) => ({
      item,
      parsed: item.modelId ? parseEffortFromModel(driverId, item.modelId, item.displayName) : null,
    }))

    const siblingBuckets = new Map<string, typeof parsedList>()
    for (const entry of parsedList) {
      if (!entry.parsed) continue
      const bucketKey = entry.parsed.baseKey
      const arr = siblingBuckets.get(bucketKey)
      if (arr) arr.push(entry)
      else siblingBuckets.set(bucketKey, [entry])
    }

    const emittedBuckets = new Set<string>()
    const flagTiers = FLAG_EFFORT_DRIVERS[driverId]

    for (const entry of parsedList) {
      const { item, parsed } = entry
      if (parsed) {
        const bucket = siblingBuckets.get(parsed.baseKey) || []
        if (bucket.length >= 2) {
          if (emittedBuckets.has(parsed.baseKey)) continue
          emittedBuckets.add(parsed.baseKey)

          const ordered = [...bucket].sort(
            (a, b) => EFFORT_ORDER.indexOf(a.parsed!.tier) - EFFORT_ORDER.indexOf(b.parsed!.tier),
          )
          const efforts: ModelEffortOption[] = ordered.map((b) => {
            const tier = b.parsed!.tier
            const meta = EFFORT_META[tier]
            return {
              key: makeSelectionKey(driverId, b.item.modelId),
              driverId,
              modelId: b.item.modelId,
              effort: undefined,
              tier,
              label: meta.label,
              hint: meta.hint,
              fullDisplayName: b.item.displayName,
            }
          })

          let defaultOpt = efforts[0]
          for (const pref of DEFAULT_PREFERRED_TIERS) {
            const hit = efforts.find((o) => o.tier === pref)
            if (hit) {
              defaultOpt = hit
              break
            }
          }

          const channelMeta = parseOpenCodeChannelMeta(
            driverId,
            ordered[0].item.modelId,
            parsed.baseName,
          )
          groups.push({
            groupKey: makeModelKey(driverId, parsed.baseKey),
            driverId,
            providerName: item.providerName,
            company: item.company,
            iconSlug: ordered[0].item.iconSlug,
            baseDisplayName: parsed.baseName,
            ...channelMeta,
            defaultOption: defaultOpt,
            efforts,
            searchableModelIds: ordered.map((b) => b.item.modelId),
            available: item.available,
          })
          continue
        }
      }

      const channelMeta = parseOpenCodeChannelMeta(driverId, item.modelId, item.displayName)
      const explicitRawTiers = item.modelId ? prov?.model_efforts?.[item.modelId] : undefined
      const normalizedExplicitTiers: string[] = []
      if (Array.isArray(explicitRawTiers) && explicitRawTiers.length > 0) {
        const seenTiers = new Set<string>()
        for (const raw of explicitRawTiers) {
          if (typeof raw !== 'string') continue
          const t = raw.trim().toLowerCase()
          if (!t || seenTiers.has(t)) continue
          seenTiers.add(t)
          normalizedExplicitTiers.push(t)
        }
        if (normalizedExplicitTiers.length > 0 && !seenTiers.has('default')) {
          normalizedExplicitTiers.unshift('default')
        }
      }

      // Standalone model (or singleton with an effort-like name): prefer per-model effort tiers, then driver defaults.
      if (normalizedExplicitTiers.length > 0 && item.modelId) {
        const efforts: ModelEffortOption[] = normalizedExplicitTiers.map((tier) => {
          const meta = getEffortMeta(tier)
          const effValue = tier === 'default' ? '' : tier
          return {
            key: makeSelectionKey(driverId, item.modelId, effValue),
            driverId,
            modelId: item.modelId,
            effort: effValue,
            tier: tier as EffortTierId,
            label: meta.label,
            hint: meta.hint,
            fullDisplayName: effValue ? `${item.displayName} (${meta.label})` : item.displayName,
          }
        })
        const rawDefault = prov?.model_default_efforts?.[item.modelId]?.trim().toLowerCase() || ''
        const defaultOpt = (rawDefault && efforts.find((o) => o.tier === rawDefault)) || efforts[0]
        groups.push({
          groupKey: makeModelKey(driverId, item.modelId),
          driverId,
          providerName: item.providerName,
          company: item.company,
          iconSlug: item.iconSlug,
          baseDisplayName: item.displayName,
          ...channelMeta,
          defaultOption: defaultOpt,
          efforts,
          searchableModelIds: [item.modelId],
          available: item.available,
        })
      } else if (flagTiers && item.modelId) {
        const efforts: ModelEffortOption[] = flagTiers.map((tier) => {
          const meta = EFFORT_META[tier]
          const effValue = tier === 'default' ? '' : tier
          return {
            key: makeSelectionKey(driverId, item.modelId, effValue),
            driverId,
            modelId: item.modelId,
            effort: effValue,
            tier,
            label: meta.label,
            hint: meta.hint,
            fullDisplayName: effValue ? `${item.displayName} (${meta.label})` : item.displayName,
          }
        })
        groups.push({
          groupKey: makeModelKey(driverId, item.modelId),
          driverId,
          providerName: item.providerName,
          company: item.company,
          iconSlug: item.iconSlug,
          baseDisplayName: item.displayName,
          ...channelMeta,
          defaultOption: efforts[0],
          efforts,
          searchableModelIds: [item.modelId],
          available: item.available,
        })
      } else {
        const opt: ModelEffortOption = {
          key: makeSelectionKey(driverId, item.modelId),
          driverId,
          modelId: item.modelId,
          effort: undefined,
          tier: 'default',
          label: item.displayName,
          fullDisplayName: item.displayName,
        }
        groups.push({
          groupKey: makeModelKey(driverId, item.modelId),
          driverId,
          providerName: item.providerName,
          company: item.company,
          iconSlug: item.iconSlug,
          baseDisplayName: item.displayName,
          ...channelMeta,
          defaultOption: opt,
          efforts: [],
          searchableModelIds: item.modelId ? [item.modelId] : [],
          available: item.available,
        })
      }
    }
  }

  return groups
}

export function countUniqueProviderModels(p: ProviderSpec): number {
  const count = buildModelGroups([p], { includeDisabled: true }).length
  if (count > 0) return count
  const seen = new Set<string>()
  for (const m of p.models || []) {
    if (typeof m !== 'string') continue
    const trimmed = m.trim()
    if (trimmed) seen.add(trimmed)
  }
  return seen.size
}

export function isGroupStarred(group: ModelGroupItem, starred: Set<string>): boolean {
  if (starred.has(group.groupKey)) return true
  if (starred.has(group.defaultOption.key)) return true
  return group.searchableModelIds.some((mid) => starred.has(makeModelKey(group.driverId, mid)))
}

export const STARRED_MODELS_STORAGE_KEY = 'council.starred_models'
export const STARRED_MODELS_EVENT = 'council:starred-models-changed'

export function loadStarredModelKeys(): Set<string> {
  try {
    const raw = window.localStorage.getItem(STARRED_MODELS_STORAGE_KEY)
    if (!raw) return new Set()
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return new Set()
    return new Set(parsed.filter((x): x is string => typeof x === 'string' && x.length > 0))
  } catch {
    return new Set()
  }
}

export function saveStarredModelKeys(keys: Set<string>): void {
  try {
    window.localStorage.setItem(STARRED_MODELS_STORAGE_KEY, JSON.stringify(Array.from(keys)))
    window.dispatchEvent(new CustomEvent(STARRED_MODELS_EVENT))
  } catch {
    // ignore storage quota / privacy mode errors
  }
}

export function toggleStarredModelKey(keys: Set<string>, key: string): Set<string> {
  const next = new Set(keys)
  if (next.has(key)) {
    next.delete(key)
  } else {
    next.add(key)
  }
  saveStarredModelKeys(next)
  return next
}

export const RECENT_MODELS_STORAGE_KEY = 'council.recentModels.v1'
const MAX_RECENT_MODELS_PER_DRIVER = 4

export interface RecentProviderModelEntry {
  model: string
  effort?: string
}

function readAllRecentModels(): Record<string, RecentProviderModelEntry[]> {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return {}
    const raw = window.localStorage.getItem(RECENT_MODELS_STORAGE_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const out: Record<string, RecentProviderModelEntry[]> = {}
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (!Array.isArray(v)) continue
      const entries: RecentProviderModelEntry[] = []
      for (const item of v) {
        if (!item || typeof item !== 'object') continue
        const model =
          typeof (item as { model?: unknown }).model === 'string'
            ? (item as { model: string }).model.trim()
            : ''
        if (!model) continue
        const rawEffort = (item as { effort?: unknown }).effort
        const effort =
          typeof rawEffort === 'string' && rawEffort.trim() ? rawEffort.trim() : undefined
        entries.push(effort ? { model, effort } : { model })
      }
      out[k] = entries
    }
    return out
  } catch {
    return {}
  }
}

export function loadRecentProviderModels(driverId: string): RecentProviderModelEntry[] {
  if (!driverId) return []
  try {
    const all = readAllRecentModels()
    return all[driverId] || []
  } catch {
    return []
  }
}

export function recordRecentProviderModel(
  driverId: string,
  entry: RecentProviderModelEntry,
): RecentProviderModelEntry[] {
  const model = (entry?.model || '').trim()
  if (!driverId || !model) return loadRecentProviderModels(driverId)
  const rawEffort = (entry?.effort || '').trim()
  const normalized: RecentProviderModelEntry = rawEffort ? { model, effort: rawEffort } : { model }
  const dedupeKey = (e: RecentProviderModelEntry) =>
    `${e.model}::${(e.effort || '').trim().toLowerCase()}`
  const targetKey = dedupeKey(normalized)
  try {
    const all = readAllRecentModels()
    const existing = all[driverId] || []
    const next = [normalized, ...existing.filter((e) => dedupeKey(e) !== targetKey)].slice(
      0,
      MAX_RECENT_MODELS_PER_DRIVER,
    )
    all[driverId] = next
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(RECENT_MODELS_STORAGE_KEY, JSON.stringify(all))
    }
    return next
  } catch {
    return [normalized]
  }
}
