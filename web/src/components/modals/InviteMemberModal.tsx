import { useEffect, useRef, useState } from 'react'
import type { MemberCreateInput, ProviderSpec } from '../../types'
import { Modal } from '../ui/Modal'
import { ModelPickerCombobox, type ModelSelectedPayload } from '../ui/ModelPicker'
import { AVATAR_PALETTE, pickAvatarColor } from '../../utils'

interface InviteMemberModalProps {
  open: boolean
  providers: ProviderSpec[]
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onClose: () => void
  onInvite: (payload: MemberCreateInput) => Promise<void>
}

export function InviteMemberModal({
  open,
  providers,
  onOpenSettings,
  onRefreshProviders,
  onClose,
  onInvite,
}: InviteMemberModalProps) {
  const [name, setName] = useState('')
  const [driverId, setDriverId] = useState('')
  const [model, setModel] = useState('')
  const [effort, setEffort] = useState('')
  const [rolePrompt, setRolePrompt] = useState('')
  const [color, setColor] = useState(AVATAR_PALETTE[0])
  const [readOnly, setReadOnly] = useState(false)
  const [isLead, setIsLead] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const autoNameRef = useRef('')

  useEffect(() => {
    if (!open) return
    setDriverId('')
    setModel('')
    setEffort('')
    setName('')
    setRolePrompt('')
    setColor(AVATAR_PALETTE[0])
    setReadOnly(false)
    setIsLead(false)
    setError(null)
    autoNameRef.current = ''
  }, [open])

  const handleSelectModel = (item: ModelSelectedPayload) => {
    setDriverId(item.driverId)
    setModel(item.model)
    setEffort(item.effort || '')
    setError(null)
    const trimmed = name.trim()
    if (!trimmed || trimmed === autoNameRef.current) {
      setName(item.displayName)
      setColor(pickAvatarColor(item.displayName))
      autoNameRef.current = item.displayName
    }
  }

  const submit = async () => {
    if (!driverId || !model.trim()) {
      setError('请先选择可用模型与供应商')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await onInvite({
        name: name.trim() || model || driverId,
        driver_id: driverId,
        model: model.trim() || undefined,
        effort: effort || undefined,
        role_prompt: rolePrompt.trim() || undefined,
        avatar_color: color,
        read_only: readOnly,
        is_lead: isLead,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : '邀请成员失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="邀请新成员进群"
      subtitle="新成员将自动收到上下文摘要，立即参与当前群聊讨论"
      maxWidth={580}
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
            disabled={busy || !driverId || !model.trim()}
            onClick={submit}
            className="council-btn-primary px-5 py-2 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            {busy ? '邀请中...' : '拉入群聊'}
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

        <div className="space-y-1">
          <span className="text-[12px] font-medium" style={{ color: 'var(--text-secondary)' }}>
            选择模型（仅显示已扫描可用模型，悬停选推理强度）
          </span>
          <ModelPickerCombobox
            mode="single"
            className="w-full"
            providers={providers}
            value={driverId && model ? { driverId, model, effort } : undefined}
            onSelect={handleSelectModel}
            onOpenSettings={onOpenSettings}
            onRefreshProviders={onRefreshProviders}
            placeholder="搜索或按公司下拉选择可用模型..."
            ariaLabel="选择成员模型与供应商"
          />
        </div>

        <label className="block space-y-1">
          <span className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
            群昵称
          </span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="w-full px-3 py-1.5 rounded-lg border text-[13px]"
            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
          />
        </label>

        <label className="block space-y-1">
          <span className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
            角色设定 / Prompt（可选）
          </span>
          <textarea
            value={rolePrompt}
            onChange={(e) => setRolePrompt(e.target.value)}
            rows={2}
            placeholder="例如：作为严格的代码审阅专家，优先指出潜在 bug 与安全漏洞"
            className="w-full px-3 py-1.5 rounded-lg border text-[12.5px] resize-y"
            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
          />
        </label>

        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-1.5">
            {AVATAR_PALETTE.map((hex) => (
              <button
                key={hex}
                type="button"
                onClick={() => setColor(hex)}
                aria-label={`颜色 ${hex}`}
                className="w-5 h-5 rounded-full cursor-pointer border-2"
                style={{
                  background: hex,
                  borderColor: color === hex ? 'var(--text-primary)' : 'transparent',
                }}
              />
            ))}
          </div>

          <div className="flex items-center gap-3 text-[12.5px]">
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={readOnly}
                onChange={(e) => setReadOnly(e.target.checked)}
                className="accent-[var(--ink)]"
              />
              <span>只读顾问</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                checked={isLead}
                onChange={(e) => setIsLead(e.target.checked)}
                className="accent-[var(--ink)]"
              />
              <span>设为群主</span>
            </label>
          </div>
        </div>
      </div>
    </Modal>
  )
}
