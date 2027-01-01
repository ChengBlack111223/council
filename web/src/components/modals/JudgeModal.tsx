import { useEffect, useMemo, useState } from 'react'
import { Loader2, Scale } from 'lucide-react'
import type { RoomMember } from '../../types'
import { Modal } from '../ui/Modal'

export interface JudgeModalProps {
  open: boolean
  onClose: () => void
  members: RoomMember[]
  hasWorkspace: boolean
  promptSeq?: number | null
  onSubmit: (payload: {
    judge_member_id?: string
    prompt_seq?: number | null
    include_diffs: boolean
    save_to_memory: boolean
    focus?: string
  }) => Promise<void>
}

export function JudgeModal({
  open,
  onClose,
  members,
  hasWorkspace,
  promptSeq,
  onSubmit,
}: JudgeModalProps) {
  const activeMembers = useMemo(
    () => members.filter((m) => !m.removed),
    [members],
  )

  const defaultMemberId = useMemo(() => {
    const lead = activeMembers.find((m) => m.is_lead)
    return (lead || activeMembers[0])?.id || ''
  }, [activeMembers])

  const [judgeMemberId, setJudgeMemberId] = useState('')
  const [includeDiffs, setIncludeDiffs] = useState(true)
  const [saveToMemory, setSaveToMemory] = useState(false)
  const [focus, setFocus] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setJudgeMemberId(defaultMemberId)
    setIncludeDiffs(hasWorkspace)
    setSaveToMemory(false)
    setFocus('')
    setError(null)
    setBusy(false)
  }, [open, defaultMemberId, hasWorkspace])

  const handleConfirm = async () => {
    if (busy) return
    setError(null)
    setBusy(true)
    try {
      await onSubmit({
        judge_member_id: judgeMemberId || undefined,
        prompt_seq: promptSeq ?? undefined,
        include_diffs: hasWorkspace ? includeDiffs : false,
        save_to_memory: hasWorkspace ? saveToMemory : false,
        focus: focus.trim() || undefined,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : '发起 AI 裁判总结失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="AI 裁判与共识总结"
      subtitle="指定一位成员汇总本轮观点、关键分歧与推荐方案"
      maxWidth={480}
      footer={
        <>
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className="council-btn-surface px-4 py-2 rounded-xl text-[13px] font-medium cursor-pointer disabled:opacity-50"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy || activeMembers.length === 0}
            onClick={() => void handleConfirm()}
            className="council-btn-primary inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Scale size={14} />}
            <span>{busy ? '总结中...' : '开始总结 / 裁判'}</span>
          </button>
        </>
      }
    >
      <div className="space-y-4 text-[13px]">
        {error && (
          <div
            className="px-3 py-2 rounded-xl text-[12.5px]"
            style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
          >
            {error}
          </div>
        )}

        {promptSeq != null && (
          <div
            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11.5px] font-mono tabular-nums"
            style={{
              background: 'var(--bg-elevated)',
              borderColor: 'var(--border-subtle)',
              color: 'var(--text-secondary)',
            }}
          >
            针对提问消息 #{promptSeq}
          </div>
        )}

        <label className="block space-y-1.5">
          <span className="font-medium block">裁判成员</span>
          {activeMembers.length === 0 ? (
            <div
              className="px-3 py-2.5 rounded-xl border text-[12.5px]"
              style={{
                background: 'var(--bg-elevated)',
                borderColor: 'var(--border-subtle)',
                color: 'var(--text-muted)',
              }}
            >
              当前群聊暂无可用成员，请先邀请成员进群。
            </div>
          ) : (
            <select
              value={judgeMemberId}
              onChange={(e) => setJudgeMemberId(e.target.value)}
              className="w-full px-3 py-2 rounded-xl border text-[13px]"
              style={{
                background: 'var(--bg-input)',
                borderColor: 'var(--border-strong)',
              }}
            >
              {activeMembers.map((m) => {
                const driverMeta = m.model ? `${m.driver_id} / ${m.model}` : m.driver_id
                return (
                  <option key={m.id} value={m.id}>
                    {m.name}
                    {m.is_lead ? '（主管）' : ''} — {driverMeta}
                  </option>
                )
              })}
            </select>
          )}
        </label>

        {hasWorkspace && (
          <div
            className="rounded-xl border p-3 space-y-2.5"
            style={{
              background: 'var(--bg-elevated)',
              borderColor: 'var(--border-subtle)',
            }}
          >
            <label className="flex items-start gap-2.5 text-[12.5px] cursor-pointer">
              <input
                type="checkbox"
                checked={includeDiffs}
                onChange={(e) => setIncludeDiffs(e.target.checked)}
                className="mt-0.5 accent-[var(--ink)]"
              />
              <span className="leading-snug">附带各成员代码改动 Diff</span>
            </label>
            <label className="flex items-start gap-2.5 text-[12.5px] cursor-pointer">
              <input
                type="checkbox"
                checked={saveToMemory}
                onChange={(e) => setSaveToMemory(e.target.checked)}
                className="mt-0.5 accent-[var(--ink)]"
              />
              <span className="leading-snug">
                自动将结论写入项目记忆 (<code className="font-mono text-[11.5px]">.council/memory.md</code>)
              </span>
            </label>
          </div>
        )}

        <label className="block space-y-1.5">
          <span className="font-medium block">评判侧重点（可选）</span>
          <input
            value={focus}
            onChange={(e) => setFocus(e.target.value)}
            placeholder="例如：重点对比性能、可维护性与风险"
            className="w-full px-3 py-2 rounded-xl border text-[13px]"
            style={{
              background: 'var(--bg-input)',
              borderColor: 'var(--border-strong)',
            }}
          />
        </label>
      </div>
    </Modal>
  )
}
