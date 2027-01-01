import { useMemo, useState, type ComponentPropsWithoutRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeKatex from 'rehype-katex'
import hljs from 'highlight.js/lib/common'
import 'katex/dist/katex.min.css'
import { Check, Copy } from 'lucide-react'
import { openUrlSafely, safeExternalHref } from '../../utils'

const MAX_HIGHLIGHT_CHARS = 50000

function CodeBlock({ language, code }: { language: string; code: string }) {
  const [copied, setCopied] = useState(false)
  const normLang = language.trim().toLowerCase()

  const highlightedHtml = useMemo(() => {
    if (!normLang || code.length > MAX_HIGHLIGHT_CHARS) return null
    try {
      if (!hljs.getLanguage(normLang)) return null
      return hljs.highlight(code, { language: normLang, ignoreIllegals: true }).value
    } catch {
      return null
    }
  }, [normLang, code])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1600)
    } catch {
      // ignore clipboard errors
    }
  }

  return (
    <div
      className="my-3 rounded-xl overflow-hidden border"
      style={{
        borderColor: 'var(--border-subtle)',
        background: 'var(--bg-code)',
        boxShadow: 'none',
      }}
    >
      <div
        className="flex items-center justify-between px-3.5 py-2 text-[11.5px] border-b"
        style={{
          background: 'var(--bg-code-header)',
          borderColor: 'var(--border-subtle)',
          color: 'var(--text-secondary)',
        }}
      >
        <span className="font-mono font-medium uppercase tracking-wider">{normLang || 'text'}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md transition-colors cursor-pointer hover:bg-[var(--bg-hover)]"
          style={{ color: copied ? 'var(--accent)' : 'var(--text-secondary)' }}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          <span>{copied ? '已复制' : '复制'}</span>
        </button>
      </div>
      <pre
        className="m-0 px-3.5 py-3 overflow-x-auto scroller leading-[1.58]"
        style={{ fontSize: 'var(--code-font-size)' }}
      >
        {highlightedHtml !== null ? (
          <code
            className={`hljs language-${normLang}`}
            dangerouslySetInnerHTML={{ __html: highlightedHtml }}
          />
        ) : (
          <code>{code}</code>
        )}
      </pre>
    </div>
  )
}

function MarkdownPre({ children }: ComponentPropsWithoutRef<'pre'>) {
  const child = Array.isArray(children) ? children[0] : children
  if (
    child &&
    typeof child === 'object' &&
    'props' in child &&
    child.props &&
    typeof child.props === 'object'
  ) {
    const props = child.props as { className?: string; children?: unknown }
    const match = /language-([^\s]+)/.exec(props.className || '')
    const lang = match ? match[1] : ''
    const code = String(props.children ?? '').replace(/\n$/, '')
    return <CodeBlock language={lang} code={code} />
  }
  return <CodeBlock language="" code={String(children ?? '')} />
}

function MarkdownLink({ href, children }: ComponentPropsWithoutRef<'a'>) {
  const safe = safeExternalHref(href)
  if (!safe) {
    return <span>{children}</span>
  }
  return (
    <a
      href={safe}
      rel="noopener noreferrer"
      onClick={(e) => {
        e.preventDefault()
        openUrlSafely(safe)
      }}
    >
      {children}
    </a>
  )
}

export function Markdown({ content }: { content: string }) {
  if (!content) return null
  return (
    <div className="council-md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[[rehypeKatex, { throwOnError: false, strict: false }]]}
        skipHtml
        components={{
          pre: MarkdownPre,
          a: MarkdownLink,
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  )
}
