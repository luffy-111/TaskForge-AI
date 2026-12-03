import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AgentPipeline from '@/components/app/AgentPipeline.vue'
import type {
  ExecutionStep,
  RunDetail,
  RunStatus,
  TaskListItem,
  TaskStatus,
  ToolCall,
} from '@/types/api'

function task(status: TaskStatus, objective = '测试任务目标'): TaskListItem {
  return {
    id: 'task-1',
    objective,
    status,
    total_tokens: 0,
    created_at: '2026-01-01T00:00:00Z',
    completed_at: ['completed', 'failed', 'cancelled'].includes(status)
      ? '2026-01-01T00:05:00Z'
      : null,
  }
}

function run(status: RunStatus): RunDetail {
  return {
    id: 'run-1',
    task_id: 'task-1',
    run_number: 1,
    status,
    retry_count: 0,
    replan_count: 0,
    started_at: status === 'pending' ? null : '2026-01-01T00:00:01Z',
    completed_at: ['completed', 'failed', 'cancelled'].includes(status)
      ? '2026-01-01T00:05:00Z'
      : null,
    token_usage: null,
  }
}

function step(overrides: Partial<ExecutionStep> = {}): ExecutionStep {
  return {
    id: 'step-1',
    logical_id: 'logical-1',
    plan_version: 1,
    step_index: 1,
    step_type: 'tool',
    name: '调用工具',
    description: null,
    status: 'running',
    attempt_count: 1,
    error_message: null,
    started_at: '2026-01-01T00:00:02Z',
    completed_at: null,
    ...overrides,
  }
}

function call(overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id: 'call-1',
    tool_name: 'calculator',
    tool_version: null,
    logical_call_id: 'logical-call-1',
    status: 'running',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: { expression: '1+1' },
    started_at: '2026-01-01T00:00:02Z',
    completed_at: null,
    ...overrides,
  }
}

function mountPipeline(
  status: TaskStatus,
  options: { steps?: ExecutionStep[]; calls?: ToolCall[]; objective?: string } = {},
) {
  return mount(AgentPipeline, {
    props: {
      task: task(status, options.objective),
      run: run(status),
      steps: options.steps ?? [],
      toolCalls: options.calls ?? [],
      loading: false,
    },
  })
}

describe('AgentPipeline', () => {
  it('shows pending as waiting for dispatch without any active node', () => {
    const wrapper = mountPipeline('pending')
    expect(wrapper.text()).toContain('等待调度')
    expect(wrapper.text()).toContain('Agent 尚未开始执行')
    expect(wrapper.find('[data-state="active"]').exists()).toBe(false)
    expect(wrapper.get('[data-execution-state]').attributes('data-execution-state')).toBe(
      'awaiting_dispatch',
    )
    expect(wrapper.get('[data-stage="receive"]').attributes('data-state')).toBe('completed')
    expect(wrapper.get('[data-stage="plan"]').attributes('data-state')).toBe('pending')
    expect(wrapper.text()).not.toContain('进行中')
    wrapper.unmount()
  })

  it('shows running without evidence as executing, not a fabricated stage', () => {
    const wrapper = mountPipeline('running')
    expect(wrapper.text()).toContain('Agent 正在执行')
    expect(wrapper.text()).toContain('未将任何节点标记为正在执行')
    expect(wrapper.find('[data-state="active"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('uses a real running tool call to mark tool execution active', () => {
    const wrapper = mountPipeline('running', {
      steps: [step()],
      calls: [call()],
    })
    expect(wrapper.get('[data-stage="tool"]').attributes('data-state')).toBe('active')
    expect(wrapper.get('[data-stage="plan"]').attributes('data-state')).toBe('completed')
    expect(wrapper.find('[data-execution-state]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows waiting approval with a waiting tool stage', () => {
    const wrapper = mountPipeline('waiting_approval')
    expect(wrapper.text()).toContain('等待人工审批')
    expect(wrapper.text()).toContain('可在任务详情或审批中心处理')
    expect(wrapper.text()).not.toContain('后续批次提供')
    expect(wrapper.get('[data-stage="tool"]').attributes('data-state')).toBe('waiting')
    expect(wrapper.find('[data-state="active"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows completed as complete without an active node', () => {
    const wrapper = mountPipeline('completed', {
      steps: [step({ status: 'completed' })],
      calls: [call({ status: 'completed' })],
    })
    expect(wrapper.text()).toContain('执行完成')
    expect(wrapper.get('[data-stage="result"]').attributes('data-state')).toBe('completed')
    expect(wrapper.find('[data-state="active"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('shows failed and cancelled terminal states independently', () => {
    const failed = mountPipeline('failed', {
      steps: [step({ status: 'failed' })],
      calls: [call({ status: 'failed' })],
    })
    expect(failed.text()).toContain('执行失败')
    expect(failed.get('[data-stage="tool"]').attributes('data-state')).toBe('failed')
    expect(failed.get('[data-stage="result"]').attributes('data-state')).not.toBe('completed')
    failed.unmount()

    const cancelled = mountPipeline('cancelled')
    expect(cancelled.text()).toContain('已取消')
    expect(cancelled.get('[data-stage="result"]').attributes('data-state')).toBe('cancelled')
    expect(cancelled.find('[data-state="active"]').exists()).toBe(false)
    cancelled.unmount()
  })

  it('keeps a long objective inside the existing clamped layout', () => {
    const wrapper = mountPipeline('pending', { objective: '长任务目标'.repeat(80) })
    const objective = wrapper.get('p.line-clamp-2')
    expect(objective.attributes('title')).toContain('长任务目标')
    expect(objective.classes()).toContain('line-clamp-2')
    wrapper.unmount()
  })
})
