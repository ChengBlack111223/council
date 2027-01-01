import { useEffect, useRef, useState } from 'react'
import { Check, Copy, Download, FolderCheck, FolderOpen, Loader2 } from 'lucide-react'
import { api } from '../../api'
import { Modal } from '../ui/Modal'

export interface ExportModalProps {
  open: boolean
  onClose: () => void
  roomId: string
  roomTitle: string
  hasWorkspace: boolean
  onToast?: (kind: 'success' | 'error' | 'info', text: string) => void
}

type ExportActionKind = 'save_file' | 'save_ws' | 'copy' | null

function sanitizeFilename(raw: string): string {
  const cleaned = raw
    .trim()
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '-')
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
  const base = cleaned || 'council-report'
  return base.toLowerCase().endsWith('.md') ? base : `${base}.md`
}

async function copyTextSafe(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // fall through to legacy textarea copy
    }
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  const ok = document.execCommand('copy')
  document.body.removeChild(ta)
  if (!ok) {
    throw new Error('无法写入剪贴板，请手动保存为文件')
  }
}

export function ExportModal({
  open,
  onClose,
  roomId,
  roomTitle,
  hasWorkspace,
  onToast,
}: ExportModalProps) {
  const [onlyHighlights, setOnlyHighlights] = useState(false)
  const [includeSteps, setIncludeSteps] = useState(true)
  const [includeThinking, setIncludeThinking] = useState(false)
  const [busyAction, setBusyAction] = useState<ExportActionKind>(null)
  const [copiedFlash, setCopiedFlash] = useState(false)
  const [savedPath, setSavedPath] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const flashTimerRef = useRef<number | null>(null)

  useEffect(() => {
    if (open) {
      setError(null)
      setSavedPath(null)
      setCopiedFlash(false)
      setBusyAction(null)
    } else if (flashTimerRef.current !== null) {
      window.clearTimeout(flashTimerRef.current)
      flashTimerRef.current = null
    }
  }, [open])

  useEffect(() => {
    return () => {
      if (flashTimerRef.current !== null) {
        window.clearTimeout(flashTimerRef.current)
      }
    }
  }, [])

  const runExport = async (action: Exclude<ExportActionKind, null>) => {
    if (busyAction !== null) return
    setError(null)
    setBusyAction(action)
    try {
      const res = await api.exportRoom(roomId, {
        only_highlights: onlyHighlights,
        include_steps: includeSteps,
        include_thinking: includeThinking,
        save_to_workspace: action === 'save_ws',
      })
      const filename = sanitizeFilename(res.filename || `${roomTitle || 'council-report'}.md`)

      if (action === 'save_file') {
        if (window.councilDesktop?.saveTextFile) {
          const result = await window.councilDesktop.saveTextFile(filename, res.markdown, [
            { name: 'Markdown', extensions: ['md'] },
          ])
          if (result.saved) {
            setSavedPath(result.path || filename)
            onToast?.('success', `已导出报告至 ${result.path || filename}`)
          }
        } else {
          const blob = new Blob([res.markdown], { type: 'text/markdown;charset=utf-8' })
          const url = URL.createObjectURL(blob)
          const link = document.createElement('a')
          link.href = url
          link.download = filename
          document.body.appendChild(link)
          link.click()
          document.body.removeChild(link)
          window.setTimeout(() => URL.revokeObjectURL(url), 1000)
          onToast?.('success', `已下载 ${filename}`)
        }
      } else if (action === 'save_ws') {
        const target = res.saved_path || `docs/${filename}`
        setSavedPath(target)
        onToast?.('success', `已保存至工作区 ${target}`)
      } else {
        await copyTextSafe(res.markdown)
        setCopiedFlash(true)
        if (flashTimerRef.current !== null) {
          window.clearTimeout(flashTimerRef.current)
        }
        flashTimerRef.current = window.setTimeout(() => {
          setCopiedFlash(false)
          flashTimerRef.current = null
        }, 2000)
        onToast?.('success', '已复制 Markdown 到剪贴板')
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '导出报告失败'
      setError(msg)
      onToast?.('error', msg)
    } finally {
      setBusyAction(null)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="导出群聊复盘报告"
      subtitle="生成结构化 Markdown 文档，便于复盘存档与分享"
      maxWidth={480}
      footer={
        <button
          type="button"
          onClick={onClose}
          className="council-btn-surface px-4 py-2 rounded-xl text-[13px] font-medium cursor-pointer"
        >
          关闭
        </button>
      }
    >
      <div className="space-y-4 text-[13px]">
        {error && (
          <div
            className="px-3 py-2 rounded-xl text-[12.5px]"
            style={{ background: 'var(--red-soft)', color: 'var(--red)' }}
          >
            {error}
          </div>
        )}

        <div
          className="rounded-xl border p-3.5 space-y-3"
          style={{
            background: 'var(--bg-elevated)',
            borderColor: 'var(--border-subtle)',
          }}
        >
          <div className="text-[12px] font-medium" style={{ color: 'var(--text-secondary)' }}>
            导出内容选项
          </div>

          <label className="flex items-start gap-2.5 text-[12.5px] cursor-pointer">
            <input
              type="checkbox"
              checked={onlyHighlights}
              onChange={(e) => setOnlyHighlights(e.target.checked)}
              className="mt-0.5 accent-[var(--ink)]"
            />
            <span className="leading-snug">
              仅导出关键结论（用户提问、里程碑、阻塞、裁判与验收单）
            </span>
          </label>

          <label className="flex items-start gap-2.5 text-[12.5px] cursor-pointer">
            <input
              type="checkbox"
              checked={includeSteps}
              onChange={(e) => setIncludeSteps(e.target.checked)}
              className="mt-0.5 accent-[var(--ink)]"
            />
            <span className="leading-snug">包含工具调用步骤</span>
          </label>

          <label className="flex items-start gap-2.5 text-[12.5px] cursor-pointer">
            <input
              type="checkbox"
              checked={includeThinking}
              onChange={(e) => setIncludeThinking(e.target.checked)}
              className="mt-0.5 accent-[var(--ink)]"
            />
            <span className="leading-snug">包含思考过程</span>
          </label>
        </div>

        {savedPath && (
          <div
            className="rounded-xl border px-3 py-2.5 flex items-center gap-2.5 text-[12px]"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--border-strong)',
              color: 'var(--text-primary)',
            }}
          >
            <FolderCheck size={14} className="shrink-0" style={{ color: 'var(--text-secondary)' }} />
            <div className="min-w-0 flex-1">
              <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                已保存路径
              </div>
              <div className="font-mono break-all text-[11.5px]">{savedPath}</div>
            </div>
            {window.councilDesktop?.openPathInExplorer && (
              <button
                type="button"
                onClick={() => void window.councilDesktop?.openPathInExplorer(savedPath)}
                title="在文件资源管理器中打开"
                className="council-btn-surface p-1.5 rounded-lg shrink-0 cursor-pointer"
                aria-label="在文件资源管理器中打开"
              >
                <FolderOpen size={13} />
              </button>
            )}
          </div>
        )}

        <div className="space-y-2 pt-1">
          <button
            type="button"
            disabled={busyAction !== null}
            onClick={() => void runExport('save_file')}
            className="council-btn-primary w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl text-[13px] font-semibold cursor-pointer"
          >
            {busyAction === 'save_file' ? (
              <Loader2 size={14} className="animate-spin" />
            ) : (
              <Download size={14} />
            )}
            <span>另存为 .md 文件</span>
          </button>

          <div className={`grid gap-2 ${hasWorkspace ? 'grid-cols-1 sm:grid-cols-2' : 'grid-cols-1'}`}>
            {hasWorkspace && (
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => void runExport('save_ws')}
                className="council-btn-surface inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-medium cursor-pointer"
              >
                {busyAction === 'save_ws' ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <FolderCheck size={13} />
                )}
                <span>保存到工作区 docs/</span>
              </button>
            )}
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => void runExport('copy')}
              className="council-btn-surface inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-[12.5px] font-medium cursor-pointer"
            >
              {busyAction === 'copy' ? (
                <Loader2 size={13} className="animate-spin" />
              ) : copiedFlash ? (
                <Check size={13} />
              ) : (
                <Copy size={13} />
              )}
              <span>{copiedFlash ? '已复制' : '复制 Markdown'}</span>
            </button>
          </div>
        </div>
      </div>
    </Modal>
  )
}
