import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { AxiosError } from 'axios'
import { createPinia, setActivePinia } from 'pinia'
import type {
  ExecutionStep,
  PageData,
  RunDetail,
  RunListItem,
  TaskDetail,
  ToolCall,
  ToolResult,
} from '@/types/api'

const poller = vi.hoisted(() => ({ start: vi.fn(), stop: vi.fn() }))

vi.mock('@/lib/poller', () => ({
  createVisibilityPoller: () => ({
    start: poller.start,
    stop: poller.stop,
    isRunning: () => false,
  }),
}))

vi.mock('@/api/tasks', () => ({
  taskApi: {
    get: vi.fn(),
    cancel: vi.fn(),
    list: vi.fn(),
    create: vi.fn(),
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

vi.mock('@/api/approvals', () => ({
  approvalApi: {
    list: vi.fn(),
    get: vi.fn(),
    decide: vi.fn(),
  },
}))

vi.mock('@/lib/sse/transport', () => {
  class SseAbortError extends Error {}
  class SseHttpError extends Error {
    status = 0
  }
  return {
    SseAbortError,
    SseHttpError,
    consumeSseStream: vi.fn(
      (options: { signal: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          options.signal.addEventListener('abort', () => reject(new SseAbortError()))
        }),
    ),
  }
})

import { taskApi } from '@/api/tasks'
import { runApi } from '@/api/runs'
import { approvalApi } from '@/api/approvals'
import TaskDetailView from '@/views/TaskDetailView.vue'

const task: TaskDetail = {
  id: 'task-1',
  objective: '计算 (128 * 36) + 579，并给出最终结果',
  status: 'completed',
  final_answer: '# 最终结果\n\n值为 5187。',
  total_tokens: 0,
  total_cost: null,
  cost_status: 'unknown',
  created_at: '2026-11-29T06:00:00Z',
  started_at: '2026-11-29T06:00:01Z',
  completed_at: '2026-11-29T06:01:00Z',
}

const run1: RunListItem = {
  id: 'run-1',
  run_number: 1,
  status: 'failed',
  retry_count: 1,
  replan_count: 1,
  started_at: '2026-11-29T05:00:00Z',
  completed_at: '2026-11-29T05:01:00Z',
}

const run2: RunListItem = {
  id: 'run-2',
  run_number: 2,
  status: 'completed',
  retry_count: 0,
  replan_count: 0,
  started_at: '2026-11-29T06:00:01Z',
  completed_at: '2026-11-29T06:01:00Z',
}

const step: ExecutionStep = {
  id: 'step-1',
  logical_id: 'calc',
  plan_version: 1,
  step_index: 0,
  step_type: 'tool',
  name: '计算表达式',
  description: '调用计算器',
  status: 'completed',
  attempt_count: 1,
  error_message: null,
  started_at: '2026-11-29T06:00:02Z',
  completed_at: '2026-11-29T06:00:03Z',
}

const call: ToolCall = {
  id: 'call-1',
  tool_name: 'calculator',
  tool_version: '1.0.0',
  logical_call_id: 'logical-call-1',
  status: 'completed',
  risk_level: 'low',
  requires_approval: false,
  retry_count: 0,
  input: { expression: '(128 * 36) + 579' },
  started_at: '2026-11-29T06:00:02Z',
  completed_at: '2026-11-29T06:00:03Z',
}

const result: ToolResult = {
  id: 'result-1',
  tool_call_id: 'call-1',
  attempt_number: 1,
  outcome: 'succeeded',
  output: { expression: '(128 * 36) + 579', value: 5187, value_type: 'int', display: '5187' },
  error_type: null,
  error_message: null,
  execution_time_ms: 3,
  created_at: '2026-11-29T06:00:03Z',
}

function page<T>(items: T[], total = items.length): PageData<T> {
  return { items, total, page: 1, page_size: 100, total_pages: 1 }
}

function runDetail(item: RunListItem, taskId = 'task-1'): RunDetail {
  return {
    ...item,
    task_id: taskId,
    token_usage: { prompt_tokens: 120, completion_tokens: 30, total_tokens: 150 },
  }
}

function httpError(status: number, code: number): AxiosError {
  const error = new AxiosError('request failed')
  error.response = {
    status,
    statusText: '',
    headers: {},
    config: { headers: {} },
    data: { code, message: 'request failed' },
  } as never
  return error
}

function installHappyPath(): void {
  vi.mocked(taskApi.get).mockResolvedValue(task)
  vi.mocked(runApi.listForTask).mockResolvedValue(page([run1, run2]))
  vi.mocked(runApi.get).mockImplementation(async (id: string) =>
    id === 'run-2' ? runDetail(run2) : runDetail(run1),
  )
  vi.mocked(runApi.listSteps).mockResolvedValue(page([step]))
  vi.mocked(runApi.listToolCalls).mockResolvedValue(page([call]))
  vi.mocked(runApi.listToolResults).mockResolvedValue(page([result]))
  vi.mocked(approvalApi.list).mockResolvedValue(page([]))
}

function installFailedPath(
  options: {
    stepError?: string | null
    resultError?: string | null
  } = {},
): void {
  const failedRun: RunListItem = { ...run2, status: 'failed' }
  vi.mocked(taskApi.get).mockResolvedValue({
    ...task,
    status: 'failed',
    final_answer: null,
  })
  vi.mocked(runApi.listForTask).mockResolvedValue(page([run1, failedRun]))
  vi.mocked(runApi.get).mockResolvedValue(runDetail(failedRun))
  vi.mocked(runApi.listSteps).mockResolvedValue(
    page([
      {
        ...step,
        status: options.stepError ? 'failed' : 'completed',
        error_message: options.stepError ?? null,
      },
    ]),
  )
  vi.mocked(runApi.listToolCalls).mockResolvedValue(page([call]))
  vi.mocked(runApi.listToolResults).mockResolvedValue(
    page([
      {
        ...result,
        outcome: options.resultError ? 'failed' : 'succeeded',
        error_message: options.resultError ?? null,
      },
    ]),
  )
}

async function mountDetail(path = '/tasks/task-1') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tasks', name: 'tasks', component: { template: '<div>任务列表</div>' } },
      { path: '/tasks/:taskId', name: 'task-detail', component: TaskDetailView },
      { path: '/tasks/:taskId/runs/:runId', name: 'task-run', component: TaskDetailView },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(TaskDetailView, {
    global: {
      plugins: [pinia, router],
      stubs: { RouterLink: true },
    },
  })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  vi.mocked(taskApi.get).mockReset()
  vi.mocked(taskApi.cancel).mockReset()
  vi.mocked(runApi.listForTask).mockReset()
  vi.mocked(runApi.get).mockReset()
  vi.mocked(runApi.listSteps).mockReset()
  vi.mocked(runApi.listToolCalls).mockReset()
  vi.mocked(runApi.listToolResults).mockReset()
  vi.mocked(approvalApi.list).mockReset()
  vi.mocked(approvalApi.get).mockReset()
  vi.mocked(approvalApi.decide).mockReset()
  vi.mocked(approvalApi.list).mockResolvedValue(page([]))
  poller.start.mockReset()
  poller.stop.mockReset()
})

describe('TaskDetailView', () => {
  it('renders the task, latest run, execution steps, tool IO, tokens and final answer', async () => {
    installHappyPath()
    const { wrapper } = await mountDetail()
    expect(wrapper.find('[data-task-detail]').exists()).toBe(true)
    expect(wrapper.get('[data-task-objective]').text()).toContain('128 * 36')
    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('运行 #2')
    expect(wrapper.text()).toContain('计算表达式')
    expect(wrapper.text()).toContain('calculator')
    expect(wrapper.text()).toContain('5187')
    expect(wrapper.text()).toContain('120')
    expect(wrapper.text()).toContain('150')
    expect(wrapper.text()).toContain('最终结果')
    // Task.total_tokens is not a reliable metric and must not be displayed as a task total.
    expect(wrapper.text()).not.toContain('任务总 Token')
    // Terminal tasks are authoritative history: no automatic polling or stream.
    expect(poller.start).not.toHaveBeenCalled()
    expect(poller.stop).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps the desktop side column sticky without changing the mobile flow', async () => {
    installHappyPath()
    const { wrapper } = await mountDetail()
    const left = wrapper.get('[data-detail-left]')
    expect(left.classes()).toContain('xl:sticky')
    expect(left.classes()).toContain('xl:self-start')
    wrapper.unmount()
  })

  it('orders mobile content with the final answer before execution evidence', async () => {
    installHappyPath()
    const { wrapper } = await mountDetail()
    const layout = wrapper.get('[data-detail-layout]')
    expect(layout.classes()).toContain('xl:grid-cols-[minmax(0,35fr)_minmax(0,65fr)]')
    expect(layout.classes()).toContain('grid-cols-1')
    const left = wrapper.get('[data-detail-left]')
    expect(left.classes()).toContain('contents')
    expect(left.classes()).toContain('xl:block')
    expect(wrapper.get('[data-task-info]').classes()).toContain('order-1')
    expect(wrapper.get('[data-final-answer-card]').classes()).toContain('order-2')
    expect(wrapper.get('[data-sse-status]').classes()).toContain('order-3')
    expect(wrapper.get('[data-execution-steps]').classes()).toContain('order-6')
    expect(wrapper.get('[data-tool-calls-panel]').classes()).toContain('order-7')
    wrapper.unmount()
  })

  it('summarizes the first confirmed failed step for a failed task', async () => {
    installFailedPath({ stepError: '工具执行超时' })
    const { wrapper } = await mountDetail()
    const summary = wrapper.get('[data-failure-summary]')
    expect(summary.text()).toContain('任务执行失败')
    expect(summary.text()).toContain('执行步骤 · 计算表达式')
    expect(summary.text()).toContain('工具执行超时')
    expect(summary.text()).toContain('定位到执行步骤')
    wrapper.unmount()
  })

  it('falls back to a persisted tool result error when steps have none', async () => {
    installFailedPath({ resultError: '工具参数校验失败' })
    const { wrapper } = await mountDetail()
    const summary = wrapper.get('[data-failure-summary]')
    expect(summary.text()).toContain('工具结果 · calculator（第 1 次尝试）')
    expect(summary.text()).toContain('工具参数校验失败')
    wrapper.unmount()
  })

  it('shows a neutral note when a failed task has no confirmable error', async () => {
    installFailedPath()
    const { wrapper } = await mountDetail()
    const summary = wrapper.get('[data-failure-summary]')
    expect(summary.text()).toContain('后端未返回可确认的失败原因')
    expect(summary.find('[data-failure-message]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('collapses a long failure reason behind an expandable block', async () => {
    installFailedPath({ stepError: `失败原因-${'详细信息'.repeat(60)}` })
    const { wrapper } = await mountDetail()
    const summary = wrapper.get('[data-failure-summary]')
    expect(summary.find('details[data-failure-message]').exists()).toBe(true)
    expect(summary.text()).toContain('展开完整失败原因')
    wrapper.unmount()
  })

  it('does not treat a single failed step as a failed task', async () => {
    installHappyPath()
    vi.mocked(runApi.listSteps).mockResolvedValue(
      page([{ ...step, status: 'failed', error_message: '局部步骤失败' }]),
    )
    const { wrapper } = await mountDetail()
    expect(wrapper.find('[data-failure-summary]').exists()).toBe(false)
    expect(wrapper.text()).toContain('已完成')
    wrapper.unmount()
  })

  it('starts bounded polling for an active task and stops on unmount', async () => {
    installHappyPath()
    vi.mocked(taskApi.get).mockResolvedValue({
      ...task,
      status: 'running',
      final_answer: null,
      completed_at: null,
    })
    const { wrapper } = await mountDetail()
    expect(poller.start).toHaveBeenCalled()
    wrapper.unmount()
    expect(poller.stop).toHaveBeenCalled()
  })

  it('selects a historical run and preserves it in the URL', async () => {
    installHappyPath()
    const { wrapper, router } = await mountDetail()
    const oldRun = wrapper.find('[data-run-id="run-1"]')
    await oldRun.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('task-run')
    expect(router.currentRoute.value.params.runId).toBe('run-1')
    expect(wrapper.find('[data-run-id="run-1"]').attributes('data-selected')).toBe('true')
    expect(runApi.get).toHaveBeenLastCalledWith('run-1', expect.any(AbortSignal))
  })

  it('shows a safe not-found state for a missing or illegal task id', async () => {
    vi.mocked(taskApi.get).mockRejectedValue(httpError(404, 40401))
    const { wrapper } = await mountDetail('/tasks/missing')
    expect(wrapper.text()).toContain('任务不存在或无权访问')
    expect(wrapper.text()).toContain('返回任务列表')
  })

  it('shows a retryable error, not an empty page, when the task request fails', async () => {
    vi.mocked(taskApi.get).mockRejectedValue(httpError(500, 50001))
    const { wrapper } = await mountDetail()
    expect(wrapper.text()).toContain('任务详情加载失败')
    expect(wrapper.text()).toContain('重试')
  })

  it('shows waiting approval without inventing approval records', async () => {
    installHappyPath()
    vi.mocked(taskApi.get).mockResolvedValue({
      ...task,
      status: 'waiting_approval',
      final_answer: null,
      completed_at: null,
    })
    const { wrapper } = await mountDetail()
    expect(wrapper.text()).toContain('等待人工审批')
    expect(wrapper.text()).toContain('公开审批列表不支持按任务过滤')
    expect(wrapper.text()).toContain('任务尚未进入终态')
  })

  it('renders a long objective without truncating the source text', async () => {
    installHappyPath()
    const longObjective = `长任务目标-${'内容'.repeat(400)}`
    vi.mocked(taskApi.get).mockResolvedValue({ ...task, objective: longObjective })
    const { wrapper } = await mountDetail()
    expect(wrapper.get('[data-task-objective]').text()).toBe(longObjective)
    expect(wrapper.get('[data-task-objective]').classes()).toContain('break-words')
  })

  it('opens the cancellation dialog and does not silently cancel', async () => {
    installHappyPath()
    vi.mocked(taskApi.get).mockResolvedValue({
      ...task,
      status: 'running',
      final_answer: null,
      completed_at: null,
    })
    const { wrapper } = await mountDetail()
    const cancelButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === '取消任务')
    expect(cancelButton).toBeTruthy()
    await cancelButton!.trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('外部工具副作用不会被回滚')
    expect(taskApi.cancel).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
