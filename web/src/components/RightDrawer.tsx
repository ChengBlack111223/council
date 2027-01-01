import { useCallback, useRef, useState } from 'react'
import { FileCode2, FolderTree, GitCommitHorizontal, Users } from 'lucide-react'
import type {
  AttachmentChip,
  CheckpointItem,
  HandoffStep,
  LineComment,
  ProviderSpec,
  RoomDetail,
  RoomMember,
} from '../types'
import { MembersTab } from './drawer/MembersTab'
import { MemberLogsDrawer } from './drawer/MemberLogsDrawer'
import { DiffTab } from './drawer/DiffTab'
import { PlanFilesTab } from './drawer/PlanFilesTab'
import { CheckpointsTab } from './drawer/CheckpointsTab'

export type DrawerTabId = 'members' | 'diff' | 'files' | 'checkpoints'

interface RightDrawerProps {
  detail: RoomDetail
  providers: ProviderSpec[]
  activeTab: DrawerTabId
  onSelectTab: (tab: DrawerTabId) => void
  onOpenInvite: () => void
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onUpdateMember: (memberId: string, patch: Record<string, unknown>) => Promise<void>
  onRequestKick: (member: RoomMember) => void
  onAddLineComment: (lc: LineComment) => void
  onAddAttachment: (att: AttachmentChip) => void
  onBindWorkspace: () => Promise<void>
  onSavePlan: (content: string) => Promise<void>
  checkpoints: CheckpointItem[]
  onRefreshCheckpoints: () => Promise<void>
  onCreateCheckpoint: (message: string) => Promise<void>
  onRequestRestoreCheckpoint: (cp: CheckpointItem) => void
  affectedHandoffs: Array<number | HandoffStep>
  diffRefreshKey: number
  inspectingMemberId?: string | null
  onInspectMember: (memberId: string | null) => void
  onMergeMember?: (memberId: string) => Promise<void>
  onSwitchMemberModel?: (
    memberId: string,
    payload: { driver_id?: string; model: string; effort?: string; interrupt?: boolean },
  ) => Promise<void>
  diffScopeRequest?: { scope: string; nonce: number } | null
  onInitRoomGit?: () => Promise<void> | void
}

const TABS: Array<{ id: DrawerTabId; label: string; icon: typeof Users }> = [
  { id: 'members', label: '群成员', icon: Users },
  { id: 'diff', label: '改动 Diff', icon: FileCode2 },
  { id: 'files', label: '计划与文件', icon: FolderTree },
  { id: 'checkpoints', label: '快照', icon: GitCommitHorizontal },
]

export function RightDrawer(props: RightDrawerProps) {
  const { activeTab, onSelectTab, detail, inspectingMemberId, onInspectMember } = props
  const [width, setWidth] = useState(344)
  const [dragging, setDragging] = useState(false)
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])
  const inspectingMember = inspectingMemberId
    ? detail.members.find((m) => m.id === inspectingMemberId) || null
    : null

  const startResize = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault()
      setDragging(true)
      const startX = e.clientX
      const startW = width

      const onMove = (me: PointerEvent) => {
        const next = Math.min(680, Math.max(300, startW + (startX - me.clientX)))
        setWidth(next)
      }
      const onUp = () => {
        setDragging(false)
        window.removeEventListener('pointermove', onMove)
        window.removeEventListener('pointerup', onUp)
      }
      window.addEventListener('pointermove', onMove)
      window.addEventListener('pointerup', onUp)
    },
    [width],
  )

  const handleTabKeyDown = (e: React.KeyboardEvent, idx: number) => {
    let nextIdx = -1
    if (e.key === 'ArrowRight') nextIdx = (idx + 1) % TABS.length
    if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + TABS.length) % TABS.length
    if (e.key === 'Home') nextIdx = 0
    if (e.key === 'End') nextIdx = TABS.length - 1
    if (nextIdx >= 0) {
      e.preventDefault()
      onSelectTab(TABS[nextIdx].id)
      tabRefs.current[nextIdx]?.focus()
    }
  }

  return (
    <div className="h-full flex shrink-0">
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label="调整抽屉宽度"
        data-dragging={dragging}
        onPointerDown={startResize}
        className="resize-handle shrink-0"
      />
      <aside
        className="h-full flex flex-col border-l shrink-0 min-w-0"
        style={{
          width,
          background: 'var(--bg-sidebar)',
          borderColor: 'var(--border-subtle)',
        }}
        aria-label="群详情面板"
      >
        {/* Accessible Tablist (single row, border-block-end underline) */}
        <div
          role="tablist"
          aria-label="右侧详情视图"
          className="h-[50px] px-2.5 flex items-center gap-1 border-b overflow-x-auto scroller shrink-0"
          style={{
            background: 'var(--bg-sidebar)',
            borderColor: 'var(--border-subtle)',
          }}
        >
          {TABS.map((tab, idx) => {
            const Icon = tab.icon
            const selected = activeTab === tab.id
            return (
              <button
                key={tab.id}
                ref={(el) => {
                  tabRefs.current[idx] = el
                }}
                id={`drawer-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={selected}
                tabIndex={selected ? 0 : -1}
                onClick={() => onSelectTab(tab.id)}
                onKeyDown={(e) => handleTabKeyDown(e, idx)}
                className={`council-tab inline-flex items-center gap-1.5 px-2.5 h-full text-[12.5px] tracking-[-0.005em] cursor-pointer hover:bg-[var(--bg-hover)] rounded-t-md transition-colors duration-150 ${
                  selected
                    ? 'font-semibold text-[var(--text-primary)]'
                    : 'font-medium text-[var(--text-muted)] hover:text-[var(--text-primary)]'
                }`}
              >
                <Icon size={13.5} />
                <span>{tab.label}</span>
              </button>
            )
          })}
        </div>

        {/* Tab Panels (hidden attribute toggled, padding on inner wrapper per modern-web-guidance) */}
        <div className="flex-1 min-h-0 overflow-hidden">
          <div
            role="tabpanel"
            aria-labelledby="drawer-tab-members"
            hidden={activeTab !== 'members'}
            className="h-full"
          >
            {inspectingMember ? (
              <div className="h-full overflow-y-auto scroller p-3.5">
                <MemberLogsDrawer
                  roomId={detail.room.id}
                  member={inspectingMember}
                  onBack={() => onInspectMember(null)}
                />
              </div>
            ) : (
              <div className="h-full overflow-y-auto scroller p-3.5">
                <MembersTab
                  detail={detail}
                  providers={props.providers}
                  affectedHandoffs={props.affectedHandoffs}
                  onOpenInvite={props.onOpenInvite}
                  onOpenSettings={props.onOpenSettings}
                  onRefreshProviders={props.onRefreshProviders}
                  onUpdateMember={props.onUpdateMember}
                  onRequestKick={props.onRequestKick}
                  onInspectLogs={(m) => onInspectMember(m.id)}
                  onSwitchMemberModel={props.onSwitchMemberModel}
                />
              </div>
            )}
          </div>

          <div
            role="tabpanel"
            aria-labelledby="drawer-tab-diff"
            hidden={activeTab !== 'diff'}
            className="h-full"
          >
            <div className="h-full flex flex-col min-h-0">
              <DiffTab
                detail={detail}
                refreshKey={props.diffRefreshKey}
                onAddLineComment={props.onAddLineComment}
                onBindWorkspace={props.onBindWorkspace}
                onMergeMember={props.onMergeMember}
                diffScopeRequest={props.diffScopeRequest}
              />
            </div>
          </div>

          <div
            role="tabpanel"
            aria-labelledby="drawer-tab-files"
            hidden={activeTab !== 'files'}
            className="h-full"
          >
            <div className="h-full flex flex-col min-h-0">
              <PlanFilesTab
                detail={detail}
                onSavePlan={props.onSavePlan}
                onAddAttachment={props.onAddAttachment}
                onBindWorkspace={props.onBindWorkspace}
              />
            </div>
          </div>

          <div
            role="tabpanel"
            aria-labelledby="drawer-tab-checkpoints"
            hidden={activeTab !== 'checkpoints'}
            className="h-full"
          >
            <div className="h-full overflow-y-auto scroller p-3.5">
              <CheckpointsTab
                hasWorkspace={Boolean(detail.room.has_workspace)}
                workspaceIsGit={detail.room.workspace_is_git}
                checkpoints={props.checkpoints}
                onRefresh={props.onRefreshCheckpoints}
                onCreate={props.onCreateCheckpoint}
                onRequestRestore={props.onRequestRestoreCheckpoint}
                onBindWorkspace={props.onBindWorkspace}
                onInitRoomGit={props.onInitRoomGit}
              />
            </div>
          </div>
        </div>
      </aside>
    </div>
  )
}
