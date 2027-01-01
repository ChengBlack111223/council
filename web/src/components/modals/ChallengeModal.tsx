import { useEffect, useState } from 'react'
import { Scale } from 'lucide-react'
import type { ChatMessage, ProviderSpec } from '../../types'
import { Modal } from '../ui/Modal'
import { ModelPickerCombobox } from '../ui/ModelPicker'

interface ChallengeModalProps {
  open: boolean
  targetMessage: ChatMessage | null
  providers: ProviderSpec[]
  onOpenSettings?: () => void
  onRefreshProviders?: () => Promise<void> | void
  onClose: () => void
  onSubmit: (payload: {
    message_seq: number
    concern?: string
    reviewer_driver_id?: string
    reviewer_model?: string
  }) => Promise<void>
}

export function ChallengeModal({
  open,
  targetMessage,
  providers,
  onOpenSettings,
  onRefreshProviders,
  onClose,
  onSubmit,
}: ChallengeModalProps) {
  const [concern, setConcern] = useState('')
  const [driverId, setDriverId] = useState('')
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) return
    setConcern('')
    setDriverId('')
    setModel('')
    setError(null)
  }, [open, targetMessage?.seq])

  const handleConfirm = async () => {
    if (!targetMessage) return
    setError(null)
    setBusy(true)
    try {
      await onSubmit({
        message_seq: targetMessage.seq,
        concern: concern.trim() || undefined,
        reviewer_driver_id: driverId || undefined,
        reviewer_model: model || undefined,
      })
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : '发起匿名盲审失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="质疑此条 · 盲审核验"
      subtitle="由独立模型在不知发言者身份的情况下复核该条结论并给出仲裁意见"
      maxWidth={540}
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
            disabled={busy || !targetMessage}
            onClick={handleConfirm}
            className="council-btn-primary inline-flex items-center gap-1.5 px-5 py-2 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            <Scale size={14} />
            {busy ? '发起中...' : '发起匿名盲审'}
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
        {targetMessage && (
          <div
            className="rounded-xl border p-3 space-y-1"
            style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
          >
            <div className="text-[11.5px] font-medium" style={{ color: 'var(--text-muted)' }}>
              被质疑消息摘要（#{targetMessage.seq}）
            </div>
            <div className="text-[12.5px] leading-relaxed line-clamp-5 whitespace-pre-wrap break-words">
              {targetMessage.text}
            </div>
          </div>
        )}

        <label className="block space-y-1">
          <span className="font-medium">质疑点 / 关注方向（可选）</span>
          <textarea
            value={concern}
            onChange={(e) => setConcern(e.target.value)}
            autoFocus
            rows={3}
            placeholder="例如：是否存在边界条件遗漏、性能隐患或未验证的假设？"
            className="w-full px-3 py-2 rounded-xl border text-[12.5px] resize-y"
            style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
          />
        </label>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              指定审阅模型（可选，默认自动挑选）
            </span>
            {(driverId || model) && (
              <button
                type="button"
                onClick={() => {
                  setDriverId('')
                  setModel('')
                }}
                className="text-[11.5px] cursor-pointer hover:underline"
                style={{ color: 'var(--text-primary)' }}
              >
                恢复自动
              </button>
            )}
          </div>
          <ModelPickerCombobox
            mode="single"
            className="w-full"
            providers={providers}
            value={driverId && model ? { driverId, model } : undefined}
            onSelect={(item) => {
              setDriverId(item.driverId)
              setModel(item.model)
            }}
            onOpenSettings={onOpenSettings}
            onRefreshProviders={onRefreshProviders}
            placeholder="自动选择独立审阅者（点击或搜索指定模型）"
            ariaLabel="指定审阅模型"
          />
        </div>
      </div>
    </Modal>
  )
}
