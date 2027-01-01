interface ContextRingProps {
  used?: number
  windowSize?: number
}

export function ContextRing({ used, windowSize }: ContextRingProps) {
  if (!used || !windowSize || windowSize <= 0) return null
  const ratio = Math.min(1, Math.max(0, used / windowSize))
  const r = 6
  const c = 2 * Math.PI * r
  const offset = c * (1 - ratio)
  const pct = Math.round(ratio * 100)
  const strokeColor =
    ratio >= 0.85 ? 'var(--red)' : ratio >= 0.65 ? 'var(--amber)' : 'var(--accent)'

  return (
    <span
      className="inline-flex items-center gap-1"
      title={`上下文占用 ${used.toLocaleString()} / ${windowSize.toLocaleString()} (${pct}%)`}
    >
      <svg width="15" height="15" viewBox="0 0 16 16" className="-rotate-90" aria-hidden="true">
        <circle
          cx="8"
          cy="8"
          r={r}
          fill="none"
          stroke="var(--border-strong)"
          strokeWidth="2"
        />
        <circle
          cx="8"
          cy="8"
          r={r}
          fill="none"
          stroke={strokeColor}
          strokeWidth="2"
          strokeDasharray={c}
          strokeDashoffset={offset}
          strokeLinecap="round"
        />
      </svg>
      <span>{pct}%</span>
    </span>
  )
}
