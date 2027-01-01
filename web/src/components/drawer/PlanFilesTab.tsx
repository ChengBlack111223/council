import { useEffect, useState } from 'react'
import {
  Check,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileText,
  Folder,
  FolderPlus,
  Paperclip,
  RefreshCw,
  Save,
} from 'lucide-react'
import { api } from '../../api'
import type { AttachmentChip, FileEntry, RoomDetail } from '../../types'

function joinWorkspacePath(root: string, relPath: string): string {
  if (!relPath) return root
  if (/^[a-zA-Z]:[\\/]/.test(relPath) || relPath.startsWith('\\\\') || relPath.startsWith('/')) {
    return relPath
  }
  const sep = root.includes('\\') ? '\\' : '/'
  const cleanRoot = root.replace(/[\\/]+$/, '')
  const cleanRel = relPath.replace(/^[\\/]+/, '').replace(/[\\/]+/g, sep)
  return cleanRoot ? `${cleanRoot}${sep}${cleanRel}` : cleanRel
}

interface PlanFilesTabProps {
  detail: RoomDetail
  onSavePlan: (content: string) => Promise<void>
  onAddAttachment: (att: AttachmentChip) => void
  onBindWorkspace: () => Promise<void>
}

export function PlanFilesTab({
  detail,
  onSavePlan,
  onAddAttachment,
  onBindWorkspace,
}: PlanFilesTabProps) {
  const { room, plan_content } = detail
  const [mode, setMode] = useState<'plan' | 'memory' | 'files'>('plan')
  const [planDraft, setPlanDraft] = useState(plan_content || '')
  const [saving, setSaving] = useState(false)

  // Project memory state (.council/memory.md)
  const [memoryDraft, setMemoryDraft] = useState('')
  const [memoryPath, setMemoryPath] = useState('.council/memory.md')
  const [memoryExists, setMemoryExists] = useState(false)
  const [memoryLoading, setMemoryLoading] = useState(false)
  const [memorySaving, setMemorySaving] = useState(false)
  const [memorySavedAt, setMemorySavedAt] = useState<number | null>(null)
  const [memoryError, setMemoryError] = useState<string | null>(null)
  const [memoryLoadedKey, setMemoryLoadedKey] = useState<string | null>(null)

  // Lazy file tree state
  const [dirMap, setDirMap] = useState<Record<string, FileEntry[]>>({})
  const [expanded, setExpanded] = useState<Record<string, boolean>>({ '': true })
  const [previewPath, setPreviewPath] = useState<string | null>(null)
  const [previewContent, setPreviewContent] = useState<string>('')
  const [previewTruncated, setPreviewTruncated] = useState(false)
  const [workspaceRoot, setWorkspaceRoot] = useState<string>('')
  const [loadingPath, setLoadingPath] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const roomKey = `${room.id}:${room.workspace || ''}`

  useEffect(() => {
    setPlanDraft(plan_content || '')
  }, [room.id, plan_content])

  useEffect(() => {
    setDirMap({})
    setExpanded({ '': true })
    setPreviewPath(null)
    setPreviewContent('')
    setPreviewTruncated(false)
    setWorkspaceRoot('')
    setLoadingPath(null)
    setError(null)
    setMemoryDraft('')
    setMemoryPath('.council/memory.md')
    setMemoryExists(false)
    setMemorySavedAt(null)
    setMemoryError(null)
    setMemoryLoadedKey(null)
  }, [room.id, room.workspace])

  const loadMemory = async () => {
    if (!room.has_workspace) return
    const targetRoomId = room.id
    const targetKey = roomKey
    setMemoryLoading(true)
    setMemoryError(null)
    try {
      const res = await api.getRoomMemory(targetRoomId)
      setMemoryDraft(res.content || '')
      setMemoryPath(res.path || '.council/memory.md')
      setMemoryExists(Boolean(res.exists))
      setMemoryLoadedKey(targetKey)
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : '读取项目记忆失败')
    } finally {
      setMemoryLoading(false)
    }
  }

  useEffect(() => {
    if (mode === 'memory' && room.has_workspace && memoryLoadedKey !== roomKey) {
      void loadMemory()
    }
  }, [mode, room.id, room.has_workspace, roomKey, memoryLoadedKey])

  const loadDir = async (relPath: string) => {
    if (!room.has_workspace) return
    setLoadingPath(relPath)
    setError(null)
    try {
      const res = await api.getFiles(room.id, relPath)
      if (res.root) setWorkspaceRoot(res.root)
      if (res.kind === 'dir') {
        setDirMap((prev) => ({ ...prev, [relPath]: res.entries || [] }))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取目录失败')
    } finally {
      setLoadingPath(null)
    }
  }

  useEffect(() => {
    if (mode === 'files' && room.has_workspace && !dirMap['']) {
      void loadDir('')
    }
  }, [mode, room.id, room.has_workspace])

  if (!room.has_workspace) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-6 text-center gap-3">
        <div className="text-[14px] font-semibold">未绑定工作区</div>
        <p className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
          绑定文件夹后可在线编辑 COUNCIL_PLAN.md、.council/memory.md 并浏览项目文件树。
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

  const toggleDir = async (entry: FileEntry) => {
    const isOpen = Boolean(expanded[entry.path])
    if (isOpen) {
      setExpanded((prev) => ({ ...prev, [entry.path]: false }))
      return
    }
    setExpanded((prev) => ({ ...prev, [entry.path]: true }))
    if (!dirMap[entry.path]) {
      await loadDir(entry.path)
    }
  }

  const openFile = async (entry: FileEntry) => {
    setLoadingPath(entry.path)
    setError(null)
    try {
      const res = await api.getFiles(room.id, entry.path)
      if (res.root) setWorkspaceRoot(res.root)
      setPreviewPath(entry.path)
      setPreviewContent(res.content || '')
      setPreviewTruncated(Boolean(res.truncated))
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取文件失败')
    } finally {
      setLoadingPath(null)
    }
  }

  const renderTree = (parentPath: string, depth: number) => {
    const entries = dirMap[parentPath] || []
    return entries.map((entry) => {
      const isDir = entry.kind === 'dir'
      const isOpen = Boolean(expanded[entry.path])
      return (
        <div key={entry.path}>
          <button
            type="button"
            onClick={() => (isDir ? void toggleDir(entry) : void openFile(entry))}
            className="w-full flex items-center gap-1.5 py-1 pr-2 rounded-md text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] text-left"
            style={{
              paddingLeft: 8 + depth * 14,
              background: previewPath === entry.path ? 'var(--bg-active)' : 'transparent',
            }}
          >
            {isDir ? (
              <>
                {isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                <Folder size={13} style={{ color: 'var(--amber)' }} className="shrink-0" />
              </>
            ) : (
              <>
                <span className="w-3 shrink-0" />
                <FileText size={13} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
              </>
            )}
            <span className="truncate flex-1">{entry.name}</span>
          </button>
          {isDir && isOpen && <div>{renderTree(entry.path, depth + 1)}</div>}
        </div>
      )
    })
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      await onSavePlan(planDraft)
    } finally {
      setSaving(false)
    }
  }

  const handleSaveMemory = async () => {
    setMemorySaving(true)
    setMemoryError(null)
    try {
      const res = await api.saveRoomMemory(room.id, memoryDraft)
      setMemoryPath(res.path || memoryPath || '.council/memory.md')
      setMemoryExists(Boolean(res.exists ?? true))
      setMemoryLoadedKey(roomKey)
      setMemorySavedAt(Date.now())
    } catch (err) {
      setMemoryError(err instanceof Error ? err.message : '保存项目记忆失败')
    } finally {
      setMemorySaving(false)
    }
  }

  return (
    <div className="h-full flex flex-col min-h-0">
      {/* Sub-mode switch */}
      <div
        className="px-3 py-2 border-b flex items-center gap-2 shrink-0"
        style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
      >
        <div
          className="inline-flex rounded-lg border p-0.5 text-[12px] flex-1"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
        >
          <button
            type="button"
            onClick={() => setMode('plan')}
            className={`flex-1 py-1 rounded-md cursor-pointer font-medium transition-colors ${
              mode === 'plan'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            计划
          </button>
          <button
            type="button"
            onClick={() => setMode('memory')}
            className={`flex-1 py-1 rounded-md cursor-pointer font-medium transition-colors ${
              mode === 'memory'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            记忆
          </button>
          <button
            type="button"
            onClick={() => setMode('files')}
            className={`flex-1 py-1 rounded-md cursor-pointer font-medium transition-colors ${
              mode === 'files'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] shadow-[var(--shadow-xs)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            文件
          </button>
        </div>
      </div>

      {mode === 'plan' ? (
        <div className="flex-1 flex flex-col min-h-0 p-3 gap-2.5">
          <div className="text-[11px] font-mono px-0.5" style={{ color: 'var(--text-muted)' }}>
            COUNCIL_PLAN.md
          </div>
          <textarea
            value={planDraft}
            onChange={(e) => setPlanDraft(e.target.value)}
            placeholder="在此编写或修订 COUNCIL_PLAN.md ..."
            className="flex-1 w-full rounded-xl border p-3 text-[12.5px] font-mono leading-relaxed resize-none scroller"
            style={{
              background: 'var(--bg-input)',
              borderColor: 'var(--border-subtle)',
              color: 'var(--text-primary)',
            }}
          />
          <div className="flex items-center justify-end gap-2 shrink-0">
            <button
              type="button"
              disabled={saving}
              onClick={handleSave}
              className="council-btn-primary inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-semibold cursor-pointer"
            >
              <Save size={13} />
              {saving ? '保存中...' : '保存计划'}
            </button>
          </div>
        </div>
      ) : mode === 'memory' ? (
        <div className="flex-1 flex flex-col min-h-0 p-3 gap-2.5">
          <div className="flex items-start justify-between gap-2 shrink-0">
            <div className="min-w-0">
              <div className="text-[11.5px] font-mono truncate" style={{ color: 'var(--text-primary)' }}>
                {memoryPath || '.council/memory.md'}
              </div>
              <p className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--text-muted)' }}>
                每次新开本仓库房间或无人值守巡检都会自动读取此处内容
              </p>
            </div>
            <button
              type="button"
              disabled={memoryLoading}
              onClick={() => void loadMemory()}
              aria-label="刷新项目记忆"
              title="重新读取 .council/memory.md"
              className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer shrink-0 disabled:opacity-50"
              style={{ color: 'var(--text-secondary)' }}
            >
              <RefreshCw size={13} className={memoryLoading ? 'animate-spin' : ''} />
            </button>
          </div>

          {memoryError && (
            <div
              className="px-2.5 py-1.5 rounded-lg text-[11.5px] shrink-0"
              style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
            >
              {memoryError}
            </div>
          )}

          <textarea
            value={memoryDraft}
            onChange={(e) => {
              setMemoryDraft(e.target.value)
              if (memorySavedAt) setMemorySavedAt(null)
            }}
            disabled={memoryLoading}
            placeholder="在此记录项目长期记忆（如：目录约定、必跑测试命令、架构约束、已知坑点）..."
            className="flex-1 w-full rounded-xl border p-3 text-[12.5px] font-mono leading-relaxed resize-none scroller disabled:opacity-60"
            style={{
              background: 'var(--bg-input)',
              borderColor: 'var(--border-subtle)',
              color: 'var(--text-primary)',
            }}
          />

          <div className="flex items-center justify-between gap-2 shrink-0">
            <div className="text-[11.5px] flex items-center gap-1" style={{ color: 'var(--text-muted)' }}>
              {memorySavedAt ? (
                <span className="inline-flex items-center gap-1 font-medium" style={{ color: 'var(--accent)' }}>
                  <Check size={12.5} />
                  已保存
                </span>
              ) : !memoryLoading && !memoryExists ? (
                <span>尚未创建，保存后自动生成</span>
              ) : null}
            </div>
            <button
              type="button"
              disabled={memoryLoading || memorySaving}
              onClick={() => void handleSaveMemory()}
              className="council-btn-primary inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl text-[12.5px] font-semibold cursor-pointer"
            >
              <Save size={13} />
              {memorySaving ? '保存中...' : '保存记忆'}
            </button>
          </div>
        </div>
      ) : (
        <div className="flex-1 flex flex-col min-h-0">
          {error && (
            <div className="px-3 py-1.5 text-[12px]" style={{ background: 'var(--red-soft)', color: 'var(--red)' }}>
              {error}
            </div>
          )}
          <div className="flex-1 overflow-y-auto scroller p-2 border-b" style={{ borderColor: 'var(--border-subtle)' }}>
            {loadingPath === '' ? (
              <div className="p-4 text-center text-[12px]" style={{ color: 'var(--text-muted)' }}>
                加载目录中...
              </div>
            ) : (
              renderTree('', 0)
            )}
          </div>

          {previewPath && (() => {
            const fullRoot = workspaceRoot || room.workspace || ''
            const previewFullPath = fullRoot ? joinWorkspacePath(fullRoot, previewPath) : ''
            return (
              <div className="h-[46%] flex flex-col min-h-0">
                <div
                  className="px-3 py-1.5 border-b flex items-center justify-between gap-2 shrink-0"
                  style={{ background: 'var(--bg-code-header)', borderColor: 'var(--border-subtle)' }}
                >
                  <span className="font-mono text-[11.5px] truncate min-w-0 flex-1">{previewPath}</span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {previewFullPath && window.councilDesktop?.openPathInExplorer && (
                      <button
                        type="button"
                        onClick={() => void window.councilDesktop?.openPathInExplorer(previewFullPath)}
                        className="council-btn-surface inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] shrink-0 cursor-pointer"
                        title={`在文件管理器中打开：${previewFullPath}`}
                        aria-label="在文件管理器中打开"
                      >
                        <ExternalLink size={11} />
                        <span>打开</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() =>
                        onAddAttachment({
                          path: previewPath,
                          label: previewPath.split(/[\\/]/).pop() || previewPath,
                        })
                      }
                      className="council-btn-surface inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] shrink-0 cursor-pointer"
                    >
                      <Paperclip size={11} />
                      引用到对话
                    </button>
                  </div>
                </div>
                <pre
                  className="flex-1 m-0 p-3 overflow-auto scroller text-[11.5px] font-mono leading-relaxed"
                  style={{ background: 'var(--bg-code)' }}
                >
                  {previewContent}
                  {previewTruncated ? '\n\n...（文件较大，已截断显示）' : ''}
                </pre>
              </div>
            )
          })()}
        </div>
      )}
    </div>
  )
}
