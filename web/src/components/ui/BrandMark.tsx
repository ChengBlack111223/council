export function BrandMark({ size = 24, className }: { size?: number; className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      width={size}
      height={size}
      fill="none"
      className={className}
      aria-hidden="true"
    >
      <rect x="1" y="1" width="30" height="30" rx="8" fill="#18181b" />
      <rect
        x="1.5"
        y="1.5"
        width="29"
        height="29"
        rx="7.5"
        stroke="rgba(255,255,255,0.09)"
        strokeWidth="0.75"
      />
      {/* Open "C" roundtable arc */}
      <path
        d="M21.52 10.48 A7.8 7.8 0 1 0 21.52 21.52"
        stroke="#fafafa"
        strokeWidth="2.55"
        strokeLinecap="round"
      />
      {/* Orbital agent nodes */}
      <circle cx="12.1" cy="9.25" r="2.05" fill="#fafafa" stroke="#18181b" strokeWidth="1.05" />
      <circle cx="12.1" cy="22.75" r="2.05" fill="#fafafa" stroke="#18181b" strokeWidth="1.05" />
      {/* Emerald-teal keystone node at the opening */}
      <circle cx="23.8" cy="16" r="2.35" fill="#14b8a6" />
    </svg>
  )
}
