import type {
  ChatMaxWidthPreset,
  DensityPreset,
  FontFamilyPreset,
  SafetyPreferences,
  SendKeyPreset,
  UiPreferences,
} from './types'

export const UI_PREFS_STORAGE_KEY = 'council-ui-prefs'

export const FONT_FAMILY_STACKS: Record<FontFamilyPreset, string> = {
  system:
    '"Segoe UI", "PingFang SC", "Microsoft YaHei", "SF Pro Text", system-ui, -apple-system, sans-serif',
  sans: '"Inter", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif',
  serif:
    '"Charter", "Georgia", "Source Han Serif SC", "Noto Serif SC", "Songti SC", "SimSun", serif',
  mono: '"Cascadia Code", "JetBrains Mono", "Consolas", ui-monospace, SFMono-Regular, monospace',
}

export const CHAT_MAX_WIDTH_MAP: Record<ChatMaxWidthPreset, string> = {
  standard: '780px',
  wide: '960px',
  full: '100%',
}

export const DEFAULT_UI_PREFERENCES: UiPreferences = {
  font_family: 'system',
  msg_font_size: 14.5,
  code_font_size: 12.5,
  density: 'comfortable',
  chat_max_width: 'standard',
  zoom_percent: 100,
  send_key: 'enter',
  default_expand_thinking: false,
  auto_scroll: true,
  show_telemetry: true,
}

export const DEFAULT_SAFETY_PREFERENCES: SafetyPreferences = {
  auto_checkpoint_before_write: true,
  auto_checkpoint_before_unattended: true,
  dangerous_command_guard: true,
}

const VALID_FONTS = new Set<FontFamilyPreset>(['system', 'sans', 'serif', 'mono'])
const VALID_DENSITIES = new Set<DensityPreset>(['compact', 'comfortable', 'spacious'])
const VALID_MAX_WIDTHS = new Set<ChatMaxWidthPreset>(['standard', 'wide', 'full'])
const VALID_SEND_KEYS = new Set<SendKeyPreset>(['enter', 'ctrl_enter'])

function clampNumber(value: unknown, fallback: number, min: number, max: number): number {
  const num = typeof value === 'number' ? value : Number(value)
  if (!Number.isFinite(num)) return fallback
  return Math.min(max, Math.max(min, num))
}

export function normalizeUiPreferences(raw?: unknown): UiPreferences {
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const fontRaw = obj.font_family as FontFamilyPreset
  const densityRaw = obj.density as DensityPreset
  const widthRaw = obj.chat_max_width as ChatMaxWidthPreset
  const sendKeyRaw = obj.send_key as SendKeyPreset

  return {
    font_family: VALID_FONTS.has(fontRaw) ? fontRaw : DEFAULT_UI_PREFERENCES.font_family,
    msg_font_size: Math.round(clampNumber(obj.msg_font_size, DEFAULT_UI_PREFERENCES.msg_font_size, 12, 20) * 2) / 2,
    code_font_size: Math.round(clampNumber(obj.code_font_size, DEFAULT_UI_PREFERENCES.code_font_size, 10, 18) * 2) / 2,
    density: VALID_DENSITIES.has(densityRaw) ? densityRaw : DEFAULT_UI_PREFERENCES.density,
    chat_max_width: VALID_MAX_WIDTHS.has(widthRaw) ? widthRaw : DEFAULT_UI_PREFERENCES.chat_max_width,
    zoom_percent: Math.round(clampNumber(obj.zoom_percent, DEFAULT_UI_PREFERENCES.zoom_percent, 75, 150)),
    send_key: VALID_SEND_KEYS.has(sendKeyRaw) ? sendKeyRaw : DEFAULT_UI_PREFERENCES.send_key,
    default_expand_thinking:
      typeof obj.default_expand_thinking === 'boolean'
        ? obj.default_expand_thinking
        : DEFAULT_UI_PREFERENCES.default_expand_thinking,
    auto_scroll:
      typeof obj.auto_scroll === 'boolean' ? obj.auto_scroll : DEFAULT_UI_PREFERENCES.auto_scroll,
    show_telemetry:
      typeof obj.show_telemetry === 'boolean'
        ? obj.show_telemetry
        : DEFAULT_UI_PREFERENCES.show_telemetry,
  }
}

export function getStoredUiPreferences(): UiPreferences {
  if (typeof window === 'undefined') return { ...DEFAULT_UI_PREFERENCES }
  try {
    const raw = window.localStorage.getItem(UI_PREFS_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_UI_PREFERENCES }
    return normalizeUiPreferences(JSON.parse(raw))
  } catch {
    return { ...DEFAULT_UI_PREFERENCES }
  }
}

export function applyUiPreferences(prefs: UiPreferences): UiPreferences {
  const normalized = normalizeUiPreferences(prefs)
  if (typeof document !== 'undefined') {
    const root = document.documentElement
    root.style.setProperty('--font-sans', FONT_FAMILY_STACKS[normalized.font_family])
    root.style.setProperty('--msg-font-size', `${normalized.msg_font_size}px`)
    root.style.setProperty('--code-font-size', `${normalized.code_font_size}px`)
    root.style.setProperty('--chat-max-w', CHAT_MAX_WIDTH_MAP[normalized.chat_max_width])
    root.style.setProperty('--ui-zoom', `${normalized.zoom_percent}%`)
    root.dataset.density = normalized.density
    try {
      root.style.zoom = normalized.zoom_percent === 100 ? '' : `${normalized.zoom_percent}%`
    } catch {
      // ignore unsupported zoom assignment
    }
  }
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(UI_PREFS_STORAGE_KEY, JSON.stringify(normalized))
    } catch {
      // ignore storage quota / privacy errors
    }
  }
  return normalized
}

export interface BuiltinSlashCommand {
  command: string
  label: string
  description: string
  prompt?: string
  action?: 'consensus' | 'checkpoint' | 'export' | 'search'
}

export const BUILTIN_SLASH_COMMANDS: BuiltinSlashCommand[] = [
  {
    command: '/review',
    label: '多角色代码审查',
    description: '让团队从架构、边界与安全视角并行审查当前改动',
    prompt:
      '请各位从各自职责视角审查当前代码改动与相关实现，重点指出潜在 bug、边界条件、安全隐患、性能瓶颈及可简化之处，并按严重程度给出具体的修改建议。',
  },
  {
    command: '/plan',
    label: '先出方案不动代码',
    description: '先对齐方案、影响面与验证步骤，确认后再修改文件',
    prompt:
      '请先只做只读分析与方案设计，暂不要修改任何文件或执行写操作。请给出：1）问题拆解与方案对比；2）推荐路径及涉及文件；3）风险点与回滚思路；4）验证计划，等待我确认后再动手。',
  },
  {
    command: '/consensus',
    label: 'AI 裁判总结共识',
    description: '汇总各方观点、分歧焦点与可执行结论',
    action: 'consensus',
  },
  {
    command: '/checkpoint',
    label: '立即创建快照',
    description: '为当前工作区保存一个可回滚的检查点快照',
    action: 'checkpoint',
  },
  {
    command: '/export',
    label: '导出 Markdown 复盘',
    description: '将当前群聊讨论与结论导出为 Markdown 文档',
    action: 'export',
  },
  {
    command: '/search',
    label: '群内搜索',
    description: '在当前群聊消息中检索关键词并高亮定位',
    action: 'search',
  },
]
