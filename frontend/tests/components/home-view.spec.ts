import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { PageData, TaskListItem } from '@/types/api'

vi.mock('@/api/tasks', () => ({
  taskApi: {
    list: vi.fn(),
    get: vi.fn(),
    create: vi.fn(),
    cancel: vi.fn(),
  },
}))
vi.mock('@/api/approvals', () => ({
  approvalApi: {
    list: vi.fn(),
    get: vi.fn(),
    decide: vi.fn(),
  },
}))
vi.mock('@/api/runs', () => ({
  runApi: {
    listForTask: vi.fn(),
    get: vi.fn(),
    listSteps: vi.fn(),
    listToolCalls: vi.fn(),
    listToolResults: vi.fn(),
  },
}))
vi.mock('@/api/health', () => ({
  healthApi: { ready: vi.fn() },
}))

import { taskApi } from '@/api/tasks'
import { approvalApi } from '@/api/approvals'
import { runApi } from '@/api/runs'
import { healthApi } from '@/api/health'
import HomeView from '@/views/HomeView.vue'

const runningTask: TaskListItem = {
  id: 'task-1',
  objective: '整理本周 AI Agent 行业动态',
  status: 'running',
  total_tokens: 0,
  created_at: '2026-11-29T06:00:00Z',
  completed_at: null,
}

function page<T>(items: T[], total = items.length): PageData<T> {
  return { items, total, page: 1, page_size: items.length || 1, total_pages: 1 }
}

function setupApiMocks(): void {
  vi.mocked(taskApi.list).mockImplementation((status, _page, pageSize) => {
    if (pageSize === 6) {
      return Promise.resolve(page([runningTask], 8))
    }
    const totals: Record<string, number> = {
      all: 8,
      running: 2,
      pending: 1,
      waiting_approval: 1,
      completed: 4,
    }
    return Promise.resolve(page<TaskListItem>([], totals[status ?? 'all'] ?? 0))
  })
  vi.mocked(approvalApi.list).mockResolvedValue(page([], 2))
  vi.mocked(runApi.listForTask).mockResolvedValue(
    page([
      {
        id: 'run-1',
        run_number: 1,
        status: 'running',
        retry_count: 0,
        replan_count: 0,
        started_at: '2026-11-29T06:00:01Z',
        completed_at: null,
      },
    ]),
  )
  vi.mocked(runApi.get).mockResolvedValue({
    id: 'run-1',
    task_id: 'task-1',
    run_number: 1,
    status: 'running',
    retry_count: 0,
    replan_count: 0,
    started_at: '2026-11-29T06:00:01Z',
    completed_at: null,
    token_usage: { prompt_tokens: 820, completion_tokens: 410, total_tokens: 1230 },
  })
  vi.mocked(runApi.listSteps).mockResolvedValue(page([]))
  vi.mocked(runApi.listToolCalls).mockResolvedValue(page([]))
  vi.mocked(healthApi.ready).mockResolvedValue({
    status: 'ready',
    checks: { postgres: 'ok', redis: 'ok', checkpoint: 'ok' },
    checked_at: Date.now(),
  })
}

async function mountHome() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(HomeView, {
    global: {
      plugins: [pinia],
      stubs: { RouterLink: true },
    },
  })
  await flushPromises()
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setupApiMocks()
})

describe('HomeView', () => {
  it('renders KPI values from separate real API totals', async () => {
    const wrapper = await mountHome()
    expect(taskApi.list).toHaveBeenCalledWith(undefined, 1, 1)
    expect(taskApi.list).toHaveBeenCalledWith('running', 1, 1)
    expect(taskApi.list).toHaveBeenCalledWith('pending', 1, 1)
    expect(taskApi.list).toHaveBeenCalledWith('waiting_approval', 1, 1)
    expect(taskApi.list).toHaveBeenCalledWith('completed', 1, 1)
    expect(approvalApi.list).toHaveBeenCalledWith('pending', 1, 1)

    const text = wrapper.text()
    expect(text).toContain('任务工作台')
    expect(text).toContain('全部任务')
    expect(text).toContain('未完成任务')
    expect(text).not.toContain('活跃任务')
    expect(text).toContain('待审批')
    expect(text).toContain('已完成')
    expect(text).toContain('整理本周 AI Agent 行业动态')
    expect(text).toContain('本次运行 1,230 Token')
    expect(text).toContain('执行流程')
    expect(text).toContain('Agent Runtime')
    expect(text).toContain('未提供')
    expect(wrapper.find('[aria-label="关于执行流程的说明"]').exists()).toBe(true)
    expect(wrapper.get('[data-kpi="全部任务"]').attributes('data-value')).toBe('8')
    expect(wrapper.get('[data-kpi="未完成任务"]').attributes('data-value')).toBe('4')
    expect(wrapper.get('[data-kpi="待审批"]').attributes('data-value')).toBe('2')
    expect(wrapper.get('[data-kpi="已完成"]').attributes('data-value')).toBe('4')
    wrapper.unmount()
  })

  it('uses Chinese labels and no Element Plus components', async () => {
    const wrapper = await mountHome()
    expect(wrapper.find('.el-card').exists()).toBe(false)
    expect(wrapper.find('.el-button').exists()).toBe(false)
    expect(wrapper.text()).toContain('新建任务')
    expect(wrapper.text()).toContain('系统状态')
    expect(wrapper.text()).toContain('Agent Runtime')
    expect(wrapper.text()).toContain('未提供')
    expect(wrapper.text()).toContain('当前版本能力边界')
    wrapper.unmount()
  })

  it('collapses the metric definitions by default and exposes them on demand', async () => {
    const wrapper = await mountHome()
    const details = wrapper.find('details')
    expect(details.exists()).toBe(true)
    expect(details.attributes('open')).toBeUndefined()
    expect(details.find('summary').text()).toContain('指标口径说明')
    expect(details.text()).toContain('待审批：审批请求计数')
    expect(details.text()).toContain('Token：Task.total_tokens')
    wrapper.unmount()
  })

  it('does not fabricate token totals when run usage is unavailable', async () => {
    vi.mocked(runApi.get).mockResolvedValue({
      id: 'run-1',
      task_id: 'task-1',
      run_number: 1,
      status: 'running',
      retry_count: 0,
      replan_count: 0,
      started_at: '2026-11-29T06:00:01Z',
      completed_at: null,
      token_usage: null,
    })
    const wrapper = await mountHome()
    expect(wrapper.text()).toContain('Token 用量暂无数据')
    expect(wrapper.text()).not.toContain('本次运行 0 Token')
    wrapper.unmount()
  })

  it('shows pending tasks as waiting for dispatch, never as an active stage', async () => {
    const pendingTask: TaskListItem = { ...runningTask, status: 'pending' }
    vi.mocked(taskApi.list).mockImplementation((status, _page, pageSize) => {
      if (pageSize === 6) {
        return Promise.resolve(page([pendingTask], 1))
      }
      return Promise.resolve(page<TaskListItem>([], status === 'pending' ? 1 : 0))
    })
    vi.mocked(approvalApi.list).mockResolvedValue(page([], 0))
    vi.mocked(runApi.listForTask).mockResolvedValue(
      page([
        {
          id: 'run-1',
          run_number: 1,
          status: 'pending',
          retry_count: 0,
          replan_count: 0,
          started_at: null,
          completed_at: null,
        },
      ]),
    )
    vi.mocked(runApi.get).mockResolvedValue({
      id: 'run-1',
      task_id: 'task-1',
      run_number: 1,
      status: 'pending',
      retry_count: 0,
      replan_count: 0,
      started_at: null,
      completed_at: null,
      token_usage: null,
    })

    const wrapper = await mountHome()
    expect(wrapper.text()).toContain('等待调度')
    expect(wrapper.text()).toContain('Agent 尚未开始执行')
    expect(wrapper.find('[data-state="active"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('进行中')
    wrapper.unmount()
  })

  it('shows unknown rather than zero when a required KPI total fails', async () => {
    vi.mocked(taskApi.list).mockImplementation((status, _page, pageSize) => {
      if (pageSize === 6) {
        return Promise.resolve(page([runningTask], 8))
      }
      if (status === 'running') {
        return Promise.reject(new Error('running total unavailable'))
      }
      const totals: Record<string, number> = {
        all: 8,
        pending: 1,
        waiting_approval: 1,
        completed: 4,
      }
      return Promise.resolve(page<TaskListItem>([], totals[status ?? 'all'] ?? 0))
    })
    const wrapper = await mountHome()
    const unfinished = wrapper.get('[data-kpi="未完成任务"]')
    expect(unfinished.attributes('data-value')).toBe('unknown')
    expect(unfinished.text()).toContain('—')
    expect(unfinished.text()).not.toContain('0')
    wrapper.unmount()
  })
})
