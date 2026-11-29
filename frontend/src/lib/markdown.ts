import MarkdownIt from 'markdown-it'
import type Token from 'markdown-it/lib/token.mjs'

/**
 * 最终回答的安全 Markdown 渲染。
 *
 * - `html: false`：原始 HTML 一律转义，不进入 DOM。
 * - `linkify: false`：不自动把纯文本变成链接。
 * - 链接协议白名单：仅 http / https / mailto 与站内绝对路径、锚点。
 * - 图片不加载外部资源，只渲染 alt 文本，避免内容触发外部请求。
 * - v-html 只接收本模块的输出；不直接注入用户原文。
 */
const md = new MarkdownIt({
  html: false,
  linkify: false,
  breaks: true,
  typographer: false,
})

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** 仅允许安全协议；协议判断前移除控制字符与空白，避免混淆绕过。 */
export function isSafeLink(href: string): boolean {
  const normalized = Array.from(href)
    .filter((character) => {
      const code = character.charCodeAt(0)
      return code > 0x20 && code !== 0x7f
    })
    .join('')
    .toLowerCase()
  if (!normalized) {
    return false
  }
  if (normalized.startsWith('#')) {
    return true
  }
  // 站内绝对路径：拒绝协议相对链接，也拒绝 /\evil.example 这类会被浏览器
  // 规范化成 //evil.example 的反斜杠变体。
  if (normalized.startsWith('/') && !normalized.startsWith('//')) {
    return !normalized.includes('\\')
  }
  return (
    normalized.startsWith('http://') ||
    normalized.startsWith('https://') ||
    normalized.startsWith('mailto:')
  )
}

function sanitizeLinks(tokens: Token[]): void {
  for (const token of tokens) {
    if (token.type !== 'inline' || !token.children) {
      continue
    }
    const children = token.children
    const unsafeOpens = new Set<number>()
    children.forEach((child, index) => {
      if (child.type !== 'link_open') {
        return
      }
      const href = child.attrGet('href') ?? ''
      if (isSafeLink(href)) {
        child.attrSet('target', '_blank')
        child.attrSet('rel', 'noopener noreferrer')
      } else {
        unsafeOpens.add(index)
      }
    })
    if (unsafeOpens.size === 0) {
      continue
    }

    const stack: { index: number; unsafe: boolean }[] = []
    children.forEach((child, index) => {
      if (child.type === 'link_open') {
        stack.push({ index, unsafe: unsafeOpens.has(index) })
        return
      }
      if (child.type !== 'link_close') {
        return
      }
      const open = stack.pop()
      if (!open?.unsafe) {
        return
      }
      const openToken = children[open.index]
      const closeToken = children[index]
      if (openToken && closeToken) {
        openToken.tag = 'span'
        openToken.attrs = []
        closeToken.tag = 'span'
        closeToken.attrs = []
      }
    })
  }
}

md.core.ruler.after('inline', 'taskforge_sanitize_links', (state) => {
  sanitizeLinks(state.tokens)
})

md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx]
  return escapeHtml(token?.content ?? '')
}

/** 若内容本身是 JSON（真实终态回答为确定性 JSON），按代码块美化，仍走安全渲染。 */
export function normalizeMarkdownSource(source: string): string {
  const trimmed = source.trim()
  if (!trimmed) {
    return ''
  }
  const looksLikeJson =
    (trimmed.startsWith('{') && trimmed.endsWith('}')) ||
    (trimmed.startsWith('[') && trimmed.endsWith(']'))
  if (!looksLikeJson) {
    return source
  }
  try {
    const parsed: unknown = JSON.parse(trimmed)
    if (parsed !== null && typeof parsed === 'object') {
      return `\`\`\`json\n${JSON.stringify(parsed, null, 2)}\n\`\`\``
    }
  } catch {
    // 不是合法 JSON，按原始文本处理。
  }
  return source
}

export function renderMarkdown(source: string): string {
  if (!source.trim()) {
    return ''
  }
  return md.render(normalizeMarkdownSource(source))
}
