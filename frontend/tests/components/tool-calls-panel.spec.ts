import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolCallsPanel from '@/components/app/ToolCallsPanel.vue'
import type { ToolCall, ToolResult } from '@/types/api'

function call(id: string, overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: `logical-${id}`,
    status: 'completed',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: { expression: '(128 * 36) + 579' },
    started_at: '2026-11-29T06:00:00Z',
    completed_at: '2026-11-29T06:00:01Z',
    ...overrides,
  }
}

function result(
  id: string,
  callId: string,
  attempt = 1,
  overrides: Partial<ToolResult> = {},
): ToolResult {
  return {
    id,
    tool_call_id: callId,
    attempt_number: attempt,
    outcome: 'succeeded',
    output: { value: 5187 },
    error_type: null,
    error_message: null,
    execution_time_ms: 4,
    created_at: '2026-11-29T06:00:01Z',
    ...overrides,
  }
}

function mountPanel(calls: ToolCall[], results: ToolResult[], extra: Record<string, unknown> = {}) {
  return mount(ToolCallsPanel, {
    props: {
      calls,
      results,
      callsTotal: calls.length,
      resultsTotal: results.length,
      ...extra,
    },
  })
}

async function expandJson(wrapper: ReturnType<typeof mountPanel>, label: string) {
  const toggle = wrapper
    .findAll('[data-json-toggle]')
    .find((button) => button.text().includes(label))
  expect(toggle).toBeTruthy()
  await toggle!.trigger('click')
}

describe('ToolCallsPanel', () => {
  it('renders whitelisted input and output JSON for a successful call', async () => {
    const wrapper = mountPanel([call('call-1')], [result('r1', 'call-1')])
    expect(wrapper.text()).toContain('calculator')
    expect(wrapper.text()).toContain('第 1 次尝试')
    expect(wrapper.text()).toContain('成功')
    // Input and output start collapsed, showing only a structural summary.
    expect(wrapper.findAll('[data-json-body]')).toHaveLength(0)
    expect(wrapper.text()).toContain('输入')
    expect(wrapper.text()).toContain('输出')
    expect(wrapper.text()).toContain('1 个字段')
    expect(wrapper.text()).toContain('行')
    await expandJson(wrapper, '输入')
    await expandJson(wrapper, '输出')
    expect(wrapper.text()).toContain('"(128 * 36) + 579"')
    expect(wrapper.text()).toContain('5187')
  })

  it('keeps every attempt for the same call and shows a failure', () => {
    const wrapper = mountPanel(
      [call('call-1')],
      [
        result('r1', 'call-1', 1, {
          outcome: 'failed',
          error_type: 'tool_timeout',
          error_message: '工具执行超时',
          output: null,
        }),
        result('r2', 'call-1', 2),
      ],
    )
    expect(wrapper.text()).toContain('第 1 次尝试')
    expect(wrapper.text()).toContain('第 2 次尝试')
    expect(wrapper.text()).toContain('工具执行超时')
    expect(wrapper.findAll('[data-tool-result-id]')).toHaveLength(2)
  })

  it('shows repeated invocations of the same tool as separate calls', () => {
    const wrapper = mountPanel(
      [call('call-1'), call('call-2', { logical_call_id: 'logical-different' })],
      [result('r1', 'call-1'), result('r2', 'call-2')],
    )
    expect(wrapper.findAll('[data-tool-call-id]')).toHaveLength(2)
    expect(wrapper.text()).toContain('logical-call-1')
    expect(wrapper.text()).toContain('logical-different')
  })

  it('distinguishes a pending call from a missing result', () => {
    const wrapper = mountPanel([call('call-1', { status: 'running', completed_at: null })], [])
    expect(wrapper.text()).toContain('工具尚未返回结果')
  })

  it('does not show a result-loading failure as an empty result', () => {
    const wrapper = mountPanel([call('call-1')], [], {
      resultsError: '工具结果加载失败：服务内部错误',
    })
    expect(wrapper.text()).toContain('工具结果加载失败')
    expect(wrapper.text()).toContain('这不代表本次运行没有调用记录')
    expect(wrapper.text()).toContain('无法确认本次调用的输出')
  })

  it('shows an honest empty state when there are no calls', () => {
    const wrapper = mountPanel([], [])
    expect(wrapper.text()).toContain('本次运行没有工具调用')
  })

  it('shows orphan results separately without guessing a tool call', () => {
    const wrapper = mountPanel([call('call-1')], [result('orphan', 'call-missing')])
    expect(wrapper.text()).toContain('未关联的工具结果')
    expect(wrapper.text()).toContain('不按工具名称猜测归属')
  })

  it('copies only the public JSON text', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = mountPanel([call('call-1')], [result('r1', 'call-1')])
    const copyButtons = wrapper.findAll('[aria-label="复制输入"]')
    expect(copyButtons.length).toBeGreaterThan(0)
    const button = copyButtons[0]
    if (button) {
      await button.trigger('click')
    }
    expect(writeText).toHaveBeenCalledWith(
      JSON.stringify({ expression: '(128 * 36) + 579' }, null, 2),
    )
  })

  it('renders long JSON inside a scrollable pre block only after expansion', async () => {
    const wrapper = mountPanel(
      [call('call-1', { input: { text: 'x'.repeat(3000) } })],
      [result('r1', 'call-1')],
    )
    expect(wrapper.find('[data-json-body]').exists()).toBe(false)
    await expandJson(wrapper, '输入')
    const pre = wrapper.find('[data-json-body]')
    expect(pre.exists()).toBe(true)
    expect(pre.classes()).toContain('overflow-auto')
  })
})
