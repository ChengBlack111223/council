import { useEffect, useId, useState } from 'react'
import { Cpu, Star } from 'lucide-react'
import { ICONS_REFRESHED_EVENT, buildIconUrl, getIconEpoch } from '../../api'
import { inferCompanyIconSlug, type ModelCompanyId } from '../../modelCatalog'
import {
  THEME_CHANGED_EVENT,
  getResolvedTheme,
  getStoredThemePreference,
} from '../../theme'

const failedUrls = new Set<string>()

if (typeof window !== 'undefined') {
  window.addEventListener(ICONS_REFRESHED_EVENT, () => {
    failedUrls.clear()
  })
}

function useResolvedTheme(): 'light' | 'dark' {
  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    typeof window === 'undefined' ? 'light' : getResolvedTheme(getStoredThemePreference()),
  )

  useEffect(() => {
    const sync = () => setTheme(getResolvedTheme(getStoredThemePreference()))
    sync()
    const mql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null
    window.addEventListener(THEME_CHANGED_EVENT, sync)
    window.addEventListener('storage', sync)
    mql?.addEventListener?.('change', sync)
    return () => {
      window.removeEventListener(THEME_CHANGED_EVENT, sync)
      window.removeEventListener('storage', sync)
      mql?.removeEventListener?.('change', sync)
    }
  }, [])

  return theme
}

function useIconEpoch(): number {
  const [epoch, setEpoch] = useState<number>(() => getIconEpoch())

  useEffect(() => {
    const sync = () => {
      failedUrls.clear()
      setEpoch(getIconEpoch())
    }
    window.addEventListener(ICONS_REFRESHED_EVENT, sync)
    return () => window.removeEventListener(ICONS_REFRESHED_EVENT, sync)
  }, [])

  return epoch
}

interface CompanyIconProps {
  company: ModelCompanyId
  iconSlug?: string | null
  size?: number
  className?: string
  monochrome?: boolean
}

export function CompanyIcon({
  company,
  iconSlug,
  size = 18,
  className = '',
  monochrome = false,
}: CompanyIconProps) {
  const uid = useId().replace(/:/g, '')
  const theme = useResolvedTheme()
  const epoch = useIconEpoch()
  const [, setFailedUrl] = useState<string | null>(null)
  const baseClass = `shrink-0 inline-block ${className}`.trim()
  const monoStyle = monochrome ? { filter: 'grayscale(1) contrast(1.1)', opacity: 0.88 } : undefined

  const targetSlug = iconSlug !== undefined ? iconSlug : inferCompanyIconSlug(company)
  const url =
    company !== 'starred' && targetSlug ? buildIconUrl(targetSlug, theme, epoch) : null

  if (url && !failedUrls.has(url)) {
    return (
      <img
        key={url}
        src={url}
        width={size}
        height={size}
        alt=""
        aria-hidden="true"
        draggable={false}
        loading="lazy"
        className={`${baseClass} object-contain select-none`}
        style={
          monochrome
            ? { width: size, height: size, filter: 'grayscale(1) contrast(1.08)', opacity: 0.88 }
            : { width: size, height: size }
        }
        onError={() => {
          failedUrls.add(url)
          setFailedUrl(url)
        }}
      />
    )
  }

  if (targetSlug === 'opencode') {
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        className={baseClass}
        style={monoStyle}
        aria-hidden="true"
      >
        <rect x="4" y="4" width="16" height="16" rx="2.5" stroke="currentColor" strokeWidth="2.4" />
        <rect x="9" y="9" width="6" height="6" rx="0.8" fill="currentColor" opacity="0.45" />
      </svg>
    )
  }

  switch (company) {
    case 'starred':
      return (
        <Star
          size={size}
          className={baseClass}
          fill={monochrome ? 'currentColor' : '#f59e0b'}
          stroke={monochrome ? 'currentColor' : '#f59e0b'}
          style={monoStyle}
          aria-hidden="true"
        />
      )

    case 'anthropic':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path
            d="M14.1 4.5h2.65L21.9 19.5h-2.8l-1.08-3.3h-4.78l1.28-3.55L17.1 13.7l-1.7-5.3-3.25 11.1H9.3L14.1 4.5ZM8.3 4.5h2.6L6.05 19.5H3.1L8.3 4.5Z"
            fill="currentColor"
          />
          <path
            d="M8.5 14.3h4.2l-.78 2.2H7.75l.75-2.2Z"
            fill="currentColor"
            opacity="0.92"
          />
        </svg>
      )

    case 'openai':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path
            d="M12 2.4c-1.85 0-3.48.94-4.44 2.38A4.9 4.9 0 0 0 3.7 8.43a4.96 4.96 0 0 0 .64 5.56 4.92 4.92 0 0 0 1.4 5.47 5.03 5.03 0 0 0 5.56.92A5.05 5.05 0 0 0 15.6 22a5.02 5.02 0 0 0 4.65-3.16 4.96 4.96 0 0 0 1.85-5.22 4.92 4.92 0 0 0-.9-5.65 5.02 5.02 0 0 0-4.96-2.45A5.02 5.02 0 0 0 12 2.4Z"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinejoin="round"
            opacity="0.22"
          />
          <g stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round">
            <rect x="8.2" y="4.3" width="7.6" height="7.6" rx="3.8" />
            <rect
              x="8.2"
              y="4.3"
              width="7.6"
              height="7.6"
              rx="3.8"
              transform="rotate(60 12 12)"
            />
            <rect
              x="8.2"
              y="4.3"
              width="7.6"
              height="7.6"
              rx="3.8"
              transform="rotate(120 12 12)"
            />
            <rect
              x="8.2"
              y="4.3"
              width="7.6"
              height="7.6"
              rx="3.8"
              transform="rotate(180 12 12)"
            />
            <rect
              x="8.2"
              y="4.3"
              width="7.6"
              height="7.6"
              rx="3.8"
              transform="rotate(240 12 12)"
            />
            <rect
              x="8.2"
              y="4.3"
              width="7.6"
              height="7.6"
              rx="3.8"
              transform="rotate(300 12 12)"
            />
          </g>
        </svg>
      )

    case 'google':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path
            d="M21.6 12.23c0-.7-.06-1.37-.18-2.02H12v3.83h5.38a4.6 4.6 0 0 1-2 3.02v2.5h3.23c1.89-1.74 2.99-4.3 2.99-7.33Z"
            fill="#4285F4"
          />
          <path
            d="M12 22c2.7 0 4.96-.9 6.62-2.44l-3.23-2.5c-.9.6-2.04.96-3.39.96-2.6 0-4.81-1.76-5.6-4.12H3.07v2.58A9.99 9.99 0 0 0 12 22Z"
            fill="#34A853"
          />
          <path
            d="M6.4 13.9a5.98 5.98 0 0 1 0-3.8V7.52H3.07a10.01 10.01 0 0 0 0 8.96l3.33-2.58Z"
            fill="#FBBC05"
          />
          <path
            d="M12 5.98c1.47 0 2.79.5 3.83 1.5l2.87-2.87C16.95 2.99 14.7 2 12 2a9.99 9.99 0 0 0-8.93 5.52l3.33 2.58c.79-2.36 3-4.12 5.6-4.12Z"
            fill="#EA4335"
          />
        </svg>
      )

    case 'xai':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path d="M5 19.5 16.9 4.5h2.7L7.7 19.5H5Z" fill="currentColor" />
          <path d="M5.4 4.5h3.1l4.15 5.45-1.55 1.95L5.4 4.5Z" fill="currentColor" />
          <path d="M13.5 12.15 19 19.5h-3.15l-3.95-5.35 1.6-2Z" fill="currentColor" />
        </svg>
      )

    case 'deepseek':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path
            d="M21.8 8.3c-.75-.25-1.42-.08-2 .45-.45-.35-.98-.5-1.6-.4-.15-1.3-.9-2.4-2.1-2.8-.18-.06-.35.1-.28.28.2.52.2 1.07-.02 1.56-.52-.12-1.1-.08-1.65.12-1.45-1.2-3.4-1.7-5.5-1.35-2.75.46-4.95 2.4-5.7 5.02-.6 2.08-.1 4.38 1.35 6.08 1.5 1.76 3.72 2.74 6.18 2.74 2.9 0 5.5-1.44 7.04-3.77.52-.78.92-1.68 1.18-2.64.92-.16 1.74-.62 2.38-1.38.58-.68 1.02-1.78 1.24-2.74.08-.34-.1-.9-.52-1.17Z"
            fill="#3b82f6"
          />
          <path
            d="M5.2 12.5c1.1 1.9 3.05 3.1 5.35 3.1 1.95 0 3.7-.92 4.82-2.32"
            stroke="#dbeafe"
            strokeWidth="1.25"
            strokeLinecap="round"
            opacity="0.7"
          />
          <circle cx="14.9" cy="11.1" r="1.05" fill="#ffffff" />
          <circle cx="15.2" cy="11.1" r="0.45" fill="#1e3a8a" />
        </svg>
      )

    case 'moonshot': {
      const clipId = `moonshot-${uid}`
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <defs>
            <clipPath id={clipId}>
              <circle cx="12" cy="12" r="9.4" />
            </clipPath>
          </defs>
          <circle cx="12" cy="12" r="9.4" stroke="currentColor" strokeWidth="1.2" opacity="0.2" />
          <g clipPath={`url(#${clipId})`} stroke="currentColor" strokeWidth="2.1" strokeLinecap="round">
            <line x1="2" y1="8.5" x2="9.5" y2="1" />
            <line x1="2" y1="13.5" x2="14.5" y2="1" />
            <line x1="2.5" y1="18" x2="18.5" y2="2" />
            <line x1="5.5" y1="21.5" x2="21.5" y2="5.5" />
            <line x1="9.5" y1="22.5" x2="22.5" y2="9.5" />
            <line x1="14" y1="23" x2="23" y2="14" />
          </g>
        </svg>
      )
    }

    case 'zhipu':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <rect x="2.5" y="2.5" width="19" height="19" rx="4.5" fill="currentColor" fillOpacity="0.1" />
          <path
            d="M6.2 6.5h11.6l-1.35 2.55H6.2V6.5Zm11.6 1.5L10.3 17.5h7.5v-2.55h-3.8l7.5-9.5-3.7 2.55Z"
            fill="currentColor"
          />
          <path d="M6.2 17.5 14.3 7.2h3.5L9.7 17.5H6.2Z" fill="currentColor" />
        </svg>
      )

    case 'qwen':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <path
            d="M12 2.3 19.9 6.85v9.1L12 20.5 4.1 15.95v-9.1L12 2.3Z"
            stroke="#2563eb"
            strokeWidth="2.1"
            strokeLinejoin="round"
          />
          <path
            d="M12 6.1 16.65 8.8v5.4L12 16.9 7.35 14.2V8.8L12 6.1Z"
            fill="#2563eb"
            fillOpacity="0.18"
          />
          <path
            d="M12 5.4 16.5 13.5H7.5L12 5.4Z"
            fill="#2563eb"
          />
          <path
            d="M12 18.6 8.3 11.9h7.4L12 18.6Z"
            fill="#3b82f6"
            opacity="0.7"
          />
        </svg>
      )

    case 'minimax':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <rect x="3" y="9.5" width="2.6" height="5" rx="1.3" fill="#e11d48" />
          <rect x="7" y="5.5" width="2.6" height="13" rx="1.3" fill="#f43f5e" />
          <rect x="11" y="3.5" width="2.6" height="17" rx="1.3" fill="#e11d48" />
          <rect x="15" y="6.8" width="2.6" height="10.4" rx="1.3" fill="#f43f5e" />
          <rect x="19" y="10" width="2.4" height="4" rx="1.2" fill="#e11d48" />
        </svg>
      )

    case 'xiaomi':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <rect x="2" y="2" width="20" height="20" rx="5.5" fill="#f97316" />
          <path
            d="M6.3 16.2V8.8h5.35c1.6 0 2.55.88 2.55 2.48v4.92h-2.1v-4.55c0-.6-.34-.96-.96-.96H8.4v5.51H6.3Zm3.08-3.8h1.82v3.8H9.38v-3.8Zm6.32-3.6h2.1v7.4h-2.1V8.8Z"
            fill="#ffffff"
          />
        </svg>
      )

    case 'tencent':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <circle cx="12" cy="12" r="8.2" stroke="#0284c7" strokeWidth="2.4" />
          <path
            d="M6.8 14.8c1.9-1.1 3.7-4.9 5.2-4.9s3.3 3.8 5.2 4.9"
            stroke="#38bdf8"
            strokeWidth="2.1"
            strokeLinecap="round"
          />
          <circle cx="12" cy="12" r="2.2" fill="#0284c7" />
        </svg>
      )

    case 'stepfun':
      return (
        <svg
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={baseClass}
          style={monoStyle}
          aria-hidden="true"
        >
          <rect x="3.5" y="14.5" width="5" height="5" rx="1.4" fill="#4f46e5" opacity="0.65" />
          <rect x="9.5" y="9.5" width="5" height="10" rx="1.4" fill="#4f46e5" opacity="0.85" />
          <rect x="15.5" y="4.5" width="5" height="15" rx="1.4" fill="#4f46e5" />
        </svg>
      )

    case 'other':
    default:
      return (
        <Cpu
          size={size}
          className={baseClass}
          style={
            monochrome
              ? { color: 'var(--text-muted)', ...monoStyle }
              : { color: 'var(--text-muted)' }
          }
          aria-hidden="true"
        />
      )
  }
}
