import { useState } from 'react'
import {
  AlertTriangle,
  ArrowLeftRight,
  Crown,
  FileText,
  FolderOpen,
  Minus,
  Plus,
  RotateCcw,
  Save,
  Shield,
  VolumeX,
  X,
} from 'lucide-react'
import type { HandoffStep, MemberHealthState, ProviderSpec, RoomDetail, RoomMember } from '../../types'
import { AgentAvatar } from '../ui/Avatar'
import { ModelPickerPopover } from '../ui/ModelPicker'
import { AVATAR_PALETTE, formatCost, formatTokens } from '../../utils'

interface MembersTabProps {
  detail: RoomDetail
  providers: ProviderSpec[]
  affectedHandoffs: Array<number | HandoffStep>
  onOpenInvite: () => void
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onUpdateMember: (memberId: string, patch: Record<string, unknown>) => Promise<void>
  onRequestKick: (member: RoomMember) => void
  onInspectLogs: (member: RoomMember) => void
  onSwitchMemberModel?: (
    memberId: string,
    payload: { driver_id?: string; model: string; effort?: string; interrupt?: boolean },
  ) => Promise<void>
}

function formatCooldownClock(ts?: number | null): string | null {
  if (typeof ts !== 'number' || !Number.isFinite(ts) || ts <= 0) return null
  const sec = ts > 1e12 ? ts / 1000 : ts
  return new Date(sec * 1000).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

function getHealthDetailText(m: RoomMember): string | null {
  if (m.health_state === 'cooldown') {
    const clock = formatCooldownClock(m.cooldown_until)
    if (clock) return `冷却至 ${clock}${m.last_error_kind ? ` · ${m.last_error_kind}` : ''}`
    return m.last_error_kind ? `冷却中 · ${m.last_error_kind}` : '冷却中'
  }
  if (m.health_state === 'failing') {
    const parts = ['异常']
    if (m.last_error_kind) parts.push(m.last_error_kind)
    else if (m.consecutive_failures) parts.push(`${m.consecutive_failures} 次失败`)
    return parts.join(' · ')
  }
  return null
}

function getHealthMeta(state?: MemberHealthState, failures?: number) {
  if (state === 'cooldown') {
    return { color: 'var(--amber)', label: '冷却中' }
  }
  if (state === 'failing') {
    return { color: 'var(--red)', label: failures ? `异常 (${failures} 次失败)` : '异常' }
  }
  return { color: 'var(--accent)', label: '状态正常' }
}

export function MembersTab({
  detail,
  providers,
  affectedHandoffs,
  onOpenInvite,
  onOpenSettings,
  onRefreshProviders,
  onUpdateMember,
  onRequestKick,
  onInspectLogs,
  onSwitchMemberModel,
}: MembersTabProps) {
  const { members, active_turns } = detail
  const activeMembers = members.filter((m) => !m.removed)
  const removedMembers = members.filter((m) => m.removed)
  const workingIds = new Set((active_turns || []).map((t) => t.member_id))

  const [kickMode, setKickMode] = useState(false)
  const [editingId, setEditingId] = useState<string | null>(null)
  const editingMember = activeMembers.find((m) => m.id === editingId) || null

  const [draftName, setDraftName] = useState('')
  const [draftModel, setDraftModel] = useState('')
  const [draftEffort, setDraftEffort] = useState('')
  const [draftRole, setDraftRole] = useState('')
  const [draftColor, setDraftColor] = useState('')
  const [draftMuted, setDraftMuted] = useState(false)
  const [draftReadOnly, setDraftReadOnly] = useState(false)
  const [draftLead, setDraftLead] = useState(false)
  const [saving, setSaving] = useState(false)

  const [switchingId, setSwitchingId] = useState<string | null>(null)
  const [switchDriverId, setSwitchDriverId] = useState('')
  const [switchModel, setSwitchModel] = useState('')
  const [switchEffort, setSwitchEffort] = useState('')
  const [switchInterrupt, setSwitchInterrupt] = useState(false)
  const [switchBusy, setSwitchBusy] = useState(false)
  const [recoveringId, setRecoveringId] = useState<string | null>(null)

  const handleResetHealth = async (m: RoomMember) => {
    if (recoveringId === m.id) return
    setRecoveringId(m.id)
    try {
      await onUpdateMember(m.id, { reset_health: true })
    } catch {
      // error toast handled by parent
    } finally {
      setRecoveringId((cur) => (cur === m.id ? null : cur))
    }
  }

  const openSwitcher = (m: RoomMember) => {
    if (switchingId === m.id) {
      setSwitchingId(null)
      return
    }
    const initialDriver = m.pending_model_switch?.driver_id || m.driver_id || providers[0]?.id || ''
    const matched = providers.find((p) => p.id === initialDriver)
    const initialModel =
      m.pending_model_switch?.model || m.model || matched?.default_model || matched?.models?.[0] || ''
    const initialEffort = m.pending_model_switch?.effort ?? m.effort ?? ''
    setSwitchingId(m.id)
    setSwitchDriverId(initialDriver)
    setSwitchModel(initialModel)
    setSwitchEffort(initialEffort)
    setSwitchInterrupt(false)
  }

  const handleConfirmSwitch = async (m: RoomMember, isWorking: boolean) => {
    if (!onSwitchMemberModel || !switchModel.trim() || switchBusy) return
    setSwitchBusy(true)
    try {
      await onSwitchMemberModel(m.id, {
        driver_id: switchDriverId || undefined,
        model: switchModel.trim(),
        effort: switchEffort || undefined,
        interrupt: isWorking ? switchInterrupt : false,
      })
      setSwitchingId(null)
    } catch {
      // keep inline switcher open; error toast handled by parent
    } finally {
      setSwitchBusy(false)
    }
  }

  const openEditor = (m: RoomMember) => {
    if (kickMode) return
    if (editingId === m.id) {
      setEditingId(null)
      return
    }
    setEditingId(m.id)
    setDraftName(m.name)
    setDraftModel(m.model || '')
    setDraftEffort(m.effort || '')
    setDraftRole(m.role_prompt || '')
    setDraftColor(m.avatar_color || AVATAR_PALETTE[0])
    setDraftMuted(Boolean(m.muted))
    setDraftReadOnly(Boolean(m.read_only))
    setDraftLead(Boolean(m.is_lead))
  }

  const saveEdit = async () => {
    if (!editingMember) return
    setSaving(true)
    try {
      await onUpdateMember(editingMember.id, {
        name: draftName.trim() || editingMember.name,
        model: draftModel.trim(),
        effort: draftEffort.trim(),
        role_prompt: draftRole,
        avatar_color: draftColor,
        muted: draftMuted,
        read_only: draftReadOnly,
        is_lead: draftLead,
      })
      setEditingId(null)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="space-y-4">
      {/* Reassignment warning when a kicked member was in a handoff */}
      {affectedHandoffs.length > 0 && (
        <div
          className="rounded-xl border p-3 text-[12px] space-y-1"
          style={{ background: 'var(--amber-soft)', borderColor: 'var(--amber)' }}
        >
          <div className="flex items-center gap-1.5 font-semibold" style={{ color: 'var(--amber)' }}>
            <AlertTriangle size={14} />
            <span>有 {affectedHandoffs.length} 个待执行交接步骤需重新指派</span>
          </div>
          <div style={{ color: 'var(--text-secondary)' }}>
            被移出成员原先关联了交接步骤，请在批准门卡片或成员列表重新分配执行者。
          </div>
        </div>
      )}

      {/* WeChat-style Avatar Grid (+ invite / - kick toggle) */}
      <div>
        <div className="flex items-center justify-between mb-2.5">
          <span className="text-[12px] font-semibold tabular-nums" style={{ color: 'var(--text-secondary)' }}>
            活跃成员 ({activeMembers.length})
          </span>
          {kickMode && (
            <button
              type="button"
              onClick={() => setKickMode(false)}
              className="text-[11.5px] font-medium cursor-pointer hover:underline"
              style={{ color: 'var(--text-primary)' }}
            >
              完成移除
            </button>
          )}
        </div>

        <div className="grid grid-cols-4 gap-y-4 gap-x-2.5 py-1">
          {activeMembers.map((m) => {
            const isWorking = workingIds.has(m.id) || m.status === 'working'
            return (
              <div key={m.id} className="flex flex-col items-center gap-1.5 relative min-w-0">
                <button
                  type="button"
                  onClick={() => (kickMode ? onRequestKick(m) : openEditor(m))}
                  title={kickMode ? `点击移出 ${m.name}` : `点击配置 ${m.name}`}
                  className="relative rounded-full cursor-pointer transition-transform duration-150 ease-out hover:scale-105 active:scale-95"
                >
                  <AgentAvatar
                    name={m.name}
                    color={m.avatar_color}
                    driverId={m.driver_id}
                    model={m.model}
                    size={42}
                    showBadge
                    working={isWorking}
                    muted={m.muted}
                  />
                  {kickMode && (
                    <span
                      className="absolute -top-1 -left-1 w-4.5 h-4.5 rounded-full flex items-center justify-center text-white border"
                      style={{
                        background: 'var(--red)',
                        borderColor: 'var(--bg-sidebar)',
                        boxShadow: 'none',
                      }}
                    >
                      <Minus size={11} strokeWidth={3} />
                    </span>
                  )}
                  {m.is_lead && !kickMode && (
                    <span
                      title="群主"
                      className="absolute -top-1 -left-1 w-4 h-4 rounded-full flex items-center justify-center border"
                      style={{
                        background: 'var(--bg-surface)',
                        color: 'var(--amber)',
                        borderColor: 'var(--border-strong)',
                        boxShadow: 'none',
                      }}
                    >
                      <Crown size={9} />
                    </span>
                  )}
                </button>
                <span
                  className="text-[11px] truncate max-w-full text-center"
                  style={{ color: 'var(--text-secondary)' }}
                >
                  {m.name}
                </span>
              </div>
            )
          })}

          {/* + Invite tile */}
          <div className="flex flex-col items-center gap-1.5">
            <button
              type="button"
              onClick={() => {
                setKickMode(false)
                onOpenInvite()
              }}
              aria-label="邀请新成员"
              title="邀请新成员进群"
              className="w-[42px] h-[42px] rounded-full border border-dashed flex items-center justify-center cursor-pointer transition-[background-color,border-color,transform] duration-150 ease-out hover:scale-105 active:scale-95 hover:bg-[var(--bg-hover)]"
              style={{ borderColor: 'var(--border-strong)', color: 'var(--text-secondary)' }}
            >
              <Plus size={18} />
            </button>
            <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
              邀请
            </span>
          </div>

          {/* - Kick toggle tile */}
          {activeMembers.length > 0 && (
            <div className="flex flex-col items-center gap-1.5">
              <button
                type="button"
                onClick={() => {
                  setEditingId(null)
                  setKickMode((v) => !v)
                }}
                aria-label={kickMode ? '退出移出模式' : '移出成员'}
                title="切换移出成员模式"
                className="w-[42px] h-[42px] rounded-full border border-dashed flex items-center justify-center cursor-pointer transition-[background-color,border-color,transform] duration-150 ease-out hover:scale-105 active:scale-95"
                style={{
                  borderColor: kickMode ? 'var(--red)' : 'var(--border-strong)',
                  background: kickMode ? 'var(--red-soft)' : 'transparent',
                  color: kickMode ? 'var(--red)' : 'var(--text-secondary)',
                }}
              >
                <Minus size={18} />
              </button>
              <span
                className="text-[11px]"
                style={{ color: kickMode ? 'var(--red)' : 'var(--text-muted)' }}
              >
                {kickMode ? '点击头像' : '移出'}
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Inline member editor */}
      {editingMember && (
        <div
          className="rounded-xl border p-3 space-y-2.5"
          style={{
            background: 'var(--bg-surface)',
            borderColor: 'var(--border-strong)',
            boxShadow: 'none',
          }}
        >
          <div className="flex items-center justify-between">
            <span className="text-[12.5px] font-semibold">编辑成员：{editingMember.name}</span>
            <button
              type="button"
              onClick={() => setEditingId(null)}
              aria-label="取消编辑"
              className="p-1 rounded hover:bg-[var(--bg-hover)] cursor-pointer"
            >
              <X size={13} />
            </button>
          </div>

          <div className="space-y-2 text-[12px]">
            <label className="block space-y-1">
              <span style={{ color: 'var(--text-secondary)' }}>群昵称</span>
              <input
                value={draftName}
                onChange={(e) => setDraftName(e.target.value)}
                className="w-full px-2.5 py-1.5 rounded-lg border text-[12.5px]"
                style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
              />
            </label>

            <div className="block space-y-1 min-w-0">
              <span style={{ color: 'var(--text-secondary)' }}>
                模型（悬停可在右侧选推理强度）
              </span>
              <ModelPickerPopover
                mode="single"
                compact
                className="w-full"
                providers={providers}
                restrictDriverId={editingMember.driver_id}
                value={{
                  driverId: editingMember.driver_id,
                  model: draftModel,
                  effort: draftEffort,
                }}
                onSelect={(item) => {
                  setDraftModel(item.model)
                  setDraftEffort(item.effort || '')
                }}
                onOpenSettings={onOpenSettings}
                onRefreshProviders={onRefreshProviders}
                placeholder="选择模型..."
                ariaLabel="选择成员模型"
              />
            </div>

            <label className="block space-y-1">
              <span style={{ color: 'var(--text-secondary)' }}>角色设定 / Prompt</span>
              <textarea
                value={draftRole}
                onChange={(e) => setDraftRole(e.target.value)}
                rows={3}
                placeholder="例如：负责安全审计与边界条件挑刺，回答简洁犀利"
                className="w-full px-2.5 py-1.5 rounded-lg border text-[12px] resize-y"
                style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
              />
            </label>

            <div className="flex items-center gap-1.5">
              {AVATAR_PALETTE.map((hex) => (
                <button
                  key={hex}
                  type="button"
                  onClick={() => setDraftColor(hex)}
                  aria-label={`选择颜色 ${hex}`}
                  className="w-5 h-5 rounded-full cursor-pointer border-2"
                  style={{
                    background: hex,
                    borderColor: draftColor === hex ? 'var(--text-primary)' : 'transparent',
                  }}
                />
              ))}
            </div>

            <div className="flex flex-wrap gap-3 pt-1">
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={draftLead}
                  onChange={(e) => setDraftLead(e.target.checked)}
                  className="accent-[var(--ink)]"
                />
                <span>设为群主</span>
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={draftReadOnly}
                  onChange={(e) => setDraftReadOnly(e.target.checked)}
                  className="accent-[var(--ink)]"
                />
                <span>只读模式</span>
              </label>
              <label className="inline-flex items-center gap-1.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={draftMuted}
                  onChange={(e) => setDraftMuted(e.target.checked)}
                  className="accent-[var(--ink)]"
                />
                <span>禁言</span>
              </label>
            </div>

            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setEditingId(null)}
                className="council-btn-surface px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                disabled={saving}
                onClick={saveEdit}
                className="council-btn-primary inline-flex items-center gap-1 px-3 py-1 rounded-lg text-[12px] font-medium cursor-pointer"
              >
                <Save size={12} />
                {saving ? '保存中...' : '保存'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Compact detailed list */}
      <div className="space-y-1.5">
        <div className="text-[12px] font-semibold" style={{ color: 'var(--text-secondary)' }}>
          成员状态与用量
        </div>
        {activeMembers.map((m) => {
          const isWorking = workingIds.has(m.id) || m.status === 'working'
          const totalTokens =
            m.usage?.total_tokens ||
            (m.usage?.input_tokens || 0) + (m.usage?.output_tokens || 0)
          const tokenText = formatTokens(totalTokens)
          const costText = formatCost(m.usage?.credits, m.usage?.cost_usd)
          const prov = providers.find((p) => p.id === m.driver_id)
          const caps = m.capabilities || prov?.capabilities
          const health = getHealthMeta(m.health_state, m.consecutive_failures)
          const healthDetail = getHealthDetailText(m)
          const hasIssue = m.health_state === 'cooldown' || m.health_state === 'failing'
          const memberDir = m.compare_dir || m.worktree_path || null
          const isSwitching = switchingId === m.id
          const permissionScopeLabel = m.read_only
            ? '只读'
            : m.worktree_branch || m.compare_dir
              ? '副本可写'
              : detail.room.has_workspace
                ? '主目录可写'
                : null
          const permissionScopeTitle = m.read_only
            ? '仅可读取与讨论，不能修改文件'
            : m.worktree_branch || m.compare_dir
              ? '仅在独立副本目录或分支内可写'
              : '可直接修改当前绑定的主目录'

          return (
            <div
              key={m.id}
              role="button"
              tabIndex={0}
              onClick={() => openEditor(m)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault()
                  openEditor(m)
                }
              }}
              className={`w-full text-left rounded-xl border p-2.5 cursor-pointer transition-[background-color,border-color] duration-150 space-y-1.5 ${
                editingId === m.id
                  ? 'bg-[var(--bg-surface)] border-[var(--border-strong)]'
                  : 'bg-[var(--bg-surface)] border-[var(--border-subtle)] hover:border-[var(--border-strong)]'
              }`}
              style={{
                boxShadow: 'none',
              }}
            >
              <div className="flex items-center gap-2.5">
                <AgentAvatar
                  name={m.name}
                  color={m.avatar_color}
                  driverId={m.driver_id}
                  model={m.model}
                  size={30}
                  working={isWorking}
                  muted={m.muted}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 flex-wrap">
                    <span className="text-[13px] font-medium truncate">{m.name}</span>
                    {m.handle && (
                      <span
                        className="px-1.5 py-[0.5px] rounded font-mono text-[10px]"
                        style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                      >
                        @{m.handle}
                      </span>
                    )}
                    <span
                      className="inline-block w-2 h-2 rounded-full shrink-0"
                      style={{ background: health.color }}
                      title={
                        m.health_state === 'cooldown' && m.cooldown_until
                          ? `${health.label} · 至 ${new Date(m.cooldown_until * 1000).toLocaleTimeString('zh-CN', { hour12: false })}`
                          : health.label
                      }
                      aria-label={health.label}
                    />
                    {m.is_lead && <Crown size={11} style={{ color: 'var(--amber)' }} />}
                    {m.muted && <VolumeX size={11} style={{ color: 'var(--text-muted)' }} />}
                    {m.read_only && <Shield size={11} style={{ color: 'var(--blue)' }} />}
                  </div>
                  <div className="text-[11px] font-mono truncate" style={{ color: 'var(--text-muted)' }}>
                    {m.driver_id} · {m.model || '默认'}
                  </div>
                </div>
                <span
                  className="px-1.5 py-0.5 rounded-md text-[10.5px] font-medium shrink-0"
                  style={{
                    background: isWorking
                      ? 'var(--accent-soft)'
                      : m.muted
                        ? 'var(--red-soft)'
                        : 'var(--bg-chip)',
                    color: isWorking
                      ? 'var(--accent)'
                      : m.muted
                        ? 'var(--red)'
                        : 'var(--text-secondary)',
                  }}
                >
                  {isWorking ? '工作中' : m.muted ? '已禁言' : '待命'}
                </span>
              </div>

              {hasIssue && (
                <div className="flex items-center flex-wrap gap-1.5">
                  {healthDetail && (
                    <div
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10.5px] font-medium"
                      style={{
                        background:
                          m.health_state === 'failing' ? 'var(--red-soft)' : 'var(--amber-soft)',
                        color: m.health_state === 'failing' ? 'var(--red)' : 'var(--amber)',
                      }}
                    >
                      <AlertTriangle size={10} />
                      <span>{healthDetail}</span>
                    </div>
                  )}
                  <button
                    type="button"
                    disabled={recoveringId === m.id}
                    onClick={(e) => {
                      e.stopPropagation()
                      void handleResetHealth(m)
                    }}
                    onKeyDown={(e) => e.stopPropagation()}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border text-[10.5px] font-medium cursor-pointer hover:brightness-95 transition-colors disabled:opacity-60"
                    style={{
                      background: 'var(--bg-surface)',
                      borderColor:
                        m.health_state === 'failing' ? 'var(--red)' : 'var(--amber)',
                      color: m.health_state === 'failing' ? 'var(--red)' : 'var(--amber)',
                    }}
                    title={`清除 ${m.name} 的冷却/失败计数并恢复调度`}
                  >
                    <RotateCcw size={10} className={recoveringId === m.id ? 'animate-spin' : ''} />
                    <span>{recoveringId === m.id ? '恢复中...' : '恢复调度'}</span>
                  </button>
                </div>
              )}

              {m.pending_model_switch && (
                <div
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[10.5px] font-mono break-all"
                  style={{
                    background: 'var(--amber-soft)',
                    color: 'var(--amber)',
                  }}
                >
                  待切模型 → {m.pending_model_switch.driver_id}/{m.pending_model_switch.model}
                </div>
              )}

              {m.status_line && (
                <div
                  className="text-[11px] italic leading-snug line-clamp-2 break-words px-0.5"
                  style={{ color: 'var(--text-muted)' }}
                  title={m.status_line}
                >
                  {m.status_line}
                </div>
              )}

              <div className="flex items-center flex-wrap gap-1 text-[10px]">
                {caps?.streaming && (
                  <span className="px-1.5 py-[1px] rounded" style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}>
                    流式
                  </span>
                )}
                {permissionScopeLabel ? (
                  <span
                    className="px-1.5 py-[1px] rounded border font-medium"
                    style={{
                      background: 'var(--bg-elevated)',
                      borderColor: 'var(--border-subtle)',
                      color: 'var(--text-secondary)',
                    }}
                    title={permissionScopeTitle}
                  >
                    {permissionScopeLabel}
                  </span>
                ) : !caps?.write_fs ? (
                  <span
                    className="px-1.5 py-[1px] rounded border font-medium"
                    style={{
                      background: 'var(--bg-elevated)',
                      borderColor: 'var(--border-subtle)',
                      color: 'var(--text-secondary)',
                    }}
                  >
                    只读
                  </span>
                ) : null}
                {!m.read_only && caps?.shell && (
                  <span className="px-1.5 py-[1px] rounded" style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}>
                    终端
                  </span>
                )}
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    onInspectLogs(m)
                  }}
                  className="inline-flex items-center gap-1 px-1.5 py-[1px] rounded border text-[10px] font-medium cursor-pointer hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
                  style={{
                    background: 'var(--bg-surface)',
                    borderColor: 'var(--border-subtle)',
                    color: 'var(--text-secondary)',
                  }}
                  title={`查看 ${m.name} 的私有工作日志`}
                >
                  <FileText size={10} />
                  <span>私有日志</span>
                </button>
                {memberDir && window.councilDesktop?.openPathInExplorer && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation()
                      void window.councilDesktop?.openPathInExplorer(memberDir)
                    }}
                    onKeyDown={(e) => e.stopPropagation()}
                    className="inline-flex items-center gap-1 px-1.5 py-[1px] rounded border text-[10px] font-medium cursor-pointer hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
                    style={{
                      background: 'var(--bg-surface)',
                      borderColor: 'var(--border-subtle)',
                      color: 'var(--text-secondary)',
                    }}
                    title={`在资源管理器打开：${memberDir}`}
                  >
                    <FolderOpen size={10} />
                    <span>副本目录</span>
                  </button>
                )}
                {onSwitchMemberModel && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation()
                      openSwitcher(m)
                    }}
                    className="inline-flex items-center gap-1 px-1.5 py-[1px] rounded border text-[10px] font-medium cursor-pointer hover:brightness-95 transition-colors"
                    style={{
                      background:
                        m.health_state === 'failing'
                          ? 'var(--red-soft)'
                          : m.health_state === 'cooldown'
                            ? 'var(--amber-soft)'
                            : 'var(--bg-surface)',
                      borderColor:
                        m.health_state === 'failing'
                          ? 'var(--red)'
                          : m.health_state === 'cooldown'
                            ? 'var(--amber)'
                            : 'var(--border-subtle)',
                      color: hasIssue
                        ? m.health_state === 'failing'
                          ? 'var(--red)'
                          : 'var(--amber)'
                        : 'var(--text-secondary)',
                    }}
                    title={`平滑切换 ${m.name} 的驱动与模型`}
                  >
                    <ArrowLeftRight size={10} />
                    <span>平滑换模型</span>
                  </button>
                )}
                {(tokenText || costText) && (
                  <span className="ml-auto font-mono tabular-nums" style={{ color: 'var(--text-muted)' }}>
                    {[tokenText && `${tokenText} tok`, costText].filter(Boolean).join(' · ')}
                  </span>
                )}
              </div>

              {isSwitching && (
                <div
                  onClick={(e) => e.stopPropagation()}
                  onKeyDown={(e) => e.stopPropagation()}
                  className="mt-1.5 pt-2 border-t space-y-2"
                  style={{ borderColor: 'var(--border-subtle)' }}
                >
                  <ModelPickerPopover
                    mode="single"
                    compact
                    className="w-full"
                    providers={providers}
                    value={
                      switchDriverId
                        ? { driverId: switchDriverId, model: switchModel, effort: switchEffort }
                        : undefined
                    }
                    onSelect={(item) => {
                      setSwitchDriverId(item.driverId)
                      setSwitchModel(item.model)
                      setSwitchEffort(item.effort || '')
                    }}
                    onOpenSettings={onOpenSettings}
                    onRefreshProviders={onRefreshProviders}
                    placeholder="选择目标模型..."
                    ariaLabel="选择切换目标模型"
                  />

                  {isWorking && (
                    <label
                      className="inline-flex items-center gap-1.5 text-[11.5px] cursor-pointer"
                      style={{ color: 'var(--text-secondary)' }}
                    >
                      <input
                        type="checkbox"
                        checked={switchInterrupt}
                        onChange={(e) => setSwitchInterrupt(e.target.checked)}
                        className="accent-[var(--ink)]"
                      />
                      <span>立即中断当前回合</span>
                    </label>
                  )}

                  <div className="flex justify-end gap-1.5">
                    <button
                      type="button"
                      disabled={switchBusy}
                      onClick={() => setSwitchingId(null)}
                      className="council-btn-surface px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer disabled:opacity-60"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={switchBusy || !switchModel.trim()}
                      onClick={() => void handleConfirmSwitch(m, isWorking)}
                      className="council-btn-primary px-2.5 py-1 rounded-lg text-[11.5px] font-medium cursor-pointer disabled:opacity-60"
                    >
                      {switchBusy ? '切换中...' : '确认切换'}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )
        })}
      </div>

      {/* Removed historical members */}
      {removedMembers.length > 0 && (
        <div className="space-y-1.5 pt-2 border-t" style={{ borderColor: 'var(--border-subtle)' }}>
          <div className="text-[11.5px] font-medium tabular-nums" style={{ color: 'var(--text-muted)' }}>
            已移出 ({removedMembers.length})
          </div>
          {removedMembers.map((m) => (
            <div
              key={m.id}
              className="flex items-center gap-2 px-2 py-1.5 rounded-lg text-[12px]"
              style={{ color: 'var(--text-muted)' }}
            >
              <AgentAvatar name={m.name} driverId={m.driver_id} model={m.model} size={22} removed />
              <span className="truncate">{m.name}</span>
              <span className="ml-auto text-[10.5px]">已移出</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
