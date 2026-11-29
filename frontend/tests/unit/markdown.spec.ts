import { describe, expect, it } from 'vitest'
import { isSafeLink, renderMarkdown } from '@/lib/markdown'

describe('safe markdown rendering', () => {
  it('renders headings, lists and code blocks', () => {
    const html = renderMarkdown('# 标题\n\n- 第一项\n- 第二项\n\n```ts\nconst value = 1\n```')
    expect(html).toContain('<h1>标题</h1>')
    expect(html).toContain('<li>第一项</li>')
    expect(html).toContain('<code class="language-ts">')
  })

  it('escapes raw HTML instead of injecting it', () => {
    const html = renderMarkdown('<script>alert(1)</script><img src=x onerror=alert(1)>')
    expect(html).not.toContain('<script>')
    expect(html).not.toContain('<img')
    expect(html).toContain('&lt;script&gt;')
  })

  it('does not create links for javascript or data protocols', () => {
    const html = renderMarkdown(
      '[点我](javascript:alert(1)) [数据](data:text/html;base64,PHNjcmlwdD4=)',
    )
    expect(html).not.toContain('href="javascript:')
    expect(html).not.toContain('href="data:')
  })

  it('adds safe rel/target attributes to http links', () => {
    const html = renderMarkdown('[文档](https://example.com/a)')
    expect(html).toContain('href="https://example.com/a"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('rel="noopener noreferrer"')
  })

  it('does not load external images, only renders alt text', () => {
    const html = renderMarkdown('![追踪像素](https://example.com/pixel.png)')
    expect(html).not.toContain('<img')
    expect(html).not.toContain('pixel.png')
    expect(html).toContain('追踪像素')
  })

  it('pretty-prints JSON final answers as a code block', () => {
    const html = renderMarkdown('{"status":"target_achieved","value":5187}')
    expect(html).toContain('<pre><code class="language-json">')
    expect(html).toContain('&quot;value&quot;: 5187')
  })

  it('keeps long text inside the rendered body without truncation', () => {
    const source = '长文本'.repeat(2000)
    const html = renderMarkdown(source)
    expect(html.length).toBeGreaterThan(source.length)
  })

  it('classifies protocols consistently', () => {
    expect(isSafeLink('https://example.com')).toBe(true)
    expect(isSafeLink('http://example.com')).toBe(true)
    expect(isSafeLink('mailto:a@example.com')).toBe(true)
    expect(isSafeLink('/tasks/123')).toBe(true)
    expect(isSafeLink('#section')).toBe(true)
    expect(isSafeLink('//evil.example.com')).toBe(false)
    expect(isSafeLink('/\\evil.example.com')).toBe(false)
    expect(isSafeLink('javascript:alert(1)')).toBe(false)
    expect(isSafeLink(' java\tscript:alert(1)')).toBe(false)
    expect(isSafeLink('data:text/html,x')).toBe(false)
  })
})
