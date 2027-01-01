import { useEffect, useState } from 'react'
import {
  ArrowDown,
  ArrowUp,
  Check,
  Edit3,
  Eye,
  GitFork,
  Plus,
  RotateCcw,
  ShieldAlert,
  Trash2,
} from 'lucide-react'
import type { HandoffStep, RoomMember } from '../../types'
import { Markdown } from '../ui/Markdown'

interface ApprovalGateCardProps {
  planContent: string
  handoffs: HandoffStep[]
  members: RoomMember[]
  hasWorkspace: boolean
  defaultParallelWorktrees?: boolean
  onApprove: (payload: {
    action: 'approve' | 'revise' | 'edit_handoffs'
    handoffs: HandoffStep[]
    plan_content: string
    message: string
    parallel_worktrees: boolean
  }) => Promise<void>
}

function normalizeDeliverables(val?: string | string[]): string {
  if (Array.isArray(val)) return val.join('\n')
  return val || ''
}

function normalizeStep(s: HandoffStep, i: number): HandoffStep {
  return {
    ...s,
    index: s.index ?? i + 1,
    deliverables: normalizeDeliverables(s.deliverables),
    depends_on: s.depends_on || [],
  }
}

export function ApprovalGateCard({
  planContent,
  handoffs,
  members,
  hasWorkspace,
  defaultParallelWorktrees = false,
  onApprove,
}: ApprovalGateCardProps) {
  const activeMembers = members.filter((m) => !m.removed)
  const [plan, setPlan] = useState(planContent)
  const [planMode, setPlanMode] = useState<'preview' | 'edit'>('preview')
  const [steps, setSteps] = useState<HandoffStep[]>(() =>
    handoffs.length > 0 ? handoffs.map(normalizeStep) : [],
  )
  const [parallelWorktrees, setParallelWorktrees] = useState(defaultParallelWorktrees)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState<'approve' | 'revise' | null>(null)

  useEffect(() => {
    setPlan(planContent)
  }, [planContent])

  useEffect(() => {
    if (handoffs.length > 0) {
      setSteps(handoffs.map(normalizeStep))
    }
  }, [handoffs])

  const updateStep = (idx: number, patch: Partial<HandoffStep>) => {
    setSteps((prev) => prev.map((s, i) => (i === idx ? { ...s, ...patch } : s)))
  }

  const moveStep = (idx: number, dir: -1 | 1) => {
    setSteps((prev) => {
      const target = idx + dir
      if (target < 0 || target >= prev.length) return prev
      const next = [...prev]
      ;[next[idx], next[target]] = [next[target], next[idx]]
      return next.map((s, i) => ({ ...s, index: i + 1 }))
    })
  }

  const removeStep = (idx: number) => {
    setSteps((prev) => {
      const removedIndex = prev[idx].index ?? idx + 1
      return prev
        .filter((_, i) => i !== idx)
        .map((s, i) => ({
          ...s,
          index: i + 1,
          depends_on: (s.depends_on || []).filter((d) => d !== removedIndex),
        }))
    })
  }

  const addStep = () => {
    const first = activeMembers[0]?.id || ''
    const second = activeMembers[1]?.id || first
    setSteps((prev) => [
      ...prev,
      {
        index: prev.length + 1,
        from: first,
        to: second,
        title: `步骤 ${prev.length + 1}`,
        goal: '',
        deliverables: '',
        acceptance: '',
        depends_on: [],
      },
    ])
  }

  const toggleDep = (idx: number, depStepNum: number) => {
    setSteps((prev) =>
      prev.map((s, i) => {
        if (i !== idx) return s
        const curr = new Set(s.depends_on || [])
        if (curr.has(depStepNum)) curr.delete(depStepNum)
        else curr.add(depStepNum)
        return { ...s, depends_on: Array.from(curr).sort((a, b) => a - b) }
      }),
    )
  }

  const submit = async (action: 'approve' | 'revise') => {
    setBusy(action)
    try {
      await onApprove({
        action,
        handoffs: steps.map((s, i) => ({ ...s, index: i + 1 })),
        plan_content: plan,
        message: feedback.trim(),
        parallel_worktrees: parallelWorktrees,
      })
    } finally {
      setBusy(null)
    }
  }

  return (
    <section
      className="my-4 rounded-2xl border overflow-hidden"
      style={{
        background: 'var(--bg-surface)',
        borderColor: 'var(--border-strong)',
        boxShadow: 'var(--shadow-sm)',
      }}
    >
      <div
        className="flex items-center justify-between gap-3 px-4 py-3 border-b"
        style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <span
            className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0"
            style={{ background: 'var(--amber-soft)', color: 'var(--amber)' }}
          >
            <ShieldAlert size={16} />
          </span>
          <div className="min-w-0">
            <div className="text-[14px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              等待人工批准 · 方案与交接清单
            </div>
            <div className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              审阅或直接修改执行计划与步骤依赖，确认后开始 Phase 2 执行
            </div>
          </div>
        </div>
        {hasWorkspace && (
          <label
            className="flex items-center gap-2 text-[12px] font-medium px-2.5 py-1.5 rounded-lg border shrink-0 cursor-pointer select-none"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--border-strong)',
              color: 'var(--text-primary)',
            }}
          >
            <input
              type="checkbox"
              checked={parallelWorktrees}
              onChange={(e) => setParallelWorktrees(e.target.checked)}
              className="accent-[var(--ink)]"
            />
            <GitFork size={13} style={{ color: 'var(--text-secondary)' }} />
            <span>启用并行 Git Worktree</span>
          </label>
        )}
      </div>

      <div className="p-4 space-y-4">
        {/* COUNCIL_PLAN.md preview/editor */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <span className="text-[12.5px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              COUNCIL_PLAN.md
            </span>
            <div
              className="inline-flex rounded-lg p-0.5 border text-[11.5px]"
              style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
            >
              <button
                type="button"
                onClick={() => setPlanMode('preview')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md cursor-pointer transition-colors ${
                  planMode === 'preview'
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-medium shadow-[var(--shadow-xs)]'
                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Eye size={12} />
                预览
              </button>
              <button
                type="button"
                onClick={() => setPlanMode('edit')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md cursor-pointer transition-colors ${
                  planMode === 'edit'
                    ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-medium shadow-[var(--shadow-xs)]'
                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Edit3 size={12} />
                编辑
              </button>
            </div>
          </div>

          {planMode === 'preview' ? (
            <div
              className="rounded-xl border p-3 max-h-[240px] overflow-y-auto scroller"
              style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
            >
              {plan.trim() ? (
                <Markdown content={plan} />
              ) : (
                <span className="text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
                  暂无计划内容，可切换到「编辑」填写。
                </span>
              )}
            </div>
          ) : (
            <textarea
              value={plan}
              onChange={(e) => setPlan(e.target.value)}
              rows={8}
              placeholder="在此编辑 COUNCIL_PLAN.md 内容..."
              className="w-full rounded-xl border p-3 text-[12.5px] font-mono leading-relaxed resize-y scroller"
              style={{
                background: 'var(--bg-input)',
                borderColor: 'var(--border-strong)',
                color: 'var(--text-primary)',
              }}
            />
          )}
        </div>

        {/* Visual handoff.json editor */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <span className="text-[12.5px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              交接步骤 (handoff.json · {steps.length})
            </span>
            <button
              type="button"
              onClick={addStep}
              className="council-btn-surface inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
            >
              <Plus size={13} />
              添加步骤
            </button>
          </div>

          {steps.length === 0 ? (
            <div
              className="rounded-xl border border-dashed p-4 text-center text-[12.5px]"
              style={{ borderColor: 'var(--border-strong)', color: 'var(--text-muted)' }}
            >
              尚未定义交接步骤，点击「添加步骤」编排执行顺序
            </div>
          ) : (
            <div className="space-y-2.5">
              {steps.map((step, idx) => {
                const stepNum = step.index ?? idx + 1
                const possibleDeps = steps
                  .map((other, oi) => ({ num: other.index ?? oi + 1, title: other.title }))
                  .filter((d) => d.num !== stepNum && d.num < stepNum)

                return (
                  <div
                    key={idx}
                    className="rounded-xl border p-3 space-y-2.5"
                    style={{
                      background: 'var(--bg-elevated)',
                      borderColor: step.needs_reassignment
                        ? 'var(--amber)'
                        : 'var(--border-subtle)',
                    }}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className="px-2 py-0.5 rounded-md text-[11.5px] font-mono font-semibold"
                        style={{ background: 'var(--bg-chip)', color: 'var(--text-primary)' }}
                      >
                        Step {stepNum}
                      </span>
                      <input
                        value={step.title || ''}
                        onChange={(e) => updateStep(idx, { title: e.target.value })}
                        placeholder="步骤标题"
                        className="flex-1 min-w-[140px] px-2.5 py-1 rounded-lg border text-[12.5px] font-medium"
                        style={{
                          background: 'var(--bg-input)',
                          borderColor: 'var(--border-subtle)',
                        }}
                      />
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          onClick={() => moveStep(idx, -1)}
                          disabled={idx === 0}
                          aria-label="上移步骤"
                          className="p-1 rounded hover:bg-[var(--bg-hover)] disabled:opacity-35 cursor-pointer"
                        >
                          <ArrowUp size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={() => moveStep(idx, 1)}
                          disabled={idx === steps.length - 1}
                          aria-label="下移步骤"
                          className="p-1 rounded hover:bg-[var(--bg-hover)] disabled:opacity-35 cursor-pointer"
                        >
                          <ArrowDown size={13} />
                        </button>
                        <button
                          type="button"
                          onClick={() => removeStep(idx)}
                          aria-label="删除步骤"
                          className="p-1 rounded hover:bg-[var(--red-soft)] cursor-pointer"
                          style={{ color: 'var(--red)' }}
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      <label className="text-[11.5px] flex items-center gap-1.5">
                        <span className="shrink-0" style={{ color: 'var(--text-muted)' }}>
                          发起
                        </span>
                        <select
                          value={step.from || ''}
                          onChange={(e) => updateStep(idx, { from: e.target.value })}
                          className="flex-1 px-2 py-1 rounded-lg border text-[12px]"
                          style={{
                            background: 'var(--bg-input)',
                            borderColor: 'var(--border-subtle)',
                          }}
                        >
                          <option value="">选择成员</option>
                          {activeMembers.map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label className="text-[11.5px] flex items-center gap-1.5">
                        <span className="shrink-0" style={{ color: 'var(--text-muted)' }}>
                          执行
                        </span>
                        <select
                          value={step.to || ''}
                          onChange={(e) => updateStep(idx, { to: e.target.value })}
                          className="flex-1 px-2 py-1 rounded-lg border text-[12px]"
                          style={{
                            background: 'var(--bg-input)',
                            borderColor: 'var(--border-subtle)',
                          }}
                        >
                          <option value="">选择成员</option>
                          {activeMembers.map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.name}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                      <textarea
                        value={step.goal || ''}
                        onChange={(e) => updateStep(idx, { goal: e.target.value })}
                        rows={2}
                        placeholder="目标 (goal)"
                        className="px-2.5 py-1.5 rounded-lg border text-[12px] resize-y"
                        style={{
                          background: 'var(--bg-input)',
                          borderColor: 'var(--border-subtle)',
                        }}
                      />
                      <textarea
                        value={normalizeDeliverables(step.deliverables)}
                        onChange={(e) => updateStep(idx, { deliverables: e.target.value })}
                        rows={2}
                        placeholder="交付物 (deliverables)"
                        className="px-2.5 py-1.5 rounded-lg border text-[12px] resize-y"
                        style={{
                          background: 'var(--bg-input)',
                          borderColor: 'var(--border-subtle)',
                        }}
                      />
                      <textarea
                        value={step.acceptance || ''}
                        onChange={(e) => updateStep(idx, { acceptance: e.target.value })}
                        rows={2}
                        placeholder="验收标准 (acceptance)"
                        className="px-2.5 py-1.5 rounded-lg border text-[12px] resize-y"
                        style={{
                          background: 'var(--bg-input)',
                          borderColor: 'var(--border-subtle)',
                        }}
                      />
                    </div>

                    {possibleDeps.length > 0 && (
                      <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
                        <span style={{ color: 'var(--text-muted)' }}>前置依赖 (depends_on)：</span>
                        {possibleDeps.map((d) => {
                          const checked = (step.depends_on || []).includes(d.num)
                          return (
                            <label
                              key={d.num}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border cursor-pointer"
                              style={{
                                background: checked ? 'var(--bg-elevated)' : 'var(--bg-input)',
                                borderColor: checked ? 'var(--ink)' : 'var(--border-subtle)',
                                color: checked ? 'var(--text-primary)' : 'var(--text-secondary)',
                              }}
                            >
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => toggleDep(idx, d.num)}
                                className="accent-[var(--ink)]"
                              />
                              <span>
                                Step {d.num}
                                {d.title ? ` · ${d.title.slice(0, 12)}` : ''}
                              </span>
                            </label>
                          )
                        })}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {/* Feedback note */}
        <textarea
          value={feedback}
          onChange={(e) => setFeedback(e.target.value)}
          rows={2}
          placeholder="可选：补充批准说明或打回修改意见..."
          className="w-full rounded-xl border px-3 py-2 text-[12.5px] resize-y"
          style={{
            background: 'var(--bg-input)',
            borderColor: 'var(--border-subtle)',
          }}
        />

        {/* Big crisp action buttons */}
        <div className="flex flex-wrap items-center justify-end gap-2.5 pt-1">
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => submit('revise')}
            className="council-btn-surface inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-[13px] font-medium cursor-pointer"
          >
            <RotateCcw size={14} />
            {busy === 'revise' ? '正在打回...' : '打回修改'}
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={() => submit('approve')}
            className="council-btn-primary inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            <Check size={15} />
            {busy === 'approve' ? '正在启动...' : '批准并开始执行'}
          </button>
        </div>
      </div>
    </section>
  )
}
