import { useState } from 'react'
import { Wrench, Send } from 'lucide-react'
import type { HandoffStep, RoomMember } from '../../types'

interface FixDispatchCardProps {
  members: RoomMember[]
  onDispatch: (payload: { handoffs: HandoffStep[]; message?: string }) => Promise<void>
}

export function FixDispatchCard({ members, onDispatch }: FixDispatchCardProps) {
  const active = members.filter((m) => !m.removed)
  const [fromId, setFromId] = useState(active[0]?.id || '')
  const [toId, setToId] = useState(active[1]?.id || active[0]?.id || '')
  const [goal, setGoal] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    if (!goal.trim() && !message.trim()) return
    setBusy(true)
    try {
      await onDispatch({
        handoffs: [
          {
            from: fromId || active[0]?.id || '',
            to: toId || active[0]?.id || '',
            title: '审查修复',
            goal: goal.trim() || message.trim(),
          },
        ],
        message: message.trim() || undefined,
      })
      setGoal('')
      setMessage('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section
      className="my-3 rounded-2xl border overflow-hidden"
      style={{ background: 'var(--bg-surface)', borderColor: 'var(--blue)' }}
    >
      <div
        className="flex items-center gap-2 px-4 py-2.5 border-b text-[13px] font-semibold"
        style={{ background: 'var(--blue-soft)', borderColor: 'var(--border-subtle)', color: 'var(--text-primary)' }}
      >
        <Wrench size={15} style={{ color: 'var(--blue)' }} />
        <span>Phase 3 定向修复派发</span>
      </div>
      <div className="p-3.5 space-y-2.5">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          <label className="text-[12px] flex items-center gap-2">
            <span className="shrink-0" style={{ color: 'var(--text-muted)' }}>
              发起方
            </span>
            <select
              value={fromId}
              onChange={(e) => setFromId(e.target.value)}
              className="flex-1 px-2.5 py-1.5 rounded-lg border text-[12.5px]"
              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
            >
              {active.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </label>
          <label className="text-[12px] flex items-center gap-2">
            <span className="shrink-0" style={{ color: 'var(--text-muted)' }}>
              执行方
            </span>
            <select
              value={toId}
              onChange={(e) => setToId(e.target.value)}
              className="flex-1 px-2.5 py-1.5 rounded-lg border text-[12.5px]"
              style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
            >
              {active.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
          </label>
        </div>

        <input
          value={goal}
          onChange={(e) => setGoal(e.target.value)}
          placeholder="修复目标（例如：修复并发竞争与边界校验）"
          className="w-full px-3 py-1.5 rounded-lg border text-[12.5px]"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
        />

        <textarea
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          rows={2}
          placeholder="具体修复指令或上下文说明（可选）"
          className="w-full px-3 py-1.5 rounded-lg border text-[12.5px] resize-y"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
        />

        <div className="flex justify-end">
          <button
            type="button"
            disabled={busy || (!goal.trim() && !message.trim())}
            onClick={submit}
            className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl text-[12.5px] font-semibold cursor-pointer disabled:opacity-45"
            style={{ background: 'var(--blue)', color: '#fff' }}
          >
            <Send size={13} />
            {busy ? '正在派发...' : '派发修复'}
          </button>
        </div>
      </div>
    </section>
  )
}
