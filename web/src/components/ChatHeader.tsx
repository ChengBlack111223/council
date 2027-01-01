import { useEffect, useState } from 'react'
import {
  Check,
  Download,
  FolderOpen,
  FolderPlus,
  MoreHorizontal,
  PanelLeftOpen,
  PanelRight,
  Pin,
  Scale,
  Search,
  Settings,
  Square,
} from 'lucide-react'
import {
  normalizeRoutingMode,
  type ChannelInfo,
  type RoomDetail,
  type RoutingMode,
} from '../types'
import { pathBasename } from '../utils'

interface ChatHeaderProps {
  detail: RoomDetail
  sidebarOpen: boolean
  drawerOpen: boolean
  activeChannel: string
  activeTurnCount: number
  changedFilesCount: number
  onOpenSidebar: () => void
  onToggleDrawer: () => void
  onSelectChannel: (ch: string) => void
  onRenameRoom: (title: string) => Promise<void>
  onChangeRoutingMode: (mode: RoutingMode) => Promise<void>
  onBindWorkspace: () => Promise<void>
  onInitRoomGit: () => void | Promise<void>
  onTogglePinRoom: () => void | Promise<void>
  onOpenRoomMenu: (pos: { x: number; y: number } | { anchorEl: HTMLElement }) => void
  onOpenSettings: () => void
  onStopAll: () => Promise<void>
  searchOpen?: boolean
  onToggleSearch?: () => void
  onOpenJudge?: () => void
  onOpenExport?: () => void
}

const ROUTING_OPTIONS: Array<{
  id: RoutingMode
  label: string
  desc: string
}> = [
  {
    id: 'board',
    label: '协作留言板',
    desc: '多智能体互相 @ 讨论与交接进度，支持一键开启无人值守',
  },
  {
    id: 'compare',
    label: '平行对比',
    desc: '全员同时独立回答同一问题，方便横向对比选优',
  },
]

export function ChatHeader({
  detail,
  sidebarOpen,
  drawerOpen,
  activeChannel,
  activeTurnCount,
  changedFilesCount,
  onOpenSidebar,
  onToggleDrawer,
  onSelectChannel,
  onRenameRoom,
  onChangeRoutingMode,
  onBindWorkspace,
  onInitRoomGit,
  onTogglePinRoom,
  onOpenRoomMenu,
  onOpenSettings,
  onStopAll,
  searchOpen,
  onToggleSearch,
  onOpenJudge,
  onOpenExport,
}: ChatHeaderProps) {
  const { room, members, channels, workflow_state } = detail
  const activeMembers = members.filter((m) => !m.removed)
  const [editingTitle, setEditingTitle] = useState(false)
  const [titleDraft, setTitleDraft] = useState(room.title || room.name)
  const [initializingGit, setInitializingGit] = useState(false)

  useEffect(() => {
    setTitleDraft(room.title || room.name)
    setEditingTitle(false)
  }, [room.id, room.title, room.name])

  const commitTitle = async () => {
    const trimmed = titleDraft.trim()
    setEditingTitle(false)
    if (!trimmed || trimmed === (room.title || room.name)) {
      setTitleDraft(room.title || room.name)
      return
    }
    await onRenameRoom(trimmed)
  }

  const handleInitGit = async () => {
    if (initializingGit) return
    setInitializingGit(true)
    try {
      await onInitRoomGit()
    } finally {
      setInitializingGit(false)
    }
  }

  const normalizedChannels: ChannelInfo[] =
    channels && channels.length > 0
      ? channels
      : [{ id: 'all', label: '全部消息', kind: 'all' }]

  const hasAll = normalizedChannels.some((c) => c.id === 'all')
  const tabChannels: ChannelInfo[] = hasAll
    ? normalizedChannels
    : [{ id: 'all', label: '全部消息', kind: 'all' }, ...normalizedChannels]

  const currentMode = normalizeRoutingMode(room.routing_mode)
  const hasLegacyMultiChannels = Boolean(detail.channels && detail.channels.length > 1)
  const isLegacyStaged = String(room.routing_mode) === 'staged'
  const currentPhase = (workflow_state?.phase || room.phase || '').toLowerCase()
  const stagedPhases = [
    { id: 'discuss', label: '1 · 群讨论与计划' },
    { id: 'awaiting_approval', label: '等待批准' },
    { id: 'execute', label: '2 · 执行交接' },
    { id: 'review', label: '3 · 全局审查' },
  ]

  const openInExplorer = () => {
    if (room.workspace && window.councilDesktop?.openPathInExplorer) {
      void window.councilDesktop.openPathInExplorer(room.workspace)
    }
  }

  const badgeCount = changedFilesCount > 0 ? `${activeMembers.length} · ${changedFilesCount}` : String(activeMembers.length)

  return (
    <header
      className="shrink-0 border-b"
      style={{
        background: 'var(--bg-app)',
        borderColor: 'var(--border-subtle)',
      }}
      onContextMenu={(e) => {
        const target = e.target as HTMLElement | null
        if (target?.closest('input, textarea, [contenteditable]')) return
        e.preventDefault()
        onOpenRoomMenu({ x: e.clientX, y: e.clientY })
      }}
    >
      {/* Top Row */}
      <div className="h-[56px] px-4 flex items-center gap-3">
        {!sidebarOpen && (
          <button
            type="button"
            onClick={onOpenSidebar}
            aria-label="展开侧栏"
            className="w-9 h-9 inline-flex items-center justify-center rounded-xl hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer shrink-0 transition-colors"
          >
            <PanelLeftOpen size={18} />
          </button>
        )}

        {/* Inline Editable Title + Pin + Workspace Trigger */}
        <div className="flex items-center gap-1.5 min-w-0 flex-1">
          {editingTitle ? (
            <div className="flex items-center gap-1.5 min-w-0">
              <input
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={commitTitle}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void commitTitle()
                  if (e.key === 'Escape') {
                    setTitleDraft(room.title || room.name)
                    setEditingTitle(false)
                  }
                }}
                autoFocus
                aria-label="编辑群聊标题"
                className="px-2 py-0.5 rounded-md border text-[15.5px] font-semibold max-w-[260px]"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-focus)' }}
              />
              <button
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault()
                  void commitTitle()
                }}
                aria-label="保存标题"
                className="p-1 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
                style={{ color: 'var(--text-primary)' }}
              >
                <Check size={14} />
              </button>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => setEditingTitle(true)}
              title="点击重命名群聊"
              className="text-[15.5px] font-semibold tracking-tight truncate px-1.5 py-0.5 -ml-1.5 rounded-md hover:bg-[var(--bg-hover)] cursor-text text-left"
              style={{ color: 'var(--text-primary)' }}
            >
              {room.title || room.name}
            </button>
          )}

          {room.pinned && (
            <button
              type="button"
              onClick={() => void onTogglePinRoom()}
              title="点击取消置顶"
              aria-label="取消置顶"
              className="p-1.5 rounded-lg shrink-0 cursor-pointer transition-opacity opacity-75 hover:opacity-100 hover:bg-[var(--bg-hover)]"
              style={{ color: 'var(--amber)' }}
            >
              <Pin size={14} />
            </button>
          )}

          {/* Minimal borderless workspace trigger */}
          {room.has_workspace && room.workspace ? (
            <div className="hidden sm:inline-flex items-center gap-1 shrink-0 min-w-0">
              {window.councilDesktop?.openPathInExplorer ? (
                <button
                  type="button"
                  onClick={openInExplorer}
                  title={`${room.workspace}（点击在文件资源管理器中打开）`}
                  aria-label="打开工作目录"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[13px] font-mono text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer transition-colors max-w-[200px] min-w-0"
                >
                  <FolderOpen size={14.5} className="shrink-0" />
                  <span className="truncate">{pathBasename(room.workspace)}</span>
                </button>
              ) : (
                <span
                  title={room.workspace}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[13px] font-mono text-[var(--text-muted)] max-w-[200px] min-w-0"
                >
                  <FolderOpen size={14.5} className="shrink-0" />
                  <span className="truncate">{pathBasename(room.workspace)}</span>
                </span>
              )}

              {room.workspace_is_git === false && (
                <button
                  type="button"
                  disabled={initializingGit}
                  onClick={() => void handleInitGit()}
                  title="当前目录尚未初始化 Git 仓库，点击一键初始化"
                  className="px-2.5 py-1 rounded-lg text-[12.5px] text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer disabled:opacity-60 shrink-0 whitespace-nowrap transition-colors"
                >
                  {initializingGit ? '初始化中...' : '初始化 Git'}
                </button>
              )}
            </div>
          ) : (
            <div className="hidden sm:inline-flex items-center gap-1 shrink-0">
              <span className="px-1.5 py-0.5 text-[12px] text-[var(--text-muted)]">
                历史纯聊天
              </span>
              <button
                type="button"
                onClick={onBindWorkspace}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12.5px] text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer transition-colors"
              >
                <FolderPlus size={14} />
                <span>绑定文件夹</span>
              </button>
            </div>
          )}
        </div>

        {/* Minimal monochrome 2-mode segmented switcher */}
        <div
          className="hidden md:inline-flex items-center bg-[var(--bg-elevated)] rounded-xl p-1 shrink-0 gap-1"
          role="group"
          aria-label="协作模式"
        >
          {ROUTING_OPTIONS.map((opt) => {
            const active = currentMode === opt.id
            return (
              <button
                key={opt.id}
                type="button"
                title={opt.desc}
                onClick={() => onChangeRoutingMode(opt.id)}
                className="px-3.5 py-1.5 rounded-lg text-[13px] font-medium transition-all cursor-pointer whitespace-nowrap"
                style={{
                  background: active ? 'var(--bg-surface)' : 'transparent',
                  color: active ? 'var(--text-primary)' : 'var(--text-muted)',
                  boxShadow: active ? 'var(--shadow-xs)' : 'none',
                }}
              >
                {opt.label}
              </button>
            )
          })}
        </div>

        {/* Stop active runs button */}
        {activeTurnCount > 0 && (
          <button
            type="button"
            onClick={onStopAll}
            className="inline-flex items-center gap-1.5 h-9 px-3.5 rounded-xl text-[13px] font-medium cursor-pointer shrink-0 transition-opacity hover:opacity-90 tabular-nums"
            style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
          >
            <Square size={12} fill="currentColor" />
            <span>停止 ({activeTurnCount})</span>
          </button>
        )}

        {/* Borderless ghost action buttons */}
        <div
          role="toolbar"
          aria-label="群聊工具栏"
          className="flex items-center gap-1 shrink-0"
        >
          {onToggleSearch && (
            <button
              type="button"
              onClick={onToggleSearch}
              aria-label="群内搜索"
              aria-pressed={Boolean(searchOpen)}
              title="群内搜索 (Ctrl+F)"
              className={`w-9 h-9 inline-flex items-center justify-center rounded-xl cursor-pointer shrink-0 transition-colors ${
                searchOpen
                  ? 'bg-[var(--bg-active)] text-[var(--text-primary)]'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
              }`}
            >
              <Search size={18} />
            </button>
          )}

          {onOpenJudge && (
            <button
              type="button"
              onClick={onOpenJudge}
              aria-label="AI 裁判与共识总结"
              title="AI 裁判与共识总结"
              className="w-9 h-9 inline-flex items-center justify-center rounded-xl cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] shrink-0 transition-colors"
            >
              <Scale size={18} />
            </button>
          )}

          {onOpenExport && (
            <button
              type="button"
              onClick={onOpenExport}
              aria-label="导出 Markdown 复盘"
              title="导出 Markdown 复盘"
              className="w-9 h-9 inline-flex items-center justify-center rounded-xl cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] shrink-0 transition-colors"
            >
              <Download size={18} />
            </button>
          )}

          <button
            type="button"
            aria-haspopup="menu"
            aria-label="群聊操作菜单"
            title="群聊操作（也可在聊天区域右键）"
            onClick={(e) => onOpenRoomMenu({ anchorEl: e.currentTarget })}
            className="w-9 h-9 inline-flex items-center justify-center rounded-xl cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] shrink-0 transition-colors"
          >
            <MoreHorizontal size={18} />
          </button>

          <button
            type="button"
            onClick={onOpenSettings}
            aria-label="设置"
            title="设置与智能体登录"
            className="w-9 h-9 inline-flex items-center justify-center rounded-xl cursor-pointer hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] shrink-0 transition-colors"
          >
            <Settings size={18} />
          </button>

          <button
            type="button"
            onClick={onToggleDrawer}
            aria-label={drawerOpen ? '收起右侧抽屉' : '打开右侧抽屉'}
            title="群成员 / Diff / 文件 / 快照"
            className={`inline-flex items-center gap-2 h-9 px-3 rounded-xl text-[13px] font-medium cursor-pointer shrink-0 transition-colors ${
              drawerOpen
                ? 'bg-[var(--bg-elevated)] text-[var(--text-primary)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]'
            }`}
          >
            <PanelRight size={18} />
            <span className="font-mono text-[12.5px] tabular-nums">{badgeCount}</span>
          </button>
        </div>
      </div>

      {/* Legacy staged channel tabs (ONLY shown when detail.channels.length > 1) */}
      {hasLegacyMultiChannels && (
        <div
          className="px-4 py-1.5 border-t flex flex-wrap items-center justify-between gap-2"
          style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
        >
          <div
            role="tablist"
            aria-label="消息频道"
            className="flex items-center gap-1 overflow-x-auto scroller"
          >
            {tabChannels.map((ch) => {
              const selected = activeChannel === ch.id
              return (
                <button
                  key={ch.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => onSelectChannel(ch.id)}
                  className="council-tab px-2.5 py-1 text-[12px] font-medium cursor-pointer rounded-md hover:bg-[var(--bg-hover)]"
                  style={{
                    color: selected ? 'var(--text-primary)' : 'var(--text-muted)',
                  }}
                >
                  {ch.label}
                </button>
              )
            })}
          </div>

          {isLegacyStaged && (
            <div className="flex items-center gap-1.5 text-[11px] overflow-x-auto">
              {stagedPhases.map((p, idx) => {
                const isActive =
                  currentPhase === p.id ||
                  (p.id === 'awaiting_approval' && room.awaiting_approval) ||
                  (p.id === 'execute' &&
                    (currentPhase === 'handoff' ||
                      currentPhase === 'execute' ||
                      currentPhase.startsWith('step')))
                return (
                  <span key={p.id} className="inline-flex items-center gap-1.5 shrink-0">
                    {idx > 0 && <span style={{ color: 'var(--text-muted)' }}>›</span>}
                    <span
                      className="px-2 py-0.5 rounded-full font-medium"
                      style={{
                        background: isActive
                          ? p.id === 'awaiting_approval'
                            ? 'var(--amber-soft)'
                            : 'var(--bg-surface)'
                          : 'transparent',
                        color: isActive
                          ? p.id === 'awaiting_approval'
                            ? 'var(--amber)'
                            : 'var(--text-primary)'
                          : 'var(--text-muted)',
                      }}
                    >
                      {p.label}
                    </span>
                  </span>
                )
              })}
            </div>
          )}
        </div>
      )}
    </header>
  )
}
