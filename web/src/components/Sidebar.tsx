import { useMemo, useState } from 'react'
import {
  ChevronDown,
  ChevronRight,
  FolderGit2,
  MessageSquare,
  MessageSquarePlus,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  Pin,
  Plus,
  Search,
  Settings,
  Sun,
} from 'lucide-react'
import {
  normalizeRoutingMode,
  type ConnectionState,
  type RoomSummary,
  type ThemePreference,
} from '../types'
import { getResolvedTheme } from '../theme'
import { MosaicAvatar } from './ui/Avatar'
import { BrandMark } from './ui/BrandMark'
import { formatShortTime, pathBasename } from '../utils'

interface SidebarProps {
  rooms: RoomSummary[]
  activeRoomId: string | null
  connectionState: ConnectionState
  themePref: ThemePreference
  onSelectRoom: (id: string) => void
  onNewRoom: () => void
  onNewRoomInWorkspace: (workspace: string) => void
  onOpenRoomMenu: (
    room: RoomSummary,
    pos: { x: number; y: number } | { anchorEl: HTMLElement },
  ) => void
  onTogglePinRoom: (room: RoomSummary) => void
  onOpenSettings: () => void
  onToggleTheme: () => void
  onCollapse: () => void
}

interface RepoGroup {
  key: string
  repoPath: string | null
  label: string
  isLegacy: boolean
  latestTs: number
  rooms: RoomSummary[]
}

const LEGACY_GROUP_KEY = '__legacy_no_workspace__'

function normalizeRepoKey(workspace?: string | null): string {
  const raw = (workspace || '').trim()
  if (!raw) return ''
  return raw.replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase()
}

function toTimestampMs(ts?: string | number): number {
  if (ts === undefined || ts === null || ts === '') return 0
  if (typeof ts === 'number') return ts < 1e12 ? ts * 1000 : ts
  const num = Number(ts)
  if (!Number.isNaN(num) && /^\d+(\.\d+)?$/.test(ts.trim())) {
    return num < 1e12 ? num * 1000 : num
  }
  const parsed = Date.parse(ts)
  return Number.isNaN(parsed) ? 0 : parsed
}

export function Sidebar({
  rooms,
  activeRoomId,
  connectionState,
  themePref,
  onSelectRoom,
  onNewRoom,
  onNewRoomInWorkspace,
  onOpenRoomMenu,
  onTogglePinRoom,
  onOpenSettings,
  onToggleTheme,
  onCollapse,
}: SidebarProps) {
  const [query, setQuery] = useState('')
  const [collapsedRepos, setCollapsedRepos] = useState<Record<string, boolean>>({})
  const [pinnedCollapsed, setPinnedCollapsed] = useState(false)
  const resolvedTheme = getResolvedTheme(themePref)
  const trimmedQuery = query.trim()

  const { pinnedRooms, groups } = useMemo<{ pinnedRooms: RoomSummary[]; groups: RepoGroup[] }>(() => {
    const q = trimmedQuery.toLowerCase()
    const filtered = q
      ? rooms.filter((r) => {
          return (
            (r.title || '').toLowerCase().includes(q) ||
            (r.name || '').toLowerCase().includes(q) ||
            (r.workspace || '').toLowerCase().includes(q) ||
            (r.last_message_preview || '').toLowerCase().includes(q)
          )
        })
      : rooms

    const pinned: RoomSummary[] = []
    const map = new Map<string, RepoGroup>()
    for (const room of filtered) {
      if (room.pinned) {
        pinned.push(room)
        continue
      }
      const rawWs = (room.workspace || '').trim().replace(/[\\/]+$/, '')
      const repoKey = normalizeRepoKey(rawWs)
      const isLegacy = !repoKey
      const key = isLegacy ? LEGACY_GROUP_KEY : repoKey
      const ts = toTimestampMs(room.updated_at)

      let group = map.get(key)
      if (!group) {
        group = {
          key,
          repoPath: isLegacy ? null : rawWs,
          label: isLegacy ? '历史纯聊天房间' : pathBasename(rawWs) || rawWs,
          isLegacy,
          latestTs: ts,
          rooms: [],
        }
        map.set(key, group)
      } else if (ts > group.latestTs) {
        group.latestTs = ts
      }
      group.rooms.push(room)
    }

    pinned.sort((a, b) => {
      const aPin = toTimestampMs(a.pinned_at ?? undefined) || toTimestampMs(a.updated_at)
      const bPin = toTimestampMs(b.pinned_at ?? undefined) || toTimestampMs(b.updated_at)
      if (bPin !== aPin) return bPin - aPin
      return toTimestampMs(b.updated_at) - toTimestampMs(a.updated_at)
    })

    const list = Array.from(map.values())
    for (const g of list) {
      g.rooms.sort((a, b) => toTimestampMs(b.updated_at) - toTimestampMs(a.updated_at))
    }
    list.sort((a, b) => {
      if (a.isLegacy !== b.isLegacy) return a.isLegacy ? 1 : -1
      return b.latestTs - a.latestTs
    })
    return { pinnedRooms: pinned, groups: list }
  }, [rooms, trimmedQuery])

  const toggleRepo = (key: string) => {
    setCollapsedRepos((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  const statusMeta =
    connectionState === 'connected'
      ? { color: 'var(--accent)', label: '已连接' }
      : connectionState === 'reconnecting'
        ? { color: 'var(--amber)', label: '重连中' }
        : { color: 'var(--red)', label: '离线' }

  const renderRoomCard = (room: RoomSummary, options?: { showWorkspace?: boolean }) => {
    const active = room.id === activeRoomId
    const working = (room.working_members || []).length > 0
    const awaiting = Boolean(room.awaiting_approval)
    const mode = normalizeRoutingMode(room.routing_mode)
    const isCompare = mode === 'compare'
    const isPinned = Boolean(room.pinned)
    const workspaceLabel = options?.showWorkspace && room.workspace
      ? pathBasename(room.workspace.replace(/[\\/]+$/, '')) || room.workspace
      : ''

    return (
      <div
        key={room.id}
        className={`group relative rounded-lg transition-colors duration-150 ${active ? '' : 'hover:bg-[var(--bg-hover)]'}`}
        style={{
          background: active ? 'var(--bg-surface)' : undefined,
          border: active ? '1px solid var(--border-subtle)' : '1px solid transparent',
          boxShadow: active ? 'var(--shadow-xs)' : 'none',
        }}
        onContextMenu={(e) => {
          e.preventDefault()
          e.stopPropagation()
          onOpenRoomMenu(room, { x: e.clientX, y: e.clientY })
        }}
      >
        <button
          type="button"
          onClick={() => onSelectRoom(room.id)}
          aria-current={active ? 'page' : undefined}
          aria-label={room.title || room.name}
          className="absolute inset-0 rounded-lg cursor-pointer"
        />

        <div className="px-2 py-1.5 flex items-center gap-2.5">
          <div className="relative shrink-0 pointer-events-none">
            <MosaicAvatar
              members={room.members_preview || []}
              title={room.title || room.name}
              size={32}
            />
            {working ? (
              <span
                title="成员正在工作"
                className="absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full dot-live border"
                style={{ background: 'var(--accent)', borderColor: 'var(--bg-sidebar)' }}
              />
            ) : awaiting ? (
              <span
                title="等待人工批准"
                className="absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full border"
                style={{ background: 'var(--amber)', borderColor: 'var(--bg-sidebar)' }}
              />
            ) : null}
          </div>

          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-1 min-w-0">
              <span
                className={`flex-1 min-w-0 text-[13px] truncate pointer-events-none ${active ? 'font-medium' : 'font-normal'}`}
                style={{ color: 'var(--text-primary)' }}
              >
                {room.title || room.name}
              </span>
              {isPinned && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onTogglePinRoom(room)
                  }}
                  aria-label={`取消置顶：${room.title || room.name}`}
                  title="已置顶（点击取消置顶）"
                  className="relative z-10 p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer transition-opacity shrink-0 opacity-70 hover:opacity-100"
                  style={{ color: 'var(--amber)' }}
                >
                  <Pin size={10.5} />
                </button>
              )}
              <span
                className="text-[10.5px] shrink-0 tabular-nums pointer-events-none"
                style={{ color: 'var(--text-muted)' }}
              >
                {formatShortTime(room.updated_at)}
              </span>
            </div>

            <div
              className="text-[11.5px] truncate mt-0.5 pointer-events-none group-hover:pr-5 group-focus-within:pr-5 transition-[padding]"
              style={{ color: 'var(--text-muted)' }}
            >
              {awaiting && !working && (
                <span style={{ color: 'var(--amber)' }}>待批准 · </span>
              )}
              {isCompare && <span>对比 · </span>}
              {workspaceLabel && <span>{workspaceLabel} · </span>}
              {working
                ? `${room.working_members.length} 位成员正在回复...`
                : room.last_message_preview || `${room.member_count || 0} 位成员`}
            </div>
          </div>
        </div>

        <button
          type="button"
          aria-haspopup="menu"
          aria-label={`更多操作：${room.title || room.name}`}
          title="更多操作"
          onClick={(e) => {
            e.stopPropagation()
            onOpenRoomMenu(room, { anchorEl: e.currentTarget })
          }}
          className="council-hover-actions absolute right-1.5 bottom-1 z-10 p-0.5 rounded cursor-pointer hover:bg-[var(--bg-hover)] transition-colors"
          style={{ color: 'var(--text-muted)' }}
        >
          <MoreHorizontal size={13} />
        </button>
      </div>
    )
  }

  return (
    <aside
      className="w-[252px] shrink-0 h-full flex flex-col border-r select-none"
      style={{ background: 'var(--bg-sidebar)', borderColor: 'var(--border-subtle)' }}
      aria-label="群聊列表"
    >
      {/* Brand Header */}
      <div className="h-[50px] px-3 flex items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <BrandMark size={26} className="shrink-0" />
          <span
            className="text-[14px] font-semibold tracking-tight leading-none truncate"
            style={{ color: 'var(--text-primary)' }}
          >
            Council
          </span>
          <span
            title={statusMeta.label}
            aria-label={statusMeta.label}
            className={`w-1.5 h-1.5 rounded-full shrink-0 ${connectionState === 'connected' ? '' : 'dot-live'}`}
            style={{ background: statusMeta.color }}
          />
        </div>
        <button
          type="button"
          onClick={onCollapse}
          aria-label="收起侧栏"
          title="收起侧栏 (Ctrl+B)"
          className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] cursor-pointer transition-colors"
          style={{ color: 'var(--text-muted)' }}
        >
          <PanelLeftClose size={15} />
        </button>
      </div>

      {/* New Room CTA */}
      <div className="px-3 pb-2 shrink-0">
        <button
          type="button"
          onClick={onNewRoom}
          className="council-btn-surface w-full h-8.5 px-2.5 rounded-lg flex items-center justify-between text-[12.5px] font-medium cursor-pointer"
        >
          <span className="inline-flex items-center gap-2">
            <MessageSquarePlus size={14} />
            <span>新建群聊</span>
          </span>
          <span className="text-[10.5px] font-mono text-[var(--text-muted)]">
            Ctrl K
          </span>
        </button>
      </div>

      {/* Search */}
      <div className="px-3 pb-2 shrink-0">
        <div
          className="flex items-center gap-2 h-8 px-2.5 rounded-lg border border-[var(--border-subtle)] transition-colors duration-150 focus-within:border-[var(--border-focus)]"
          style={{
            background: 'var(--bg-surface)',
          }}
        >
          <Search size={13.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索仓库或群聊..."
            aria-label="搜索仓库或群聊"
            className="w-full bg-transparent border-0 outline-none text-[12.5px]"
          />
        </div>
      </div>

      {/* Pinned + Repository-Grouped 2-Level Room List */}
      <div className="flex-1 overflow-y-auto scroller px-2 pb-2 space-y-2">
        {pinnedRooms.length === 0 && groups.length === 0 ? (
          <div className="px-3 py-10 text-center text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
            {trimmedQuery ? '未找到匹配的群聊' : '暂无群聊，点击上方「新建群聊」开始'}
          </div>
        ) : (
          <>
            {pinnedRooms.length > 0 && (
              <section aria-label="置顶群聊" className="space-y-0.5">
                <div className="flex items-center gap-1 px-1.5 py-1 rounded-md hover:bg-[var(--bg-hover)] transition-colors">
                  <button
                    type="button"
                    onClick={() => setPinnedCollapsed((v) => !v)}
                    aria-expanded={trimmedQuery ? true : !pinnedCollapsed}
                    className="flex-1 min-w-0 flex items-center gap-1.5 text-left cursor-pointer py-0.5"
                  >
                    {!trimmedQuery && pinnedCollapsed ? (
                      <ChevronRight size={12.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                    ) : (
                      <ChevronDown size={12.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                    )}
                    <Pin size={11.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                    <span className="text-[11.5px] font-medium truncate text-[var(--text-muted)]">
                      置顶群聊
                    </span>
                    <span className="text-[11px] font-normal shrink-0 tabular-nums text-[var(--text-muted)]">
                      {pinnedRooms.length}
                    </span>
                  </button>
                </div>

                {(trimmedQuery || !pinnedCollapsed) && (
                  <div className="space-y-0.5 pl-0.5">
                    {pinnedRooms.map((room) => renderRoomCard(room, { showWorkspace: true }))}
                  </div>
                )}
              </section>
            )}

            {groups.map((group) => {
              const collapsed = trimmedQuery ? false : Boolean(collapsedRepos[group.key])
              return (
                <section key={group.key} aria-label={group.label} className="space-y-0.5">
                  {/* Group Header */}
                  <div
                    className="group/repo flex items-center gap-1 px-1.5 py-1 rounded-md hover:bg-[var(--bg-hover)] transition-colors"
                    title={group.repoPath || '历史纯聊天房间（未绑定文件夹）'}
                  >
                    <button
                      type="button"
                      onClick={() => toggleRepo(group.key)}
                      aria-expanded={!collapsed}
                      className="flex-1 min-w-0 flex items-center gap-1.5 text-left cursor-pointer py-0.5"
                    >
                      {collapsed ? (
                        <ChevronRight size={12.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                      ) : (
                        <ChevronDown size={12.5} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                      )}
                      {group.isLegacy ? (
                        <MessageSquare size={12} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                      ) : (
                        <FolderGit2 size={12} style={{ color: 'var(--text-muted)' }} className="shrink-0" />
                      )}
                      <span className="text-[11.5px] font-medium truncate text-[var(--text-muted)]">
                        {group.label}
                      </span>
                      <span className="text-[11px] font-normal shrink-0 tabular-nums text-[var(--text-muted)]">
                        {group.rooms.length}
                      </span>
                    </button>

                    {group.repoPath && (
                      <button
                        type="button"
                        aria-label={`在 ${group.label} 中新建群聊`}
                        title={`在 ${group.label} 中新建群聊`}
                        onClick={(e) => {
                          e.stopPropagation()
                          onNewRoomInWorkspace(group.repoPath!)
                        }}
                        className="p-0.5 rounded opacity-60 group-hover/repo:opacity-100 focus-visible:opacity-100 text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer transition-opacity shrink-0"
                      >
                        <Plus size={13} />
                      </button>
                    )}
                  </div>

                  {/* Group Rooms */}
                  {!collapsed && (
                    <div className="space-y-0.5 pl-0.5">
                      {group.rooms.map((room) => renderRoomCard(room))}
                    </div>
                  )}
                </section>
              )
            })}
          </>
        )}
      </div>

      {/* Footer Controls */}
      <div
        className="px-3 py-2 border-t shrink-0"
        style={{ borderColor: 'var(--border-subtle)', background: 'var(--bg-sidebar)' }}
      >
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={onOpenSettings}
            className="council-btn-surface flex-1 h-8 px-2.5 rounded-lg flex items-center justify-center gap-1.5 text-[12.5px] font-medium cursor-pointer"
          >
            <Settings size={14} style={{ color: 'var(--text-secondary)' }} />
            <span>设置</span>
          </button>

          <button
            type="button"
            onClick={onToggleTheme}
            aria-label={resolvedTheme === 'dark' ? '切换到浅色主题' : '切换到深色主题'}
            title={
              themePref === 'system'
                ? `跟随系统（当前${resolvedTheme === 'dark' ? '深色' : '浅色'}），点击切换`
                : `当前${themePref === 'dark' ? '深色' : '浅色'}，点击切换`
            }
            className="council-btn-surface h-8 w-8 rounded-lg flex items-center justify-center cursor-pointer shrink-0"
          >
            {resolvedTheme === 'dark' ? <Sun size={14.5} /> : <Moon size={14.5} />}
          </button>
        </div>
      </div>
    </aside>
  )
}
