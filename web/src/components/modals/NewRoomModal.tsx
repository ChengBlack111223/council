import { useEffect, useMemo, useState } from 'react'
import {
  Crown,
  FolderOpen,
  GitBranch,
  GitFork,
  Info,
  LayoutGrid,
  MessageSquareText,
  Shield,
  X,
} from 'lucide-react'
import {
  normalizeRoutingMode,
  type MemberCreateInput,
  type PresenceDispatch,
  type ProviderSpec,
  type RecentWorkspace,
  type RoutingMode,
  type TeamTemplate,
  type TeamTemplateMember,
} from '../../types'
import {
  formatModelDisplayName,
  formatModelWithEffort,
  isProviderUsable,
  makeSelectionKey,
} from '../../modelCatalog'
import { Modal } from '../ui/Modal'
import { AgentAvatar } from '../ui/Avatar'
import {
  ModelPickerCombobox,
  ModelPickerPopover,
  type ModelSelectedPayload,
  type ModelTogglePayload,
} from '../ui/ModelPicker'
import { TeamTemplatePicker } from './TeamTemplatePicker'
import { pathBasename, pickAvatarColor } from '../../utils'

interface NewRoomModalProps {
  open: boolean
  providers?: ProviderSpec[]
  templates?: TeamTemplate[]
  initialWorkspace?: string
  recentWorkspaces?: RecentWorkspace[]
  defaultProjectsRoot?: string
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onClose: () => void
  onCreate: (payload: {
    title?: string
    task?: string
    workspace?: string | null
    use_worktree?: boolean
    routing_mode: RoutingMode
    presence_dispatch?: PresenceDispatch
    members: MemberCreateInput[]
  }) => Promise<void>
}

function normalizePathKey(raw: string): string {
  return raw.trim().replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase()
}

function matchDriverKey(pref: string, candidate: string): boolean {
  const p = pref.toLowerCase().trim()
  const c = candidate.toLowerCase().trim()
  if (!p || !c) return false
  if (p === c) return true
  if (
    (p === 'gemini' || p === 'agy' || p === 'antigravity') &&
    (c === 'gemini' || c === 'antigravity')
  ) {
    return true
  }
  return c.includes(p)
}

type TemplateDraftMember = MemberCreateInput & { handle?: string }

function resolveTemplateMember(
  tm: TeamTemplateMember,
  providers: ProviderSpec[],
): TemplateDraftMember | null {
  const driverPref = (tm.driver_preference || '').trim()
  const modelPref = (tm.model_preference || '').trim().toLowerCase()

  const usableProviders = providers.filter(isProviderUsable)
  if (usableProviders.length === 0) return null

  let matchedProv: ProviderSpec | undefined
  let matchedModel = ''

  if (driverPref && modelPref) {
    const p = usableProviders.find(
      (cand) =>
        matchDriverKey(driverPref, cand.id) &&
        cand.models.some((m) => m.toLowerCase().includes(modelPref)),
    )
    if (p) {
      matchedProv = p
      matchedModel = p.models.find((m) => m.toLowerCase().includes(modelPref)) || ''
    }
  }

  if (!matchedProv && driverPref) {
    const p = usableProviders.find((cand) => matchDriverKey(driverPref, cand.id))
    if (p) {
      matchedProv = p
      matchedModel =
        (modelPref ? p.models.find((m) => m.toLowerCase().includes(modelPref)) : undefined) ||
        (p.default_model && p.models.includes(p.default_model) ? p.default_model : p.models[0]) ||
        ''
    }
  }

  if (!matchedProv && modelPref) {
    const p = usableProviders.find((cand) =>
      cand.models.some((m) => m.toLowerCase().includes(modelPref)),
    )
    if (p) {
      matchedProv = p
      matchedModel = p.models.find((m) => m.toLowerCase().includes(modelPref)) || ''
    }
  }

  if (!matchedProv) {
    matchedProv = usableProviders[0]
    matchedModel =
      (matchedProv.default_model && matchedProv.models.includes(matchedProv.default_model)
        ? matchedProv.default_model
        : matchedProv.models[0]) || ''
  }

  if (!matchedProv || !matchedModel) return null

  const displayName = tm.name || tm.handle || matchedModel || matchedProv.id || '成员'
  return {
    name: displayName,
    ...(tm.handle ? { handle: tm.handle } : {}),
    driver_id: matchedProv.id,
    model: matchedModel,
    role_prompt: tm.role_prompt,
    avatar_color: pickAvatarColor(displayName),
    read_only: Boolean(tm.read_only),
    is_lead: Boolean(tm.is_lead),
  }
}

export function NewRoomModal({
  open,
  providers,
  templates,
  initialWorkspace,
  recentWorkspaces,
  defaultProjectsRoot,
  onOpenSettings,
  onRefreshProviders,
  onClose,
  onCreate,
}: NewRoomModalProps) {
  const [title, setTitle] = useState('')
  const [task, setTask] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [useWorktree, setUseWorktree] = useState(true)
  const [routingMode, setRoutingMode] = useState<RoutingMode>('board')
  const [presenceDispatch, setPresenceDispatch] = useState<PresenceDispatch>('lead')
  const [selectedTemplateId, setSelectedTemplateId] = useState<string | null>(null)
  const [draftMembers, setDraftMembers] = useState<TemplateDraftMember[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const providerList = useMemo(() => providers || [], [providers])

  useEffect(() => {
    if (!open) return
    setError(null)
    setTitle('')
    setTask('')
    setWorkspace(initialWorkspace || '')
    setRoutingMode('board')
    setPresenceDispatch('lead')
    setSelectedTemplateId(null)
    setDraftMembers([])
    setUseWorktree(true)
  }, [open, initialWorkspace])

  const handleSelectTemplate = (tpl: TeamTemplate) => {
    if (selectedTemplateId === tpl.id) {
      setSelectedTemplateId(null)
      setError(null)
      setDraftMembers([])
      return
    }
    setError(null)
    setSelectedTemplateId(tpl.id)
    const nextMode = tpl.routing_mode ? normalizeRoutingMode(tpl.routing_mode) : 'board'
    setRoutingMode(nextMode)
    setPresenceDispatch(tpl.presence_dispatch === 'roundtable' ? 'roundtable' : 'lead')

    const usableProviders = providerList.filter(isProviderUsable)
    if (usableProviders.length === 0) {
      setError('未扫描到可用模型，请先前往「设置」登录并刷新智能体')
      setDraftMembers([])
      return
    }

    const resolved = (tpl.members || [])
      .map((tm) => resolveTemplateMember(tm, providerList))
      .filter((m): m is TemplateDraftMember => m !== null)

    if (resolved.length === 0) {
      setError('未扫描到可用模型，请先前往「设置」登录并刷新智能体')
      setDraftMembers([])
      return
    }

    if (!resolved.some((m) => m.is_lead)) {
      resolved[0] = { ...resolved[0], is_lead: true }
    }
    setDraftMembers(resolved)
  }

  const selectedModelKeys = useMemo(
    () => new Set(draftMembers.map((m) => makeSelectionKey(m.driver_id, m.model || '', m.effort))),
    [draftMembers],
  )

  const handleToggleCatalogModel = (item: ModelTogglePayload) => {
    setSelectedTemplateId(null)
    setError(null)
    const targetEffort = (item.effort || '').trim().toLowerCase()
    setDraftMembers((prev) => {
      const existingIdx = prev.findIndex(
        (m) =>
          m.driver_id === item.driverId &&
          (m.model || '') === item.model &&
          (m.effort || '').trim().toLowerCase() === targetEffort,
      )
      if (existingIdx >= 0) {
        const next = prev.filter((_, i) => i !== existingIdx)
        if (next.length > 0 && !next.some((m) => m.is_lead)) {
          next[0] = { ...next[0], is_lead: true }
        }
        return next
      }

      const displayName = item.displayName || item.model || item.driverId
      return [
        ...prev,
        {
          name: displayName,
          driver_id: item.driverId,
          model: item.model,
          effort: item.effort || undefined,
          avatar_color: pickAvatarColor(displayName),
          read_only: false,
          is_lead: prev.length === 0,
        },
      ]
    })
  }

  const handleChangeMemberModel = (
    idx: number,
    selected: ModelSelectedPayload,
  ) => {
    setDraftMembers((prev) =>
      prev.map((m, i) => {
        if (i !== idx) return m
        const oldProv = providerList.find((p) => p.id === m.driver_id)
        const oldAutoName = formatModelWithEffort(m.model || '', m.effort, oldProv?.model_labels)
        const oldBaseName = m.model
          ? formatModelDisplayName(m.model, oldProv?.model_labels)
          : oldProv?.name || m.driver_id
        const shouldRename =
          !selectedTemplateId &&
          (!m.name.trim() || m.name === oldAutoName || m.name === oldBaseName || m.name === m.model)
        return {
          ...m,
          driver_id: selected.driverId,
          model: selected.model,
          effort: selected.effort || undefined,
          ...(shouldRename ? { name: selected.displayName } : {}),
        }
      }),
    )
  }

  const handleRemoveMember = (idx: number) => {
    setDraftMembers((prev) => {
      const next = prev.filter((_, i) => i !== idx)
      if (next.length > 0 && !next.some((m) => m.is_lead)) {
        next[0] = { ...next[0], is_lead: true }
      }
      return next
    })
  }

  const pickDir = async () => {
    if (window.councilDesktop?.pickDirectory) {
      const dir = await window.councilDesktop.pickDirectory()
      if (dir) setWorkspace(dir)
    }
  }

  const trimmedWorkspace = workspace.trim()
  const activeWsKey = normalizePathKey(trimmedWorkspace)
  const fallbackProjectsRoot = (defaultProjectsRoot || '').trim() || '~/CouncilProjects'

  const effectiveMembers = draftMembers

  const summaryModeLabel =
    routingMode === 'compare'
      ? '平行对比'
      : presenceDispatch === 'roundtable'
        ? '协作留言板 · 全员圆桌'
        : '协作留言板 · 主管统筹'
  const summaryLeadName =
    effectiveMembers.find((m) => m.is_lead)?.name || effectiveMembers[0]?.name || '未指定'
  const summaryRepoLabel = trimmedWorkspace
    ? pathBasename(trimmedWorkspace) || trimmedWorkspace
    : `自动新建于 ${pathBasename(fallbackProjectsRoot) || fallbackProjectsRoot}`

  const handleSubmit = async () => {
    setError(null)
    setBusy(true)
    try {
      await onCreate({
        title: title.trim() || undefined,
        task: task.trim() || undefined,
        workspace: trimmedWorkspace || null,
        use_worktree: useWorktree,
        routing_mode: routingMode,
        presence_dispatch: routingMode === 'board' ? presenceDispatch : undefined,
        members: effectiveMembers,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : '创建群聊失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="新建群聊"
      subtitle="选择协作模式与目标项目文件夹（留空自动创建并初始化 Git），再勾选首批成员"
      maxWidth={680}
      footer={
        <>
          <button
            type="button"
            onClick={onClose}
            className="council-btn-surface px-4 py-2 rounded-xl text-[13px] font-medium cursor-pointer"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={handleSubmit}
            className="council-btn-primary px-5 py-2 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            {busy ? '创建中...' : '创建群聊'}
          </button>
        </>
      }
    >
      <div className="space-y-4 text-[13px]">
        {error && (
          <div className="px-3 py-2 rounded-xl text-[12.5px]" style={{ background: 'var(--red-soft)', color: 'var(--red)' }}>
            {error}
          </div>
        )}

        {templates && templates.length > 0 && (
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <span className="font-medium">快速套用团队模板（可选）</span>
              {selectedTemplateId && (
                <button
                  type="button"
                  onClick={() => {
                    setSelectedTemplateId(null)
                    setError(null)
                    setDraftMembers([])
                  }}
                  className="inline-flex items-center gap-1 text-[11.5px] cursor-pointer hover:underline"
                  style={{ color: 'var(--text-secondary)' }}
                >
                  <X size={11} />
                  <span>清除模板</span>
                </button>
              )}
            </div>
            <TeamTemplatePicker
              templates={templates}
              selectedId={selectedTemplateId}
              onSelect={handleSelectTemplate}
            />
          </div>
        )}

        <label className="block space-y-1.5">
          <span className="font-medium">群聊标题（可选）</span>
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            autoFocus
            placeholder="例如：架构评审小组 / 登录模块重构"
            className="w-full px-3 py-2 rounded-xl border text-[13px]"
            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-strong)' }}
          />
        </label>

        <label className="block space-y-1.5">
          <span className="font-medium">开场任务 / 议题（可选）</span>
          <textarea
            value={task}
            onChange={(e) => setTask(e.target.value)}
            rows={2}
            placeholder="留空则创建后直接自由聊天..."
            className="w-full px-3 py-2 rounded-xl border text-[13px] resize-y"
            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-strong)' }}
          />
        </label>

        {/* Dual Mode selector */}
        <div className="space-y-2">
          <span className="font-medium block">协作模式</span>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            {(
              [
                {
                  id: 'board' as const,
                  label: '协作留言板',
                  desc: '多智能体互相 @ 讨论与交接进度，支持一键开启无人值守',
                  icon: MessageSquareText,
                },
                {
                  id: 'compare' as const,
                  label: '平行对比',
                  desc: '全员同时独立回答同一问题，方便横向对比选优',
                  icon: LayoutGrid,
                },
              ]
            ).map((opt) => {
              const Icon = opt.icon
              const active = routingMode === opt.id
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => {
                    setRoutingMode(opt.id)
                  }}
                  className={`p-3 rounded-xl border text-left cursor-pointer transition-colors ${
                    active
                      ? 'border-[var(--ink)] bg-[var(--bg-elevated)] shadow-[var(--shadow-xs)]'
                      : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-hover)]'
                  }`}
                >
                  <div className="flex items-center gap-2 font-semibold text-[13px]">
                    <Icon
                      size={15}
                      style={{ color: active ? 'var(--text-primary)' : 'var(--text-muted)' }}
                    />
                    <span>{opt.label}</span>
                  </div>
                  <div className="text-[11.5px] mt-1 leading-snug" style={{ color: 'var(--text-secondary)' }}>
                    {opt.desc}
                  </div>
                </button>
              )
            })}
          </div>
        </div>

        {/* Repository / Folder section (always bound or auto-created) */}
        <div className="space-y-2">
          <span className="font-medium block">仓库 / 项目文件夹</span>
          <div
            className="rounded-xl border p-3 space-y-2.5"
            style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
          >
            <div className="flex items-center gap-2">
              <input
                value={workspace}
                onChange={(e) => setWorkspace(e.target.value)}
                placeholder="留空自动创建项目文件夹，或输入 C:\path\to\repo"
                className="flex-1 px-2.5 py-1.5 rounded-lg border text-[12.5px] font-mono"
                style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
              />
              {window.councilDesktop?.pickDirectory && (
                <button
                  type="button"
                  onClick={pickDir}
                  className="council-btn-surface inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12.5px] font-medium cursor-pointer shrink-0"
                >
                  <FolderOpen size={13} />
                  <span>选择文件夹</span>
                </button>
              )}
            </div>

            {recentWorkspaces && recentWorkspaces.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {recentWorkspaces.slice(0, 8).map((rw) => {
                  const selected = activeWsKey !== '' && normalizePathKey(rw.path) === activeWsKey
                  return (
                    <button
                      key={rw.path}
                      type="button"
                      onClick={() => setWorkspace(rw.path)}
                      title={rw.path}
                      className={`inline-flex items-center gap-1 px-2 py-1 rounded-lg border text-[11.5px] cursor-pointer max-w-[200px] transition-colors ${
                        selected
                          ? 'border-[var(--ink)] bg-[var(--bg-elevated)] text-[var(--text-primary)] font-medium shadow-[var(--shadow-xs)]'
                          : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
                      }`}
                    >
                      {rw.is_git ? (
                        <GitBranch
                          size={11}
                          className="shrink-0"
                          style={{ color: selected ? 'var(--text-primary)' : 'var(--text-muted)' }}
                        />
                      ) : (
                        <FolderOpen size={11} className="shrink-0" />
                      )}
                      <span className="truncate">{rw.name || pathBasename(rw.path) || rw.path}</span>
                    </button>
                  )
                })}
              </div>
            )}

            {!trimmedWorkspace && (
              <div
                className="flex items-start gap-2 px-2.5 py-2 rounded-lg border text-[11.5px] leading-relaxed"
                style={{
                  background: 'var(--bg-surface)',
                  borderColor: 'var(--border-subtle)',
                  color: 'var(--text-secondary)',
                }}
              >
                <Info size={13} className="shrink-0 mt-0.5" style={{ color: 'var(--text-muted)' }} />
                <span>
                  未选择文件夹时，将自动在 <code className="font-mono">{fallbackProjectsRoot}</code> 下创建专属项目文件夹并初始化 Git
                </span>
              </div>
            )}

            <label className="inline-flex items-center gap-2 text-[12px] cursor-pointer">
              <input
                type="checkbox"
                checked={useWorktree}
                onChange={(e) => setUseWorktree(e.target.checked)}
                className="accent-[var(--ink)]"
              />
              <GitFork size={13} className="shrink-0" style={{ color: 'var(--text-secondary)' }} />
              <span>
                {routingMode === 'compare'
                  ? '为每个模型在当前目录下创建独立副本（council-compare/，支持并行改文件）'
                  : '使用独立 Git Worktree 隔离并行修改（普通文件夹自动排队防冲突）'}
              </span>
            </label>
          </div>
        </div>

        {/* Flexible draft members list + direct searchable ModelPickerCombobox */}
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2 flex-wrap">
            <span className="font-medium">
              {selectedTemplateId
                ? `模板成员配置（${draftMembers.length} 位）`
                : `初始群成员（已选 ${draftMembers.length}）`}
            </span>
          </div>

          <ModelPickerCombobox
            mode="multi"
            className="w-full"
            providers={providerList}
            selectedKeys={selectedModelKeys}
            onToggle={handleToggleCatalogModel}
            onOpenSettings={onOpenSettings}
            onRefreshProviders={onRefreshProviders}
            placeholder="搜索或按公司下拉添加可用模型..."
            ariaLabel="搜索或按公司添加可用模型"
          />

          {draftMembers.length === 0 ? (
            <div
              className="rounded-xl border border-dashed px-4 py-5 text-center text-[12.5px]"
              style={{
                borderColor: 'var(--border-strong)',
                color: 'var(--text-muted)',
                background: 'var(--bg-elevated)',
              }}
            >
              搜索或下拉选择可用模型添加首批成员（留空也可以创建后随时邀请）
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-[240px] overflow-y-auto scroller pr-1">
              {draftMembers.map((m, idx) => (
                <div
                  key={`${m.driver_id}-${m.model || 'default'}-${idx}`}
                  className={`flex items-start gap-2 p-2.5 rounded-xl border min-w-0 transition-[background-color,border-color,box-shadow] duration-150 ${
                    m.is_lead
                      ? 'bg-[var(--bg-elevated)] border-[var(--ink)] shadow-[var(--shadow-xs)]'
                      : 'bg-[var(--bg-surface)] border-[var(--border-subtle)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <AgentAvatar
                    name={m.name}
                    color={m.avatar_color}
                    driverId={m.driver_id}
                    model={m.model}
                    size={30}
                    showBadge
                  />
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="text-[12.5px] font-medium truncate">{m.name}</span>
                      {m.handle && (
                        <span
                          className="text-[10px] font-mono px-1 rounded shrink-0"
                          style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                        >
                          @{m.handle}
                        </span>
                      )}
                      {m.read_only && (
                        <Shield size={10.5} className="shrink-0" style={{ color: 'var(--blue)' }} />
                      )}
                      <button
                        type="button"
                        onClick={() => handleRemoveMember(idx)}
                        aria-label={`移除 ${m.name}`}
                        title="移除此成员"
                        className="ml-auto p-0.5 rounded hover:bg-[var(--bg-hover)] cursor-pointer shrink-0"
                        style={{ color: 'var(--text-muted)' }}
                      >
                        <X size={12.5} />
                      </button>
                    </div>

                    <div className="flex items-center gap-1.5 min-w-0">
                      <ModelPickerPopover
                        mode="single"
                        compact
                        className="flex-1 min-w-0"
                        providers={providerList}
                        value={{ driverId: m.driver_id, model: m.model || '', effort: m.effort }}
                        onSelect={(selected) => handleChangeMemberModel(idx, selected)}
                        onOpenSettings={onOpenSettings}
                        onRefreshProviders={onRefreshProviders}
                        placeholder="选择模型..."
                        ariaLabel={`更换 ${m.name} 的模型`}
                      />
                      <button
                        type="button"
                        onClick={() =>
                          setDraftMembers((prev) =>
                            prev.map((item, i) => ({ ...item, is_lead: i === idx })),
                          )
                        }
                        title={m.is_lead ? '当前主管/群主' : '设为主管/群主'}
                        className={`inline-flex items-center gap-0.5 px-1.5 py-1 rounded-lg text-[10px] font-medium cursor-pointer shrink-0 whitespace-nowrap ${
                          m.is_lead ? 'council-btn-primary' : 'council-btn-surface text-[var(--text-secondary)]'
                        }`}
                      >
                        <Crown size={10} />
                        <span>{m.is_lead ? '主管' : '设为主管'}</span>
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Compact Launch Summary Bar */}
        <div
          className="rounded-xl border px-3 py-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px]"
          style={{
            background: 'var(--bg-elevated)',
            borderColor: 'var(--border-strong)',
            color: 'var(--text-secondary)',
          }}
        >
          <div>
            <span style={{ color: 'var(--text-muted)' }}>模式：</span>
            <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
              {summaryModeLabel}
            </span>
          </div>
          <div className="min-w-0 truncate max-w-[220px]" title={trimmedWorkspace || fallbackProjectsRoot}>
            <span style={{ color: 'var(--text-muted)' }}>仓库：</span>
            <span className="font-mono" style={{ color: 'var(--text-primary)' }}>
              {summaryRepoLabel}
            </span>
          </div>
          <div>
            <span style={{ color: 'var(--text-muted)' }}>主管：</span>
            <span className="font-medium" style={{ color: 'var(--text-primary)' }}>
              {summaryLeadName}
            </span>
          </div>
          <div className="ml-auto font-semibold tabular-nums" style={{ color: 'var(--text-primary)' }}>
            共 {effectiveMembers.length} 位成员
          </div>
        </div>
      </div>
    </Modal>
  )
}
