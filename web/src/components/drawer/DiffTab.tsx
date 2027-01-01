import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  FolderOpen,
  FolderPlus,
  GitBranch,
  GitMerge,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
} from 'lucide-react'
import { api } from '../../api'
import type { DiffFile, DiffResponse, LineComment, RoomDetail } from '../../types'
import { parseUnifiedPatch, type ParsedDiffLine } from '../../utils'

interface DiffTabProps {
  detail: RoomDetail
  refreshKey: number
  onAddLineComment: (lc: LineComment) => void
  onBindWorkspace: () => Promise<void>
  onMergeMember?: (memberId: string) => Promise<void>
  diffScopeRequest?: { scope: string; nonce: number } | null
}

interface SplitRow {
  left?: ParsedDiffLine
  right?: ParsedDiffLine
}

function toSplitRows(lines: ParsedDiffLine[]): SplitRow[] {
  const rows: SplitRow[] = []
  let i = 0
  while (i < lines.length) {
    const cur = lines[i]
    if (cur.type === 'hunk' || cur.type === 'meta') {
      rows.push({ left: cur, right: cur })
      i += 1
      continue
    }
    if (cur.type === 'context') {
      rows.push({ left: cur, right: cur })
      i += 1
      continue
    }
    const dels: ParsedDiffLine[] = []
    const adds: ParsedDiffLine[] = []
    while (i < lines.length && lines[i].type === 'del') {
      dels.push(lines[i])
      i += 1
    }
    while (i < lines.length && lines[i].type === 'add') {
      adds.push(lines[i])
      i += 1
    }
    const maxLen = Math.max(dels.length, adds.length)
    for (let j = 0; j < maxLen; j += 1) {
      rows.push({ left: dels[j], right: adds[j] })
    }
  }
  return rows
}

export function DiffTab({
  detail,
  refreshKey,
  onAddLineComment,
  onBindWorkspace,
  onMergeMember,
  diffScopeRequest,
}: DiffTabProps) {
  const { room, members, messages, handoffs, worktree_conflicts } = detail
  const [scope, setScope] = useState('cumulative')
  const [viewMode, setViewMode] = useState<'unified' | 'split'>('unified')
  const [data, setData] = useState<DiffResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [merging, setMerging] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedPath, setSelectedPath] = useState<string | null>(null)

  // Inline comment box state
  const [commentLine, setCommentLine] = useState<{ file: string; line: number } | null>(null)
  const [commentText, setCommentText] = useState('')

  const worktreeMembers = useMemo(
    () => (members || []).filter((m) => !m.removed && Boolean(m.worktree_branch || m.compare_dir)),
    [members],
  )
  const activeMemberId = scope.startsWith('member:') ? scope.slice('member:'.length) : null
  const activeMember = useMemo(
    () => (activeMemberId ? (members || []).find((m) => m.id === activeMemberId) : undefined),
    [activeMemberId, members],
  )
  const activeMemberLabel = activeMember ? `@${activeMember.handle || activeMember.name}` : null
  const isGitMemberBranch = Boolean(activeMember?.worktree_branch)
  const activeMemberDir = activeMember?.compare_dir || activeMember?.worktree_path || null
  const memberScopeNoun = isGitMemberBranch ? '分支' : '副本'

  useEffect(() => {
    setScope('cumulative')
    setSelectedPath(null)
    setCommentLine(null)
    setCommentText('')
  }, [room.id])

  useEffect(() => {
    if (!diffScopeRequest?.scope) return
    setScope(diffScopeRequest.scope)
    setCommentLine(null)
    setCommentText('')
  }, [diffScopeRequest?.nonce])

  const turnSeqs = useMemo(
    () => messages.filter((m) => m.role === 'assistant' && m.seq > 0).map((m) => m.seq).slice(-12),
    [messages],
  )
  const stepIndices = useMemo(
    () => handoffs.map((h, i) => h.index ?? i + 1),
    [handoffs],
  )

  const loadDiff = async (targetScope = scope) => {
    if (!room.has_workspace) return
    setLoading(true)
    setError(null)
    try {
      const res = await api.getDiff(room.id, targetScope)
      setData(res)
      if (res.files.length > 0 && !res.files.some((f) => f.path === selectedPath)) {
        setSelectedPath(res.files[0].path)
      } else if (res.files.length === 0) {
        setSelectedPath(null)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '读取 Diff 失败')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void loadDiff(scope)
  }, [room.id, room.has_workspace, scope, refreshKey])

  if (!room.has_workspace) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center p-6 text-center gap-3">
        <div className="text-[14px] font-semibold">当前为纯群聊模式</div>
        <p className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
          绑定本地代码仓库文件夹后，可在此查看累计改动、按轮次/步骤 Diff，并点击代码行发表评论。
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

  const activeFile: DiffFile | undefined = data?.files.find((f) => f.path === selectedPath) || data?.files[0]
  const parsedLines = activeFile ? parseUnifiedPatch(activeFile.patch) : []
  const splitRows = viewMode === 'split' ? toSplitRows(parsedLines) : []

  const submitComment = () => {
    if (!commentLine || !commentText.trim()) return
    const rawComment = commentText.trim()
    const prefix = activeMemberId
      ? `[成员 ${activeMemberLabel || activeMemberId} ${memberScopeNoun}] `
      : ''
    onAddLineComment({
      file: commentLine.file,
      start_line: commentLine.line,
      end_line: commentLine.line,
      comment: `${prefix}${rawComment}`,
    })
    setCommentLine(null)
    setCommentText('')
  }

  const handleMergeClick = async () => {
    if (!activeMemberId || !onMergeMember || merging) return
    setMerging(true)
    setError(null)
    try {
      await onMergeMember(activeMemberId)
    } catch (err) {
      setError(err instanceof Error ? err.message : '合入成员分支失败')
    } finally {
      setMerging(false)
    }
  }

  const conflictCount = worktree_conflicts?.length || 0
  const hasMemberChanges = Boolean(
    (data?.files && data.files.length > 0) || (data?.commits_ahead || 0) > 0,
  )

  return (
    <div className="h-full flex flex-col min-h-0">
      {/* Controls bar */}
      <div
        className="px-3 py-2 border-b flex items-center gap-2 shrink-0"
        style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
      >
        <select
          value={scope}
          onChange={(e) => setScope(e.target.value)}
          aria-label="Diff 范围"
          className="flex-1 min-w-0 px-2 py-1 rounded-lg border text-[12px]"
          style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
        >
          <option value="cumulative">累计改动</option>
          <option value="uncommitted">未提交改动</option>
          {worktreeMembers.map((m) => (
            <option key={`m-${m.id}`} value={`member:${m.id}`}>
              {m.worktree_branch
                ? `成员 @${m.handle || m.name} 的分支`
                : `成员 @${m.handle || m.name} 的副本`}
            </option>
          ))}
          {turnSeqs.map((s) => (
            <option key={`t-${s}`} value={`turn:${s}`}>
              按轮次 · #{s}
            </option>
          ))}
          {stepIndices.map((idx) => (
            <option key={`s-${idx}`} value={`step:${idx}`}>
              按步骤 · Step {idx}
            </option>
          ))}
        </select>

        <div
          className="inline-flex rounded-lg border p-0.5 text-[11px] shrink-0"
          style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-elevated)' }}
        >
          <button
            type="button"
            onClick={() => setViewMode('unified')}
            className={`px-2 py-0.5 rounded cursor-pointer transition-colors ${
              viewMode === 'unified'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-medium shadow-[var(--shadow-xs)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            统一
          </button>
          <button
            type="button"
            onClick={() => setViewMode('split')}
            className={`px-2 py-0.5 rounded cursor-pointer transition-colors ${
              viewMode === 'split'
                ? 'bg-[var(--bg-surface)] text-[var(--text-primary)] font-medium shadow-[var(--shadow-xs)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            分栏
          </button>
        </div>

        <button
          type="button"
          onClick={() => loadDiff(scope)}
          aria-label="刷新 Diff"
          className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer shrink-0"
          style={{ color: 'var(--text-secondary)' }}
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
        </button>
      </div>

      {conflictCount > 0 && (
        <div
          className="px-3 py-1.5 border-b flex items-center gap-2 text-[11.5px] font-medium shrink-0"
          style={{
            background: 'var(--red-soft)',
            borderColor: 'var(--red)',
            color: 'var(--red)',
          }}
        >
          <AlertTriangle size={13} className="shrink-0" />
          <span className="truncate">
            当前存在 {conflictCount} 个 Worktree 合并冲突，请在时间线卡片中处理
          </span>
        </div>
      )}

      {activeMemberId && (
        <div
          className="px-3 py-2 border-b flex items-center gap-2 flex-wrap shrink-0"
          style={{
            background: 'var(--bg-elevated)',
            borderColor: 'var(--border-subtle)',
          }}
        >
          <div className="min-w-0 flex-1 flex items-center gap-2 text-[11.5px]">
            {isGitMemberBranch ? (
              <>
                <GitBranch size={13} className="shrink-0" style={{ color: 'var(--text-secondary)' }} />
                <span
                  className="font-mono truncate font-medium"
                  style={{ color: 'var(--text-primary)' }}
                  title={data?.branch || activeMember?.worktree_branch || ''}
                >
                  {data?.branch || activeMember?.worktree_branch || '未绑定分支'}
                </span>
                <span
                  className="px-1.5 py-0.5 rounded-full text-[10.5px] font-medium shrink-0 whitespace-nowrap"
                  style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                >
                  {data?.commits_ahead || 0} 个领先提交
                </span>
              </>
            ) : (
              <>
                <FolderOpen size={13} className="shrink-0" style={{ color: 'var(--text-secondary)' }} />
                <span
                  className="font-mono truncate font-medium"
                  style={{ color: 'var(--text-primary)' }}
                  title={activeMemberDir || data?.branch || ''}
                >
                  {activeMemberDir || '独立副本目录'}
                </span>
                <span
                  className="px-1.5 py-0.5 rounded-full text-[10.5px] font-medium shrink-0 whitespace-nowrap"
                  style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                >
                  独立副本
                </span>
              </>
            )}
          </div>
          {activeMemberDir && window.councilDesktop?.openPathInExplorer && (
            <button
              type="button"
              onClick={() => void window.councilDesktop?.openPathInExplorer(activeMemberDir)}
              className="council-btn-surface inline-flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] font-medium shrink-0 cursor-pointer"
              title={activeMemberDir}
            >
              <FolderOpen size={12} />
              <span>打开副本文件夹</span>
            </button>
          )}
          {onMergeMember && (isGitMemberBranch || Boolean(activeMember?.compare_dir)) && (
            <button
              type="button"
              disabled={loading || merging || !hasMemberChanges}
              onClick={() => void handleMergeClick()}
              title={
                isGitMemberBranch
                  ? '创建快照并将该成员分支合入主目录'
                  : '将独立副本中修改过的文件同步覆盖回主目录'
              }
              className="council-btn-primary inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11.5px] font-semibold shrink-0 cursor-pointer"
            >
              {merging ? (
                <Loader2 size={12.5} className="animate-spin" />
              ) : (
                <GitMerge size={12.5} />
              )}
              <span>
                {merging
                  ? '合入中...'
                  : isGitMemberBranch
                    ? '打快照并合入主目录'
                    : '覆盖合入主目录'}
              </span>
            </button>
          )}
        </div>
      )}

      {error && (
        <div className="px-3 py-2 text-[12px]" style={{ background: 'var(--red-soft)', color: 'var(--red)' }}>
          {error}
        </div>
      )}

      {/* Summary & file list */}
      {data && data.files.length > 0 && (
        <div
          className="border-b max-h-[145px] overflow-y-auto scroller px-2 py-1.5 shrink-0"
          style={{ borderColor: 'var(--border-subtle)' }}
        >
          <div className="px-1.5 pb-1 text-[11px] flex items-center gap-2" style={{ color: 'var(--text-muted)' }}>
            <span>{data.files.length} 个文件</span>
            <span className="font-mono" style={{ color: 'var(--diff-add-text)' }}>
              +{data.total_additions}
            </span>
            <span className="font-mono" style={{ color: 'var(--diff-del-text)' }}>
              -{data.total_deletions}
            </span>
          </div>
          {data.files.map((f) => {
            const selected = activeFile?.path === f.path
            return (
              <button
                key={f.path}
                type="button"
                onClick={() => setSelectedPath(f.path)}
                className="w-full flex items-center gap-2 px-2 py-1 rounded-md text-left text-[12px] cursor-pointer hover:bg-[var(--bg-hover)]"
                style={{
                  background: selected ? 'var(--bg-active)' : 'transparent',
                }}
              >
                <span className="font-mono truncate flex-1">{f.path}</span>
                <span className="font-mono text-[10.5px] shrink-0" style={{ color: 'var(--diff-add-text)' }}>
                  +{f.additions}
                </span>
                <span className="font-mono text-[10.5px] shrink-0" style={{ color: 'var(--diff-del-text)' }}>
                  -{f.deletions}
                </span>
              </button>
            )
          })}
        </div>
      )}

      {/* File header pinned above patch scroller (never clips horizontally) */}
      {activeFile && (
        <div
          className="px-3 py-1.5 border-b text-[11.5px] flex items-center justify-between gap-2 shrink-0"
          style={{
            background: 'var(--bg-code-header)',
            borderColor: 'var(--border-subtle)',
            color: 'var(--text-primary)',
          }}
        >
          <span className="font-mono truncate min-w-0">{activeFile.path}</span>
          <span
            className="font-sans text-[10.5px] shrink-0 whitespace-nowrap"
            style={{ color: 'var(--text-muted)' }}
          >
            点击代码行评论
          </span>
        </div>
      )}

      {/* Patch view */}
      <div className="flex-1 overflow-auto scroller text-[11.5px] font-mono">
        {loading && !data ? (
          <div className="p-6 text-center text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
            正在加载改动...
          </div>
        ) : !data || data.files.length === 0 ? (
          <div className="p-6 text-center text-[12.5px] font-sans" style={{ color: 'var(--text-muted)' }}>
            当前范围内暂无代码改动
          </div>
        ) : activeFile ? (
          <div className="min-w-max">

            {viewMode === 'unified' ? (
              <div>
                {parsedLines.map((line, i) => {
                  const targetLine = line.newLine ?? line.oldLine
                  const bg =
                    line.type === 'add'
                      ? 'var(--diff-add-bg)'
                      : line.type === 'del'
                        ? 'var(--diff-del-bg)'
                        : line.type === 'hunk'
                          ? 'var(--diff-hunk-bg)'
                          : 'transparent'
                  const color =
                    line.type === 'hunk'
                      ? 'var(--diff-hunk-text)'
                      : line.type === 'meta'
                        ? 'var(--text-muted)'
                        : 'var(--text-primary)'
                  const isCommenting =
                    commentLine &&
                    commentLine.file === activeFile.path &&
                    commentLine.line === targetLine &&
                    line.type !== 'hunk' &&
                    line.type !== 'meta'

                  return (
                    <div key={i}>
                      <div
                        className={`group flex items-stretch leading-[1.55] ${targetLine ? 'cursor-pointer hover:brightness-95' : ''}`}
                        style={{ background: bg, color }}
                        onClick={() => {
                          if (targetLine && line.type !== 'hunk' && line.type !== 'meta') {
                            setCommentLine({ file: activeFile.path, line: targetLine })
                            setCommentText('')
                          }
                        }}
                      >
                        <span
                          className="w-9 px-1.5 text-right select-none shrink-0 opacity-65"
                          style={{
                            background:
                              line.type === 'add'
                                ? 'var(--diff-add-gutter)'
                                : line.type === 'del'
                                  ? 'var(--diff-del-gutter)'
                                  : undefined,
                          }}
                        >
                          {line.oldLine ?? ''}
                        </span>
                        <span
                          className="w-9 px-1.5 text-right select-none shrink-0 opacity-65 border-r"
                          style={{
                            borderColor: 'var(--border-subtle)',
                            background:
                              line.type === 'add'
                                ? 'var(--diff-add-gutter)'
                                : line.type === 'del'
                                  ? 'var(--diff-del-gutter)'
                                  : undefined,
                          }}
                        >
                          {line.newLine ?? ''}
                        </span>
                        <span className="w-4 text-center select-none shrink-0">
                          {line.type === 'add' ? '+' : line.type === 'del' ? '-' : ''}
                        </span>
                        <span className="px-1.5 whitespace-pre flex-1">{line.content}</span>
                        {targetLine && (
                          <span className="opacity-0 group-hover:opacity-100 px-2 flex items-center text-[10px]" style={{ color: 'var(--text-secondary)' }}>
                            <MessageSquarePlus size={12} />
                          </span>
                        )}
                      </div>

                      {isCommenting && (
                        <div
                          className="p-2 border-y font-sans flex items-center gap-2"
                          style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-strong)' }}
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            value={commentText}
                            onChange={(e) => setCommentText(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') submitComment()
                              if (e.key === 'Escape') setCommentLine(null)
                            }}
                            autoFocus
                            placeholder={
                              activeMemberLabel
                                ? `针对 ${activeMemberLabel} ${memberScopeNoun}第 ${targetLine} 行添加评论...`
                                : `针对第 ${targetLine} 行添加评论...`
                            }
                            className="flex-1 px-2.5 py-1 rounded-lg border text-[12px]"
                            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                          />
                          <button
                            type="button"
                            onClick={submitComment}
                            className="council-btn-primary px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer"
                          >
                            加入输入框
                          </button>
                          <button
                            type="button"
                            onClick={() => setCommentLine(null)}
                            className="council-btn-surface px-2 py-1 rounded-lg text-[11.5px] cursor-pointer"
                          >
                            取消
                          </button>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            ) : (
              <div>
                {splitRows.map((row, i) => (
                  <div key={i} className="grid grid-cols-2 border-b" style={{ borderColor: 'transparent' }}>
                    {[row.left, row.right].map((side, si) => {
                      const targetLine = side?.newLine ?? side?.oldLine
                      const bg =
                        side?.type === 'add'
                          ? 'var(--diff-add-bg)'
                          : side?.type === 'del'
                            ? 'var(--diff-del-bg)'
                            : side?.type === 'hunk'
                              ? 'var(--diff-hunk-bg)'
                              : 'transparent'
                      return (
                        <div
                          key={si}
                          className={`flex items-stretch leading-[1.5] ${si === 0 ? 'border-r' : ''} ${targetLine ? 'cursor-pointer' : ''}`}
                          style={{ background: bg, borderColor: 'var(--border-subtle)' }}
                          onClick={() => {
                            if (targetLine && side && side.type !== 'hunk' && side.type !== 'meta') {
                              setCommentLine({ file: activeFile.path, line: targetLine })
                              setCommentText('')
                            }
                          }}
                        >
                          <span className="w-8 px-1 text-right select-none opacity-60 shrink-0">
                            {si === 0 ? (side?.oldLine ?? '') : (side?.newLine ?? '')}
                          </span>
                          <span className="px-1.5 whitespace-pre truncate">{side?.content ?? ''}</span>
                        </div>
                      )
                    })}
                  </div>
                ))}
                {commentLine && commentLine.file === activeFile.path && (
                  <div
                    className="sticky bottom-0 p-2 border-t font-sans flex items-center gap-2"
                    style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-strong)' }}
                  >
                    <input
                      value={commentText}
                      onChange={(e) => setCommentText(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') submitComment()
                        if (e.key === 'Escape') setCommentLine(null)
                      }}
                      autoFocus
                      placeholder={
                        activeMemberLabel
                          ? `针对 ${activeMemberLabel} ${memberScopeNoun} ${activeFile.path}:${commentLine.line} 添加评论...`
                          : `针对 ${activeFile.path}:${commentLine.line} 添加评论...`
                      }
                      className="flex-1 px-2.5 py-1 rounded-lg border text-[12px]"
                      style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                    />
                    <button
                      type="button"
                      onClick={submitComment}
                      className="council-btn-primary px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer"
                    >
                      加入输入框
                    </button>
                    <button
                      type="button"
                      onClick={() => setCommentLine(null)}
                      className="council-btn-surface px-2 py-1 rounded-lg text-[11.5px] cursor-pointer"
                    >
                      取消
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        ) : null}
      </div>
    </div>
  )
}
