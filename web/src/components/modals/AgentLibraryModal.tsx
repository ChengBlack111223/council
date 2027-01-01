import { useState } from 'react'
import {
  CheckCircle2,
  Edit3,
  Loader2,
  Plus,
  Trash2,
  XCircle,
  Zap,
} from 'lucide-react'
import { api } from '../../api'
import type { ProviderKind, ProviderSpec, TestProviderResult } from '../../types'
import { Modal } from '../ui/Modal'

interface AgentLibraryModalProps {
  open: boolean
  providers: ProviderSpec[]
  onClose: () => void
  onChanged: () => Promise<void>
}

interface QuickTemplate {
  name: string
  base_url: string
  model: string
  kind: ProviderKind
}

const API_TEMPLATES: QuickTemplate[] = [
  { name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', kind: 'openai_api' },
  { name: 'Kimi (Moonshot)', base_url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', kind: 'openai_api' },
  { name: 'Qwen (通义)', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus', kind: 'openai_api' },
  { name: 'Grok (xAI)', base_url: 'https://api.x.ai/v1', model: 'grok-3', kind: 'openai_api' },
  { name: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1', model: 'openai/gpt-4o-mini', kind: 'openai_api' },
  { name: 'Ollama (本地)', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5-coder:7b', kind: 'openai_api' },
]

export function AgentLibraryModal({ open, providers, onClose, onChanged }: AgentLibraryModalProps) {
  const [editingId, setEditingId] = useState<string | null>(null)
  const [showForm, setShowForm] = useState(false)
  const [kind, setKind] = useState<ProviderKind>('openai_api')
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [model, setModel] = useState('')
  const [modelsText, setModelsText] = useState('')
  const [readOnlyTools, setReadOnlyTools] = useState(true)
  const [cliPath, setCliPath] = useState('')
  const [argsTemplate, setArgsTemplate] = useState('-p "{prompt}" --model {model}')
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  const [testingId, setTestingId] = useState<string | null>(null)
  const [testResults, setTestResults] = useState<Record<string, TestProviderResult>>({})

  const builtins = providers.filter((p) => p.builtin)
  const customs = providers.filter((p) => !p.builtin)
  const claudeProvider = builtins.find((p) => p.id === 'claude')

  const openNewForm = () => {
    setEditingId(null)
    setKind('openai_api')
    setName('')
    setBaseUrl('')
    setApiKey('')
    setModel('')
    setModelsText('')
    setReadOnlyTools(true)
    setCliPath('')
    setArgsTemplate('-p "{prompt}" --model {model}')
    setFormError(null)
    setShowForm(true)
  }

  const openEditForm = (p: ProviderSpec) => {
    setEditingId(p.id)
    setKind(p.kind)
    setName(p.name)
    setBaseUrl(p.config?.base_url || '')
    setApiKey('')
    setModel(p.default_model || '')
    setModelsText((p.models || []).join(', '))
    const rawTools = p.config?.read_only_tools
    setReadOnlyTools(Array.isArray(rawTools) ? rawTools.length > 0 : Boolean(rawTools ?? true))
    setCliPath(p.config?.cli_path || '')
    const rawArgs = p.config?.args_template
    setArgsTemplate(
      Array.isArray(rawArgs) ? rawArgs.join(' ') : rawArgs || '-p "{prompt}" --model {model}',
    )
    setFormError(null)
    setShowForm(true)
  }

  const applyTemplate = (tpl: QuickTemplate) => {
    setKind(tpl.kind)
    setName(tpl.name)
    setBaseUrl(tpl.base_url)
    setModel(tpl.model)
    setModelsText(tpl.model)
  }

  const saveForm = async () => {
    if (!name.trim()) {
      setFormError('请输入 Agent 名称')
      return
    }
    if (kind !== 'custom_cli' && !baseUrl.trim()) {
      setFormError('请输入 API Base URL')
      return
    }
    if (kind === 'custom_cli' && !cliPath.trim()) {
      setFormError('请输入 CLI 可执行文件路径')
      return
    }

    const modelsList = modelsText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    if (model.trim() && !modelsList.includes(model.trim())) {
      modelsList.unshift(model.trim())
    }

    const config: Record<string, unknown> =
      kind === 'custom_cli'
        ? { cli_path: cliPath.trim(), args_template: argsTemplate.trim() }
        : {
            base_url: baseUrl.trim(),
            read_only_tools: readOnlyTools ? ['read_file', 'list_dir', 'search_text'] : [],
            ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
          }

    const payload: Record<string, unknown> = {
      name: name.trim(),
      kind,
      default_model: model.trim() || modelsList[0] || '',
      models: modelsList,
      enabled: true,
      config,
    }

    setSaving(true)
    setFormError(null)
    try {
      if (editingId) {
        await api.updateProvider(editingId, payload)
      } else {
        await api.createProvider(payload)
      }
      await onChanged()
      setShowForm(false)
    } catch (err) {
      setFormError(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const toggleBuiltin = async (p: ProviderSpec) => {
    await api.updateProvider(p.id, { enabled: !p.enabled })
    await onChanged()
  }

  const deleteCustom = async (p: ProviderSpec) => {
    await api.deleteProvider(p.id)
    await onChanged()
  }

  const runTest = async (id: string) => {
    setTestingId(id)
    try {
      const res = await api.testProvider(id)
      setTestResults((prev) => ({ ...prev, [id]: res }))
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [id]: { ok: false, error: err instanceof Error ? err.message : '测试失败' },
      }))
    } finally {
      setTestingId(null)
    }
  }

  const renderTestResult = (id: string) => {
    const res = testResults[id]
    if (!res) return null
    return (
      <div
        className="mt-2 px-2.5 py-1.5 rounded-lg text-[11.5px] flex items-start gap-2"
        style={{
          background: res.ok ? 'var(--accent-soft)' : 'var(--red-soft)',
          color: res.ok ? 'var(--accent)' : 'var(--red)',
        }}
      >
        {res.ok ? (
          <CheckCircle2 size={13} className="mt-0.5 shrink-0" />
        ) : (
          <XCircle size={13} className="mt-0.5 shrink-0" />
        )}
        <div className="min-w-0 break-words">
          {res.ok ? (
            <>
              连接成功 · {res.latency_ms ? `${res.latency_ms}ms` : ''}{' '}
              {res.model ? `· ${res.model}` : ''}
              {res.reply ? <div className="opacity-85 mt-0.5 truncate">{res.reply}</div> : null}
            </>
          ) : (
            <span>{res.error || '连接失败'}</span>
          )}
        </div>
      </div>
    )
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Agent 库管理"
      subtitle="管理内置本地驱动（CodeBuddy / Antigravity / Codex）以及自定义 API 或 CLI Agent"
      maxWidth={760}
      footer={
        <button
          type="button"
          onClick={onClose}
          className="px-4 py-2 rounded-xl text-[13px] font-medium border cursor-pointer hover:bg-[var(--bg-hover)]"
          style={{ borderColor: 'var(--border-strong)' }}
        >
          完成
        </button>
      }
    >
      <div className="space-y-5 text-[13px]">
        {/* Built-in drivers */}
        <section className="space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[13.5px] font-semibold">内置驱动</h2>
            {claudeProvider && (
              <label className="inline-flex items-center gap-2 text-[12px] cursor-pointer">
                <input
                  type="checkbox"
                  checked={claudeProvider.enabled}
                  onChange={() => void toggleBuiltin(claudeProvider)}
                  className="accent-emerald-600"
                />
                <span style={{ color: 'var(--text-secondary)' }}>显示/启用 Claude Code</span>
              </label>
            )}
          </div>

          <div className="space-y-2">
            {builtins
              .filter((p) => !p.default_hidden || p.enabled)
              .map((p) => (
                <div
                  key={p.id}
                  className="rounded-xl border p-3"
                  style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
                >
                  <div className="flex items-center justify-between gap-3 flex-wrap">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold">{p.name}</span>
                        <span
                          className="px-1.5 py-[1px] rounded text-[10.5px] font-medium"
                          style={{
                            background: p.installed ? 'var(--accent-soft)' : 'var(--bg-chip)',
                            color: p.installed ? 'var(--accent)' : 'var(--text-muted)',
                          }}
                        >
                          {p.installed ? p.status_text || '已就绪' : '未安装'}
                        </span>
                        <span
                          className="px-1.5 py-[1px] rounded text-[10.5px] font-mono"
                          style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                        >
                          {p.models.length} 模型
                        </span>
                      </div>
                      <div className="text-[11.5px] mt-1 font-mono truncate max-w-[460px]" style={{ color: 'var(--text-muted)' }}>
                        默认模型：{p.default_model || '—'}
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        disabled={testingId !== null || !p.installed}
                        onClick={() => void runTest(p.id)}
                        className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[12px] cursor-pointer hover:bg-[var(--bg-hover)] disabled:opacity-45"
                        style={{ borderColor: 'var(--border-strong)', background: 'var(--bg-surface)' }}
                      >
                        {testingId === p.id ? (
                          <Loader2 size={12} className="animate-spin" />
                        ) : (
                          <Zap size={12} />
                        )}
                        测试连接
                      </button>
                    </div>
                  </div>

                  {p.models.length > 0 && (
                    <div className="flex flex-wrap gap-1 mt-2">
                      {p.models.map((m) => (
                        <span
                          key={m}
                          className="px-1.5 py-0.5 rounded font-mono text-[10.5px]"
                          style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                        >
                          {m}
                        </span>
                      ))}
                    </div>
                  )}

                  {renderTestResult(p.id)}
                </div>
              ))}
          </div>
        </section>

        {/* Custom Agents */}
        <section className="space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[13.5px] font-semibold">自定义 Agent ({customs.length})</h2>
            <button
              type="button"
              onClick={openNewForm}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-[12px] font-semibold cursor-pointer"
              style={{ background: 'var(--accent)', color: '#fff' }}
            >
              <Plus size={13} />
              添加自定义 Agent
            </button>
          </div>

          {customs.length === 0 && !showForm && (
            <div
              className="rounded-xl border border-dashed p-5 text-center text-[12.5px]"
              style={{ borderColor: 'var(--border-strong)', color: 'var(--text-muted)' }}
            >
              尚未添加自定义 API / CLI Agent，支持 DeepSeek、Kimi、Qwen、Grok、OpenRouter、Ollama 及任意 OpenAI/Anthropic 兼容接口。
            </div>
          )}

          <div className="space-y-2">
            {customs.map((p) => (
              <div
                key={p.id}
                className="rounded-xl border p-3"
                style={{ background: 'var(--bg-elevated)', borderColor: 'var(--border-subtle)' }}
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold">{p.name}</span>
                      <span
                        className="px-1.5 py-[1px] rounded text-[10.5px] font-mono"
                        style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
                      >
                        {p.kind}
                      </span>
                      {p.config?.api_key_set && (
                        <span
                          className="px-1.5 py-[1px] rounded text-[10.5px] font-mono"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          Key ****{p.config.api_key_suffix || ''}
                        </span>
                      )}
                    </div>
                    <div className="text-[11.5px] font-mono mt-1 truncate max-w-[440px]" style={{ color: 'var(--text-muted)' }}>
                      {p.kind === 'custom_cli' ? p.config?.cli_path : p.config?.base_url} · {p.default_model}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      disabled={testingId !== null}
                      onClick={() => void runTest(p.id)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)]"
                      style={{ borderColor: 'var(--border-strong)', background: 'var(--bg-surface)' }}
                    >
                      {testingId === p.id ? <Loader2 size={12} className="animate-spin" /> : <Zap size={12} />}
                      测试连接
                    </button>
                    <button
                      type="button"
                      onClick={() => openEditForm(p)}
                      aria-label="编辑"
                      className="p-1.5 rounded-lg border cursor-pointer hover:bg-[var(--bg-hover)]"
                      style={{ borderColor: 'var(--border-subtle)' }}
                    >
                      <Edit3 size={13} />
                    </button>
                    <button
                      type="button"
                      onClick={() => void deleteCustom(p)}
                      aria-label="删除"
                      className="p-1.5 rounded-lg border cursor-pointer hover:bg-[var(--red-soft)]"
                      style={{ borderColor: 'var(--border-subtle)', color: 'var(--red)' }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
                {renderTestResult(p.id)}
              </div>
            ))}
          </div>
        </section>

        {/* Add / Edit Custom Provider Form */}
        {showForm && (
          <section
            className="rounded-xl border p-4 space-y-3"
            style={{ background: 'var(--bg-elevated)', borderColor: 'var(--accent)' }}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[13.5px] font-semibold">
                {editingId ? '编辑自定义 Agent' : '添加自定义 Agent'}
              </h3>
              <button
                type="button"
                onClick={() => setShowForm(false)}
                className="text-[12px] cursor-pointer"
                style={{ color: 'var(--text-secondary)' }}
              >
                收起
              </button>
            </div>

            {formError && (
              <div className="px-3 py-1.5 rounded-lg text-[12px]" style={{ background: 'var(--red-soft)', color: 'var(--red)' }}>
                {formError}
              </div>
            )}

            {/* Quick Fill Templates */}
            <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
              <span style={{ color: 'var(--text-muted)' }}>快捷填充：</span>
              {API_TEMPLATES.map((tpl) => (
                <button
                  key={tpl.name}
                  type="button"
                  onClick={() => applyTemplate(tpl)}
                  className="px-2 py-0.5 rounded-md border cursor-pointer hover:bg-[var(--bg-hover)]"
                  style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-subtle)' }}
                >
                  {tpl.name}
                </button>
              ))}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[12.5px]">
              <label className="block space-y-1">
                <span style={{ color: 'var(--text-secondary)' }}>协议类型</span>
                <select
                  value={kind}
                  onChange={(e) => setKind(e.target.value as ProviderKind)}
                  className="w-full px-2.5 py-1.5 rounded-lg border"
                  style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                >
                  <option value="openai_api">OpenAI 兼容 API</option>
                  <option value="anthropic_api">Anthropic 兼容 API</option>
                  <option value="custom_cli">自定义 CLI 模板</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span style={{ color: 'var(--text-secondary)' }}>显示名称</span>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="例如：DeepSeek Reasoner"
                  className="w-full px-2.5 py-1.5 rounded-lg border"
                  style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                />
              </label>
            </div>

            {kind === 'custom_cli' ? (
              <div className="space-y-2.5 text-[12.5px]">
                <label className="block space-y-1">
                  <span style={{ color: 'var(--text-secondary)' }}>CLI 可执行路径</span>
                  <input
                    value={cliPath}
                    onChange={(e) => setCliPath(e.target.value)}
                    placeholder="例如：C:\tools\my-agent.exe"
                    className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                </label>
                <label className="block space-y-1">
                  <span style={{ color: 'var(--text-secondary)' }}>参数模板（支持 {'{prompt}'}, {'{model}'}, {'{cwd}'}）</span>
                  <input
                    value={argsTemplate}
                    onChange={(e) => setArgsTemplate(e.target.value)}
                    className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                </label>
              </div>
            ) : (
              <div className="space-y-2.5 text-[12.5px]">
                <label className="block space-y-1">
                  <span style={{ color: 'var(--text-secondary)' }}>Base URL</span>
                  <input
                    value={baseUrl}
                    onChange={(e) => setBaseUrl(e.target.value)}
                    placeholder="https://api.deepseek.com/v1"
                    className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                </label>
                <label className="block space-y-1">
                  <span style={{ color: 'var(--text-secondary)' }}>
                    API Key {editingId ? '（留空保留现有密钥）' : ''}
                  </span>
                  <input
                    type="password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="sk-..."
                    autoComplete="off"
                    className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                    style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                  />
                </label>
                {kind === 'openai_api' && (
                  <label className="inline-flex items-center gap-2 cursor-pointer text-[12px]">
                    <input
                      type="checkbox"
                      checked={readOnlyTools}
                      onChange={(e) => setReadOnlyTools(e.target.checked)}
                      className="accent-emerald-600"
                    />
                    <span>启用只读工作区工具（read_file / list_dir / search_text）</span>
                  </label>
                )}
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[12.5px]">
              <label className="block space-y-1">
                <span style={{ color: 'var(--text-secondary)' }}>默认模型</span>
                <input
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="deepseek-chat"
                  className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                  style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                />
              </label>
              <label className="block space-y-1">
                <span style={{ color: 'var(--text-secondary)' }}>可选模型列表（逗号分隔）</span>
                <input
                  value={modelsText}
                  onChange={(e) => setModelsText(e.target.value)}
                  placeholder="deepseek-chat, deepseek-reasoner"
                  className="w-full px-2.5 py-1.5 rounded-lg border font-mono"
                  style={{ background: 'var(--bg-input)', borderColor: 'var(--border-subtle)' }}
                />
              </label>
            </div>

            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setShowForm(false)}
                className="px-3.5 py-1.5 rounded-lg border text-[12.5px] cursor-pointer"
                style={{ borderColor: 'var(--border-strong)' }}
              >
                取消
              </button>
              <button
                type="button"
                disabled={saving}
                onClick={saveForm}
                className="px-4 py-1.5 rounded-lg text-[12.5px] font-semibold cursor-pointer disabled:opacity-50"
                style={{ background: 'var(--accent)', color: '#fff' }}
              >
                {saving ? '保存中...' : editingId ? '保存修改' : '添加并保存'}
              </button>
            </div>
          </section>
        )}
      </div>
    </Modal>
  )
}
