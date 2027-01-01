import type { ThemePreference } from './types'

const STORAGE_KEY = 'color-scheme'
export const THEME_CHANGED_EVENT = 'council:theme-changed'

function getSystemScheme(): 'light' | 'dark' {
  if (typeof window === 'undefined' || !window.matchMedia) return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

export function getStoredThemePreference(): ThemePreference {
  try {
    const val = localStorage.getItem(STORAGE_KEY)
    if (val === 'light' || val === 'dark') return val
  } catch {
    // ignore storage errors
  }
  return 'system'
}

export function getResolvedTheme(pref: ThemePreference): 'light' | 'dark' {
  return pref === 'system' ? getSystemScheme() : pref
}

export function applyColorScheme(pref: ThemePreference): void {
  const meta = document.querySelector('meta[name="color-scheme"]')
  const content = pref === 'system' ? 'light dark' : pref
  if (meta) {
    meta.setAttribute('content', content)
  } else {
    const el = document.createElement('meta')
    el.name = 'color-scheme'
    el.content = content
    document.head.appendChild(el)
  }
}

export function setThemePreference(pref: ThemePreference): void {
  applyColorScheme(pref)
  try {
    if (pref === 'system') {
      localStorage.removeItem(STORAGE_KEY)
    } else {
      localStorage.setItem(STORAGE_KEY, pref)
    }
  } catch {
    // ignore storage errors
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(THEME_CHANGED_EVENT))
  }
}

/**
 * Two-state quick toggle per modern-web-guidance:
 * Target = opposite of currently rendered scheme.
 * If target matches system preference, clear stored override to return to system.
 * Otherwise persist target literally.
 */
export function toggleThemeQuick(currentPref: ThemePreference): ThemePreference {
  const currentRendered = getResolvedTheme(currentPref)
  const target: 'light' | 'dark' = currentRendered === 'dark' ? 'light' : 'dark'
  const system = getSystemScheme()
  const next: ThemePreference = target === system ? 'system' : target
  setThemePreference(next)
  return next
}

export function subscribeThemeStorage(onChange: (pref: ThemePreference) => void): () => void {
  const handler = (e: StorageEvent) => {
    if (e.key === STORAGE_KEY || e.key === null) {
      const next = getStoredThemePreference()
      applyColorScheme(next)
      window.dispatchEvent(new CustomEvent(THEME_CHANGED_EVENT))
      onChange(next)
    }
  }
  window.addEventListener('storage', handler)
  return () => window.removeEventListener('storage', handler)
}
