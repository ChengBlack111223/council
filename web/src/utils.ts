export const AVATAR_PALETTE = [
  '#059669',
  '#2563eb',
  '#7c3aed',
  '#d97706',
  '#db2777',
  '#0891b2',
  '#4f46e5',
  '#dc2626',
  '#0d9488',
  '#65a30d',
]

export function pickAvatarColor(seed: string): string {
  let hash = 0
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) >>> 0
  }
  return AVATAR_PALETTE[hash % AVATAR_PALETTE.length]
}

export function getInitials(name: string): string {
  const cleaned = (name || '?').trim()
  if (!cleaned) return '?'
  // CJK characters: keep up to 2 chars or 1 char nicely
  if (/[\u4e00-\u9fff]/.test(cleaned)) {
    const stripped = cleaned.replace(/^CodeBuddy\s*[·・-]\s*/i, '')
    return stripped.slice(0, 2)
  }
  const parts = cleaned.split(/[\s·_.-]+/).filter(Boolean)
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase()
  }
  return cleaned.slice(0, 2).toUpperCase()
}

export function pathBasename(p: string | null | undefined): string {
  if (!p) return ''
  const trimmed = p.replace(/[\\/]+$/, '')
  const parts = trimmed.split(/[\\/]/)
  return parts[parts.length - 1] || trimmed
}

export function formatShortTime(ts?: string | number): string {
  if (ts === undefined || ts === null || ts === '') return ''
  let d: Date
  if (typeof ts === 'number') {
    d = new Date(ts < 1e12 ? ts * 1000 : ts)
  } else {
    const asNum = Number(ts)
    if (!Number.isNaN(asNum) && /^\d+(\.\d+)?$/.test(ts.trim())) {
      d = new Date(asNum < 1e12 ? asNum * 1000 : asNum)
    } else {
      d = new Date(ts)
    }
  }
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  if (sameDay) {
    return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
  }
  return d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' })
}

export function formatDuration(ms?: number): string {
  if (!ms || ms <= 0) return ''
  if (ms < 1000) return `${Math.round(ms)}ms`
  const sec = ms / 1000
  if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)}s`
  const m = Math.floor(sec / 60)
  const s = Math.round(sec % 60)
  return `${m}m${s}s`
}

export function formatTokens(n?: number): string {
  if (!n || n <= 0) return ''
  if (n >= 1000000) return `${(n / 1000000).toFixed(2)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return `${Math.round(n)}`
}

export function formatCost(credits?: number, usd?: number): string {
  if (typeof credits === 'number' && credits > 0) {
    return `${credits.toFixed(credits < 1 ? 2 : 2)} cr`
  }
  if (typeof usd === 'number' && usd > 0) {
    return `$${usd.toFixed(usd < 0.01 ? 4 : 3)}`
  }
  return ''
}

export function driverShortTag(driverId?: string): string {
  const id = (driverId || '').toLowerCase()
  if (id === 'codebuddy') return 'CB'
  if (id === 'agy' || id === 'antigravity' || id === 'gemini') return 'AG'
  if (id === 'codex') return 'CX'
  if (id === 'claude') return 'CL'
  if (id.includes('openai')) return 'OA'
  if (id.includes('anthropic')) return 'AN'
  return id.slice(0, 2).toUpperCase() || 'AI'
}

export function presetLabel(p: { name?: string; label?: string; model?: string; driver_id?: string }): string {
  return p.name || p.label || p.model || p.driver_id || 'Agent'
}

export function routingModeLabel(mode?: string): string {
  if (mode === 'group_discussion') return '群聊讨论'
  if (mode === 'parallel_roundtable') return '全员并发'
  if (mode === 'staged') return '3 阶段交付'
  return '智能群主'
}

export function safeExternalHref(raw?: string): string | null {
  if (!raw) return null
  try {
    const u = new URL(raw, window.location.origin)
    if (u.protocol === 'https:' || u.protocol === 'http:' || u.protocol === 'mailto:') {
      return u.href
    }
  } catch {
    return null
  }
  return null
}

export function openUrlSafely(url: string): void {
  const safe = safeExternalHref(url)
  if (!safe) return
  if (window.councilDesktop?.openExternal && (safe.startsWith('http://') || safe.startsWith('https://'))) {
    void window.councilDesktop.openExternal(safe)
  } else {
    window.open(safe, '_blank', 'noopener,noreferrer')
  }
}

export interface ParsedDiffLine {
  type: 'hunk' | 'add' | 'del' | 'context' | 'meta'
  content: string
  oldLine: number | null
  newLine: number | null
}

export function parseUnifiedPatch(patch: string): ParsedDiffLine[] {
  const lines = (patch || '').split(/\r?\n/)
  const out: ParsedDiffLine[] = []
  let oldNum = 0
  let newNum = 0

  for (const raw of lines) {
    if (raw.startsWith('@@')) {
      const m = /^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/.exec(raw)
      if (m) {
        oldNum = parseInt(m[1], 10)
        newNum = parseInt(m[2], 10)
      }
      out.push({ type: 'hunk', content: raw, oldLine: null, newLine: null })
    } else if (raw.startsWith('diff ') || raw.startsWith('index ') || raw.startsWith('--- ') || raw.startsWith('+++ ')) {
      out.push({ type: 'meta', content: raw, oldLine: null, newLine: null })
    } else if (raw.startsWith('+')) {
      out.push({ type: 'add', content: raw.slice(1), oldLine: null, newLine: newNum })
      newNum += 1
    } else if (raw.startsWith('-')) {
      out.push({ type: 'del', content: raw.slice(1), oldLine: oldNum, newLine: null })
      oldNum += 1
    } else if (raw.startsWith(' ')) {
      out.push({ type: 'context', content: raw.slice(1), oldLine: oldNum, newLine: newNum })
      oldNum += 1
      newNum += 1
    } else if (raw.length > 0 && !raw.startsWith('\\')) {
      out.push({ type: 'context', content: raw, oldLine: oldNum || null, newLine: newNum || null })
      if (oldNum) oldNum += 1
      if (newNum) newNum += 1
    }
  }
  return out
}

export function classNames(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(' ')
}
