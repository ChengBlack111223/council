import { resolveAvatarBrand } from '../../modelCatalog'
import type { MemberPreview } from '../../types'
import { getInitials, pickAvatarColor } from '../../utils'
import { CompanyIcon } from './CompanyIcon'

interface AgentAvatarProps {
  name: string
  color?: string
  driverId?: string
  model?: string | null
  size?: number
  showBadge?: boolean
  working?: boolean
  muted?: boolean
  removed?: boolean
}

export function AgentAvatar({
  name,
  color,
  driverId,
  model,
  size = 36,
  showBadge = false,
  working = false,
  muted = false,
  removed = false,
}: AgentAvatarProps) {
  const brand = resolveAvatarBrand({ model, driverId, name })
  const initials = getInitials(name)
  const fontSize = Math.max(10, Math.round(size * (initials.length >= 2 ? 0.34 : 0.42)))
  const baseColor = removed ? '#6b7280' : color || pickAvatarColor(name)
  const tooltip = `${name}${model ? ` · ${model}` : ''}${driverId ? ` (${driverId})` : ''}`
  const shadow = working
    ? '0 0 0 1.5px var(--bg-app), 0 0 0 3px var(--accent)'
    : 'none'

  const badgeSize = Math.max(14, Math.round(size * 0.4))
  const badgeIconSize = Math.max(9, Math.round(size * 0.26))

  return (
    <div
      className="relative inline-flex shrink-0 select-none"
      style={{ width: size, height: size, opacity: removed ? 0.55 : muted ? 0.68 : 1 }}
      title={tooltip}
    >
      {brand.hasBrandIcon ? (
        <div
          className="w-full h-full rounded-full flex items-center justify-center overflow-hidden"
          style={{
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-subtle)',
            color: 'var(--text-primary)',
            boxShadow: shadow,
            filter: removed ? 'grayscale(0.85)' : undefined,
          }}
        >
          <CompanyIcon
            company={brand.company}
            iconSlug={brand.iconSlug}
            size={Math.max(12, Math.round(size * 0.6))}
          />
        </div>
      ) : (
        <div
          className="w-full h-full rounded-full flex items-center justify-center font-semibold text-white tracking-tight"
          style={{
            background: baseColor,
            fontSize,
            boxShadow: shadow,
            filter: removed ? 'grayscale(0.85)' : undefined,
          }}
        >
          {initials}
        </div>
      )}

      {showBadge && brand.driverOverlaySlug && size >= 30 && (
        <span
          className="absolute -bottom-0.5 -right-0.5 flex items-center justify-center rounded-full overflow-hidden"
          style={{
            width: badgeSize,
            height: badgeSize,
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-subtle)',
            boxShadow: 'none',
            color: 'var(--text-primary)',
          }}
        >
          <CompanyIcon
            company="other"
            iconSlug={brand.driverOverlaySlug}
            size={badgeIconSize}
          />
        </span>
      )}

      {working && (
        <span
          className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 rounded-full dot-live border"
          style={{
            background: 'var(--accent)',
            borderColor: 'var(--bg-surface)',
          }}
        />
      )}
    </div>
  )
}

interface MosaicAvatarProps {
  members: MemberPreview[]
  title: string
  size?: number
}

export function MosaicAvatar({ members, title, size = 40 }: MosaicAvatarProps) {
  const active = members.filter((m) => !m.removed).slice(0, 4)

  if (active.length === 0) {
    return (
      <div
        className="shrink-0 rounded-[9px] flex items-center justify-center font-semibold select-none"
        style={{
          width: size,
          height: size,
          background: 'var(--bg-elevated)',
          border: '1px solid var(--border-subtle)',
          color: 'var(--text-secondary)',
          fontSize: Math.round(size * 0.36),
          boxShadow: 'none',
        }}
      >
        {getInitials(title)}
      </div>
    )
  }

  if (active.length === 1) {
    const m = active[0]
    const brand = resolveAvatarBrand({ model: m.model, driverId: m.driver_id, name: m.name })
    if (brand.hasBrandIcon) {
      return (
        <div
          className="shrink-0 rounded-[9px] flex items-center justify-center overflow-hidden select-none"
          style={{
            width: size,
            height: size,
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-subtle)',
            color: 'var(--text-primary)',
            boxShadow: 'none',
          }}
        >
          <CompanyIcon
            company={brand.company}
            iconSlug={brand.iconSlug}
            size={Math.round(size * 0.58)}
          />
        </div>
      )
    }

    const baseColor = m.avatar_color || pickAvatarColor(m.name)
    return (
      <div
        className="shrink-0 rounded-[9px] flex items-center justify-center font-semibold text-white select-none"
        style={{
          width: size,
          height: size,
          background: baseColor,
          fontSize: Math.round(size * 0.36),
          boxShadow: 'none',
        }}
      >
        {getInitials(m.name)}
      </div>
    )
  }

  const rows = active.length <= 2 ? 1 : 2
  const iconSize = active.length === 2 ? 13 : 11

  return (
    <div
      className="shrink-0 rounded-[9px] grid overflow-hidden select-none"
      style={{
        width: size,
        height: size,
        padding: 2.5,
        gap: 2,
        background: 'var(--bg-elevated)',
        border: '1px solid var(--border-subtle)',
        boxShadow: 'none',
        gridTemplateColumns: 'repeat(2, minmax(0, 1fr))',
        gridTemplateRows: `repeat(${rows}, minmax(0, 1fr))`,
      }}
    >
      {active.map((m, idx) => {
        const brand = resolveAvatarBrand({ model: m.model, driverId: m.driver_id, name: m.name })
        const spanTwo = active.length === 3 && idx === 0
        if (brand.hasBrandIcon) {
          return (
            <div
              key={m.id || idx}
              className="rounded-[3.5px] flex items-center justify-center leading-none overflow-hidden"
              style={{
                background: 'var(--bg-surface)',
                border: '1px solid var(--border-subtle)',
                color: 'var(--text-primary)',
                gridColumn: spanTwo ? 'span 2 / span 2' : undefined,
              }}
            >
              <CompanyIcon
                company={brand.company}
                iconSlug={brand.iconSlug}
                size={iconSize}
              />
            </div>
          )
        }

        const baseColor = m.avatar_color || pickAvatarColor(m.name)
        return (
          <div
            key={m.id || idx}
            className="rounded-[3.5px] flex items-center justify-center text-white font-semibold leading-none overflow-hidden"
            style={{
              background: baseColor,
              fontSize: active.length === 2 ? 9 : 8,
              gridColumn: spanTwo ? 'span 2 / span 2' : undefined,
            }}
          >
            {getInitials(m.name).slice(0, 1)}
          </div>
        )
      })}
    </div>
  )
}
