import { Scale } from 'lucide-react'
import type { ChatMessage } from '../../types'
import { Markdown } from '../ui/Markdown'
import { formatShortTime } from '../../utils'

export function ChallengeCard({ message }: { message: ChatMessage }) {
  const targetSeq = message.target_seq ?? message.challenge_meta?.target_seq
  const reviewer =
    message.challenge_meta?.reviewer ||
    message.reviewer_model ||
    message.reviewer_driver_id ||
    message.member_name ||
    message.author_name ||
    '独立审阅'
  const concern = message.concern || message.challenge_meta?.concern
  const assessment = message.assessment

  return (
    <div className="my-3 flex justify-center">
      <article
        className="w-full max-w-[760px] rounded-2xl border overflow-hidden"
        style={{
          background: 'var(--bg-surface)',
          borderColor: 'var(--violet)',
          boxShadow: 'var(--shadow-sm)',
        }}
      >
        <div
          className="flex items-center flex-wrap gap-2 px-4 py-2 border-b text-[12px]"
          style={{ background: 'var(--violet-soft)', borderColor: 'var(--border-subtle)' }}
        >
          <span
            className="inline-flex items-center gap-1 font-semibold"
            style={{ color: 'var(--violet)' }}
          >
            <Scale size={14} />
            {assessment === 'tie'
              ? '盲审仲裁 · TIEBREAK'
              : assessment === 'check'
                ? '盲审核验 · CHECK'
                : '盲审质疑回复 · Advisory'}
          </span>
          <span style={{ color: 'var(--text-secondary)' }}>审阅者：{reviewer}</span>
          {targetSeq ? (
            <span
              className="px-1.5 py-0.5 rounded font-mono text-[11px]"
              style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
            >
              针对 #{targetSeq}
            </span>
          ) : null}
          {(message.ts ?? message.at) && (
            <span className="ml-auto text-[11px]" style={{ color: 'var(--text-muted)' }}>
              {formatShortTime(message.ts ?? message.at)}
            </span>
          )}
        </div>
        <div className="px-4 py-3 space-y-2">
          {concern && (
            <div
              className="text-[12px] px-2.5 py-1.5 rounded-lg"
              style={{ background: 'var(--bg-elevated)', color: 'var(--text-secondary)' }}
            >
              关注点：{concern}
            </div>
          )}
          <Markdown content={message.text} />
        </div>
      </article>
    </div>
  )
}
