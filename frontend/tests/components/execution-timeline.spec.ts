import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ExecutionTimeline from '@/components/app/ExecutionTimeline.vue'
import type { ExecutionStep, RunDetail } from '@/types/api'

function step(id: string, overrides: Partial<ExecutionStep> = {}): ExecutionStep {
  return {
    id,
    logical_id: `logical-${id}`,
    plan_version: 1,
    step_index: 0,
    step_type: 'tool',
    name: `步骤 ${id}`,
    description: '执行步骤说明',
    status: 'completed',
    attempt_count: 1,
    error_message: null,
    started_at: '2026-11-29T06:00:00Z',
    completed_at: '2026-11-29T06:00:10Z',
    ...overrides,
  }
}

const run: RunDetail = {
  id: 'run-1',
  task_id: 'task-1',
  run_number: 2,
  status: 'completed',
  retry_count: 1,
  replan_count: 1,
  started_at: '2026-11-29T06:00:00Z',
  completed_at: '2026-11-29T06:10:00Z',
  token_usage: null,
}

function mountTimeline(steps: ExecutionStep[]) {
  return mount(ExecutionTimeline, {
    props: { steps, total: steps.length, run },
  })
}

describe('ExecutionTimeline', () => {
  it('groups steps by plan_version and expands the latest version first', () => {
    const wrapper = mountTimeline([
      step('old', { plan_version: 1 }),
      step('new', { plan_version: 2 }),
    ])
    const groups = wrapper.findAll('[data-plan-version]')
    expect(groups.map((group) => group.attributes('data-plan-version'))).toEqual(['2', '1'])
    expect(wrapper.find('[data-plan-version="2"] [data-step-id="new"]').exists()).toBe(true)
    expect(wrapper.find('[data-plan-version="1"] [data-step-id="old"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('最新版本')
    expect(wrapper.text()).toContain('重规划 1 次')
  })

  it('keeps historical plan versions available and expandable', async () => {
    const wrapper = mountTimeline([
      step('old', { plan_version: 1 }),
      step('new', { plan_version: 2 }),
    ])
    await wrapper.find('[data-plan-version="1"] button').trigger('click')
    expect(wrapper.find('[data-plan-version="1"] [data-step-id="old"]').exists()).toBe(true)
  })

  it('renders failed steps with a public error message and attempt count', () => {
    const wrapper = mountTimeline([
      step('failed', {
        status: 'failed',
        attempt_count: 3,
        error_message: '工具执行超时',
        completed_at: null,
      }),
    ])
    expect(wrapper.find('[data-step-status="failed"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('执行失败')
    expect(wrapper.text()).toContain('尝试 3 次')
    expect(wrapper.text()).toContain('工具执行超时')
    expect(wrapper.text()).toContain('—')
  })

  it('shows an honest empty state without inventing steps', () => {
    const wrapper = mountTimeline([])
    expect(wrapper.text()).toContain('本次运行暂无执行步骤')
    expect(wrapper.text()).toContain('不等同于执行失败')
  })

  it('highlights a running step and expands the plan that contains it', () => {
    const wrapper = mountTimeline([
      step('done', { plan_version: 2 }),
      step('running', { plan_version: 1, status: 'running', completed_at: null }),
    ])
    expect(wrapper.find('[data-step-id="running"]').classes()).toContain('bg-info/5')
    expect(wrapper.find('[data-plan-version="1"] [data-step-id="running"]').exists()).toBe(true)
  })

  it('keeps a user-collapsed plan collapsed when new steps arrive', async () => {
    const wrapper = mountTimeline([
      step('new', { plan_version: 2 }),
      step('old', { plan_version: 1 }),
    ])
    await wrapper.find('[data-plan-version="2"] button').trigger('click')
    expect(wrapper.find('[data-step-id="new"]').exists()).toBe(false)

    await wrapper.setProps({
      steps: [
        step('new', { plan_version: 2 }),
        step('new-2', { plan_version: 2, step_index: 1 }),
        step('old', { plan_version: 1 }),
      ],
    })
    expect(wrapper.find('[data-step-id="new"]').exists()).toBe(false)
    expect(wrapper.find('[data-plan-version="2"]').text()).toContain('展开')
  })

  it('expands and locates a historical step only on explicit request', async () => {
    const wrapper = mount(ExecutionTimeline, {
      props: {
        steps: [
          step('failed', {
            plan_version: 1,
            status: 'failed',
            error_message: '工具执行超时',
          }),
          step('latest', { plan_version: 2 }),
        ],
        total: 2,
        run,
        focusStepId: 'failed',
        focusRequest: 0,
      },
    })
    expect(wrapper.find('[data-plan-version="1"] [data-step-id="failed"]').exists()).toBe(false)

    await wrapper.setProps({ focusRequest: 1 })
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-plan-version="1"] [data-step-id="failed"]').exists()).toBe(true)
  })

  it('shows a retryable error instead of an empty state', () => {
    const wrapper = mount(ExecutionTimeline, {
      props: { steps: [], total: 0, run, error: '执行步骤加载失败：服务内部错误' },
    })
    expect(wrapper.text()).toContain('执行步骤加载失败')
    expect(wrapper.text()).toContain('重试')
    expect(wrapper.text()).not.toContain('本次运行暂无执行步骤')
  })
})
