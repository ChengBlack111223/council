import { useState } from 'react'
import { AlertTriangle, CheckCircle2, GitBranch, GitMerge, Loader2 } from 'lucide-react'
import type { HandoffStep, WorktreeConflict } from '../../types'

interface WorktreeCardProps {
  steps: HandoffStep[]
  conflicts: WorktreeConflict[]
  onResolve: (
    stepIndex: number,
    strategy: 'ours' | 'theirs' | 'abort' | 'continue_manual',
  ) => Promise<void>
}

export function WorktreeCard({ steps, conflicts, onResolve }: WorktreeCardProps) {
  const [busyKey, setBusyKey] = useState<string | null>(null)

  if (steps.length === 0 && conflicts.length === 0) return null

  const resolve = async (
    stepIndex: number,
    strategy: 'ours' | 'theirs' | 'abort' | 'continue_manual',
  ) => {
    const key = `${stepIndex}:${strategy}`
    setBusyKey(key)
    try {
      await onResolve(stepIndex, strategy)
    } finally {
      setBusyKey(null)
    }
  }

  return (
    <section
      className="my-3 rounded-2xl border overflow-hidden"
      style={{
        background: 'var(--bg-surface)',
        borderColor: conflicts.length > 0 ? 'var(--red)' : 'var(--border-strong)',
        boxShadow: 'var(--shadow-sm)',
      }}
    >
      <div
        className="flex items-center gap-2 px-4 py-2.5 border-b text-[13px] font-semibold"
        style={{
          background: conflicts.length > 0 ? 'var(--red-soft)' : 'var(--bg-elevated)',
          borderColor: 'var(--border-subtle)',
        }}
      >
        <GitMerge
          size={15}
          style={{ color: conflicts.length > 0 ? 'var(--red)' : 'var(--accent)' }}
        />
        <span>并行 Git Worktree 执行状态</span>
        {conflicts.length > 0 && (
          <span
            className="ml-auto px-2 py-0.5 rounded-full text-[11px] font-semibold"
            style={{ background: 'var(--red)', color: '#fff' }}
          >
            {conflicts.length} 个合并冲突
          </span>
        )}
      </div>

      <div className="p-3.5 space-y-3">
        {steps.length > 0 && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            {steps.map((s, idx) => {
              const num = s.index ?? idx + 1
              const st = (s.status || 'pending').toLowerCase()
              const running = st === 'running' || st === 'working'
              const done = st === 'done' || st === 'merged' || st === 'completed'
              const conflict = st === 'conflict' || st === 'failed'
              return (
                <div
                  key={num}
                  className="rounded-xl border px-3 py-2 text-[12px]"
                  style={{
                    background: 'var(--bg-elevated)',
                    borderColor: conflict ? 'var(--red)' : 'var(--border-subtle)',
                  }}
                >
                  <div className="flex items-center gap-2">
                    {running ? (
                      <Loader2 size={13} className="animate-spin shrink-0" style={{ color: 'var(--accent)' }} />
                    ) : done ? (
                      <CheckCircle2 size={13} className="shrink-0" style={{ color: 'var(--accent)' }} />
                    ) : conflict ? (
                      <AlertTriangle size={13} className="shrink-0" style={{ color: 'var(--red)' }} />
                    ) : (
                      <GitBranch size={13} className="shrink-0" style={{ color: 'var(--text-muted)' }} />
                    )}
                    <span className="font-semibold truncate">
                      Step {num} {s.title ? `· ${s.title}` : ''}
                    </span>
                    <span
                      className="ml-auto text-[11px] px-1.5 py-0.5 rounded"
                      style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                    >
                      {s.status || '待运行'}
                    </span>
                  </div>
                  {(s.branch || s.worktree_branch) && (
                    <div className="mt-1 font-mono text-[11px] truncate" style={{ color: 'var(--text-muted)' }}>
                      分支：{s.branch || s.worktree_branch}
                    </div>
                  )}
                  {s.files_changed && s.files_changed.length > 0 && (
                    <div className="mt-1 text-[11px] truncate" style={{ color: 'var(--text-secondary)' }}>
                      改动 {s.files_changed.length} 个文件：{s.files_changed.slice(0, 3).join(', ')}
                      {s.files_changed.length > 3 ? '…' : ''}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}

        {conflicts.map((c) => (
          <div
            key={c.step_index}
            className="rounded-xl border p-3 space-y-2"
            style={{ background: 'var(--red-soft)', borderColor: 'var(--red)' }}
          >
            <div className="flex items-center gap-2 text-[12.5px] font-semibold" style={{ color: 'var(--red)' }}>
              <AlertTriangle size={14} />
              <span>
                Step {c.step_index} 合并冲突{' '}
                {c.branch || c.worktree_branch ? `(${c.branch || c.worktree_branch})` : ''}
              </span>
            </div>
            {(c.message || c.detail) && (
              <div className="text-[12px]" style={{ color: 'var(--text-primary)' }}>
                {c.message || c.detail}
              </div>
            )}
            <div className="flex flex-wrap gap-1.5">
              {c.files.map((f) => (
                <code
                  key={f}
                  className="text-[11.5px] px-2 py-0.5 rounded border"
                  style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                >
                  {f}
                </code>
              ))}
            </div>
            <div className="flex flex-wrap gap-2 pt-1">
              {(
                [
                  { id: 'ours', label: '采用当前' },
                  { id: 'theirs', label: '采用分支' },
                  { id: 'abort', label: '中止' },
                  { id: 'continue_manual', label: '手动处理' },
                ] as const
              ).map((btn) => (
                <button
                  key={btn.id}
                  type="button"
                  disabled={busyKey !== null}
                  onClick={() => resolve(c.step_index, btn.id)}
                  className="px-3 py-1.5 rounded-lg text-[12px] font-medium border cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-50"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-strong)',
                    color: 'var(--text-primary)',
                  }}
                >
                  {busyKey === `${c.step_index}:${btn.id}` ? '处理中...' : btn.label}
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}
