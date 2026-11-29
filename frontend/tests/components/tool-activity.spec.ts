import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolActivity from '@/components/app/ToolActivity.vue'
import type { TaskListItem, ToolCall } from '@/types/api'

function task(status: TaskListItem['status']): TaskListItem {
  return {
    id: 'task-1',
    objective: '测试任务',
    status,
    total_tokens: 0,
    created_at: '2026-01-01T00:00:00Z',
    completed_at: null,
  }
}

const call: ToolCall = {
  id: 'call-1',
  tool_name: 'calculator',
  tool_version: null,
  logical_call_id: 'logical-call-1',
  status: 'failed',
  risk_level: 'low',
  requires_approval: false,
  retry_count: 0,
  input: { expression: '1+1' },
  started_at: '2026-01-01T00:00:00Z',
  completed_at: '2026-01-01T00:00:01Z',
}

describe('ToolActivity', () => {
  it('distinguishes a pending task from no tool records', () => {
    const wrapper = mount(ToolActivity, {
      props: { calls: [], task: task('pending') },
    })
    expect(wrapper.text()).toContain('任务尚未开始执行')
    expect(wrapper.text()).not.toContain('本次运行没有工具调用')
    wrapper.unmount()
  })

  it('describes an active run with no calls as not yet called', () => {
    const wrapper = mount(ToolActivity, {
      props: { calls: [], task: task('running') },
    })
    expect(wrapper.text()).toContain('尚未产生工具调用')
    expect(wrapper.text()).toContain('Agent 正在执行')
    wrapper.unmount()
  })

  it('describes a terminal run with no calls as no records', () => {
    const wrapper = mount(ToolActivity, {
      props: { calls: [], task: task('completed') },
    })
    expect(wrapper.text()).toContain('本次运行没有工具调用')
    wrapper.unmount()
  })

  it('shows a loading state before deciding the result', () => {
    const wrapper = mount(ToolActivity, {
      props: { calls: [], task: task('running'), loading: true },
    })
    expect(wrapper.text()).toContain('正在加载工具调用')
    expect(wrapper.text()).not.toContain('尚未产生工具调用')
    wrapper.unmount()
  })

  it('shows a retryable error instead of an empty state when the request fails', async () => {
    const wrapper = mount(ToolActivity, {
      props: {
        calls: [],
        task: task('running'),
        error: '工具调用加载失败，请稍后重试。',
      },
    })
    expect(wrapper.text()).toContain('工具调用加载失败')
    expect(wrapper.text()).toContain('这不代表本次运行没有调用记录')
    expect(wrapper.text()).not.toContain('尚未产生工具调用')
    expect(wrapper.get('[role="alert"]')).toBeTruthy()
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)
    wrapper.unmount()
  })

  it('renders failed tool calls as failures, not as an empty state', () => {
    const wrapper = mount(ToolActivity, {
      props: { calls: [call], task: task('failed') },
    })
    expect(wrapper.text()).toContain('calculator')
    expect(wrapper.text()).toContain('执行失败')
    expect(wrapper.text()).not.toContain('本次运行没有工具调用')
    wrapper.unmount()
  })
})
