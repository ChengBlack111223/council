import { Bug, LayoutGrid, Layers, ShieldCheck, Users } from 'lucide-react'
import type { TeamTemplate } from '../../types'

export interface TeamTemplatePickerProps {
  templates: TeamTemplate[]
  selectedId: string | null | undefined
  onSelect: (template: TeamTemplate) => void
}

function pickTemplateIcon(tpl: TeamTemplate) {
  const key = `${tpl.id} ${tpl.name}`.toLowerCase()
  if (tpl.routing_mode === 'compare' || key.includes('对比') || key.includes('compare')) {
    return LayoutGrid
  }
  if (key.includes('review') || key.includes('审查') || key.includes('审计')) {
    return ShieldCheck
  }
  if (key.includes('bug') || key.includes('排障') || key.includes('调试') || key.includes('fix')) {
    return Bug
  }
  if (key.includes('arch') || key.includes('架构') || key.includes('研发') || key.includes('dev')) {
    return Layers
  }
  return Users
}

export function TeamTemplatePicker({ templates, selectedId, onSelect }: TeamTemplatePickerProps) {
  if (!templates || templates.length === 0) return null

  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
      {templates.map((tpl) => {
        const Icon = pickTemplateIcon(tpl)
        const selected = selectedId === tpl.id
        const memberList = tpl.members || []
        const leadCount = memberList.filter((m) => m.is_lead).length
        const readOnlyCount = memberList.filter((m) => m.read_only).length
        const writableCount = memberList.filter((m) => !m.read_only).length

        return (
          <button
            key={tpl.id}
            type="button"
            aria-pressed={selected}
            onClick={() => onSelect(tpl)}
            className="p-2.5 rounded-xl border text-left cursor-pointer transition-colors hover:bg-[var(--bg-hover)] flex flex-col gap-1.5 min-w-0"
            style={{
              background: selected ? 'var(--accent-soft)' : 'var(--bg-elevated)',
              borderColor: selected ? 'var(--accent)' : 'var(--border-subtle)',
            }}
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <Icon
                size={14}
                className="shrink-0"
                style={{ color: selected ? 'var(--accent)' : 'var(--text-secondary)' }}
              />
              <span
                className="text-[12.5px] font-semibold truncate flex-1"
                style={{ color: 'var(--text-primary)' }}
              >
                {tpl.name}
              </span>
              <span
                className="px-1.5 py-[1px] rounded text-[9.5px] font-medium shrink-0"
                style={{
                  background: tpl.builtin ? 'var(--bg-chip)' : 'var(--blue-soft)',
                  color: tpl.builtin ? 'var(--text-muted)' : 'var(--blue)',
                }}
              >
                {tpl.builtin ? '内置' : '自定义'}
              </span>
            </div>

            {tpl.description && (
              <div
                className="text-[11px] truncate"
                style={{ color: 'var(--text-secondary)' }}
                title={tpl.description}
              >
                {tpl.description}
              </div>
            )}

            <div className="flex items-center flex-wrap gap-1 mt-auto pt-0.5 text-[10px]">
              <span
                className="px-1.5 py-[1px] rounded font-medium"
                style={{ background: 'var(--bg-chip)', color: 'var(--text-secondary)' }}
              >
                {memberList.length} 人
              </span>
              {leadCount > 0 && (
                <span
                  className="px-1.5 py-[1px] rounded font-medium"
                  style={{ background: 'var(--amber-soft)', color: 'var(--amber)' }}
                >
                  主管{leadCount > 1 ? ` ${leadCount}` : ''}
                </span>
              )}
              {writableCount > 0 && (
                <span
                  className="px-1.5 py-[1px] rounded font-medium"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  可写{writableCount > 1 ? ` ${writableCount}` : ''}
                </span>
              )}
              {readOnlyCount > 0 && (
                <span
                  className="px-1.5 py-[1px] rounded font-medium"
                  style={{ background: 'var(--blue-soft)', color: 'var(--blue)' }}
                >
                  只读{readOnlyCount > 1 ? ` ${readOnlyCount}` : ''}
                </span>
              )}
            </div>
          </button>
        )
      })}
    </div>
  )
}
