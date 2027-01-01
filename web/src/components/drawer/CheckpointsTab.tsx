import { useState } from 'react'
import { FolderPlus, GitBranch, GitCommitHorizontal, Loader2, Plus, RefreshCw, RotateCcw } from 'lucide-react'
import type { CheckpointItem } from '../../types'
import { formatShortTime } from '../../utils'

interface CheckpointsTabProps {
  hasWorkspace: boolean
  workspaceIsGit?: boolean
  checkpoints: CheckpointItem[]
  onRefresh: () => Promise<void>
  onCreate: (message: string) => Promise<void>
  onRequestRestore: (cp: CheckpointItem) => void
  onBindWorkspace: () => Promise<void>
  onInitRoomGit?: () => Promise<void> | void
}

export function CheckpointsTab({
  hasWorkspace,
  workspaceIsGit,
  checkpoints,
  onRefresh,
  onCreate,
  onRequestRestore,
  onBindWorkspace,
  onInitRoomGit,
}: CheckpointsTabProps) {
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [initBusy, setInitBusy] = useState(false)

  if (!hasWorkspace) {
    return (
      <div className="py-12 text-center space-y-3">
        <div className="text-[14px] font-semibold">未绑定工作区</div>
        <p className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
          绑定 Git 仓库后，Council 可创建隐藏 Ref 快照，随时无损回滚且不修改 HEAD/分支。
        </p>
        <button
          type="button"
          onClick={onBindWorkspace}
          className="council-btn-primary inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-semibold cursor-pointer"
        >
          <FolderPlus size={14} />
          绑定文件夹
        </button>
      </div>
    )
  }

  const handleInitGit = async () => {
    if (!onInitRoomGit || initBusy) return
    setInitBusy(true)
    try {
      await onInitRoomGit()
    } finally {
      setInitBusy(false)
    }
  }

  if (hasWorkspace && workspaceIsGit === false) {
    return (
      <div
        className="rounded-xl border p-4 space-y-3 text-center"
        style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
      >
        <div
          className="mx-auto w-9 h-9 rounded-full border flex items-center justify-center"
          style={{
            background: 'var(--bg-surface)',
            borderColor: 'var(--border-strong)',
            color: 'var(--text-secondary)',
          }}
        >
          <GitBranch size={17} />
        </div>
        <div className="space-y-1">
          <div className="text-[13.5px] font-semibold" style={{ color: 'var(--text-primary)' }}>
            尚未启用 Git 快照
          </div>
          <p className="text-[12px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
            Council 使用隐藏 Git Ref 保存工作区快照，不会污染分支历史或改动当前 HEAD。初始化后即可自动备份并在改动出错时一键无损回滚。
          </p>
        </div>
        <button
          type="button"
          disabled={initBusy || !onInitRoomGit}
          onClick={() => void handleInitGit()}
          className="council-btn-primary w-full inline-flex items-center justify-center gap-1.5 py-2 px-3.5 rounded-xl text-[12.5px] font-semibold cursor-pointer"
        >
          {initBusy ? (
            <Loader2 size={14} className="animate-spin" />
          ) : (
            <GitBranch size={14} />
          )}
          <span>{initBusy ? '初始化中...' : '初始化 Git 并开启快照'}</span>
        </button>
      </div>
    )
  }

  const handleCreate = async () => {
    setBusy(true)
    try {
      await onCreate(message.trim())
      setMessage('')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-3.5">
      <div
        className="rounded-xl border p-3 space-y-2"
        style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
      >
        <div className="flex items-center justify-between">
          <span className="text-[12.5px] font-semibold">创建隐藏快照</span>
          <button
            type="button"
            onClick={() => void onRefresh()}
            aria-label="刷新快照列表"
            className="p-1 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
            style={{ color: 'var(--text-secondary)' }}
          >
            <RefreshCw size={13} />
          </button>
        </div>
        <input
          value={message}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void handleCreate()
          }}
          placeholder="快照说明（可选，例如：重构前备份）"
          className="w-full px-2.5 py-1.5 rounded-lg border text-[12.5px]"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
        />
        <button
          type="button"
          disabled={busy}
          onClick={handleCreate}
          className="council-btn-primary w-full inline-flex items-center justify-center gap-1.5 py-1.5 rounded-lg text-[12.5px] font-semibold cursor-pointer"
        >
          <Plus size={14} />
          {busy ? '创建中...' : '创建快照'}
        </button>
        <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
          使用隐藏 Git Ref 存储，不会修改当前 HEAD 或分支历史。
        </div>
      </div>

      <div className="space-y-2">
        {checkpoints.length === 0 ? (
          <div className="py-8 text-center text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
            暂无快照记录
          </div>
        ) : (
          checkpoints.map((cp) => {
            const kindBadge = cp.kind?.startsWith('auto_')
              ? '自动'
              : cp.kind === 'safety_backup'
                ? '回滚备份'
                : null
            return (
              <div
                key={cp.id}
                className="rounded-xl border p-3 space-y-1.5"
                style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="flex items-start gap-2">
                  <GitCommitHorizontal size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--text-secondary)' }} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-start justify-between gap-2">
                      <div className="text-[12.5px] font-medium leading-snug break-words min-w-0 flex-1">
                        {cp.message || `快照 ${cp.id}`}
                      </div>
                      {kindBadge && (
                        <span
                          className="px-1.5 py-[1px] rounded border text-[10px] font-medium shrink-0 whitespace-nowrap"
                          style={{
                            background: 'var(--bg-chip)',
                            borderColor: 'var(--border-subtle)',
                            color: 'var(--text-secondary)',
                          }}
                        >
                          {kindBadge}
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] font-mono truncate mt-0.5" style={{ color: 'var(--text-muted)' }}>
                      {cp.ref}
                    </div>
                  </div>
                </div>

                <div className="flex items-center justify-between pt-1 text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                  <div className="flex items-center gap-2">
                    <span>{formatShortTime(cp.created_at)}</span>
                    {cp.files_changed !== undefined && (
                      <span>
                        {Array.isArray(cp.files_changed) ? cp.files_changed.length : cp.files_changed}{' '}
                        个改动文件
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() => onRequestRestore(cp)}
                    className="council-btn-surface inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-medium cursor-pointer"
                  >
                    <RotateCcw size={11} />
                    回滚到此快照
                  </button>
                </div>
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}
