import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type {
  ApprovalListItem,
  PageData,
  RunDetail,
  RunListItem,
  TaskListItem,
  ToolCall,
} from '@/types/api'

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

import { taskApi } from '@/api/tasks'
import { approvalApi } from '@/api/approvals'
import { runApi } from '@/api/runs'
import { useAuthStore } from '@/stores/auth'
import { useDashboardStore } from '@/stores/dashboard'

const runningTask: TaskListItem = {
  id: 'task-1',
  objective: '整理行业动态',
  status: 'running',
  total_tokens: 0,
  created_at: '2026-01-01T00:00:00Z',
  completed_at: null,
}

function page<T>(items: T[], total = items.length): PageData<T> {
  return { items, total, page: 1, page_size: items.length || 1, total_pages: 1 }
}

const approval: ApprovalListItem = {
  id: 'approval-1',
  task_id: 'task-1',
  title: '写入文件',
  description: null,
  risk_level: 'high',
  request_data: {},
  status: 'pending',
  expires_at: '2026-01-01T01:00:00Z',
  created_at: '2026-01-01T00:00:00Z',
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(taskApi.list).mockReset()
  vi.mocked(approvalApi.list).mockReset()
  vi.mocked(runApi.listForTask).mockReset()
  vi.mocked(runApi.get).mockReset()
  vi.mocked(runApi.listSteps).mockReset()
  vi.mocked(runApi.listToolCalls).mockReset()
})

function mockTaskTotals(totals: Record<string, number>): void {
  vi.mocked(taskApi.list).mockImplementation((status, _pageNumber, pageSize) => {
    if (pageSize === 6) {
      return Promise.resolve(page([runningTask], 4))
    }
    const key = status ?? 'all'
    return Promise.resolve(page<TaskListItem>([], totals[key] ?? 0))
  })
}

describe('dashboard store', () => {
  it('aggregates status totals without inventing token metrics', async () => {
    mockTaskTotals({ all: 8, running: 2, pending: 1, waiting_approval: 1, completed: 3 })
    vi.mocked(approvalApi.list).mockResolvedValue(page([approval], 2))
    vi.mocked(runApi.listForTask).mockResolvedValue(
      page([
        {
          id: 'run-1',
          run_number: 1,
          status: 'running',
          retry_count: 0,
          replan_count: 0,
          started_at: '2026-01-01T00:00:01Z',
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
      started_at: '2026-01-01T00:00:01Z',
      completed_at: null,
      token_usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
    })
    vi.mocked(runApi.listSteps).mockResolvedValue(page([]))
    vi.mocked(runApi.listToolCalls).mockResolvedValue(page([]))

    const store = useDashboardStore()
    await store.refresh()

    expect(store.summary).toEqual({
      total: 8,
      unfinished: 4,
      pendingApprovals: 2,
      completed: 3,
    })
    // unfinished = pending + running + waiting_approval; no status is counted twice.
    expect(store.summary.unfinished).toBe(1 + 2 + 1)
    expect(store.recentTasks).toEqual([runningTask])
    expect(store.focusTask?.id).toBe('task-1')
    expect(store.focusRun?.token_usage?.total_tokens).toBe(15)
    expect(store.error).toBeNull()
    expect(store.initialized).toBe(true)
  })

  it('keeps partial data and shows unknown instead of zero when a status total fails', async () => {
    vi.mocked(taskApi.list).mockImplementation((status, _pageNumber, pageSize) => {
      if (pageSize === 6) {
        return Promise.resolve(page([runningTask]))
      }
      if (status === 'waiting_approval') {
        return Promise.reject(new Error('waiting unavailable'))
      }
      const totals: Record<string, number> = { all: 8, running: 2, pending: 1, completed: 3 }
      return Promise.resolve(page<TaskListItem>([], totals[status ?? 'all'] ?? 0))
    })
    vi.mocked(approvalApi.list).mockResolvedValue(page([], 0))
    vi.mocked(runApi.listForTask).mockResolvedValue(page([]))

    const store = useDashboardStore()
    await store.refresh()

    expect(store.summary.total).toBe(8)
    expect(store.summary.unfinished).toBeNull()
    expect(store.partial).toBe(true)
    expect(store.error).toBeNull()
    expect(store.recentTasks).toHaveLength(1)
  })

  it('reports a dashboard error when most metric endpoints fail', async () => {
    vi.mocked(taskApi.list).mockRejectedValue(new Error('offline'))
    vi.mocked(approvalApi.list).mockRejectedValue(new Error('offline'))

    const store = useDashboardStore()
    await store.refresh()

    expect(store.error).toBe('工作台数据暂时无法完整加载。')
    expect(store.summary.total).toBeNull()
    expect(store.summary.unfinished).toBeNull()
    expect(store.summary.pendingApprovals).toBeNull()
    expect(store.partial).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('surfaces tool-call request failure instead of pretending there are no calls', async () => {
    mockTaskTotals({ all: 1, running: 1, pending: 0, waiting_approval: 0, completed: 0 })
    vi.mocked(approvalApi.list).mockResolvedValue(page([], 0))
    vi.mocked(runApi.listForTask).mockResolvedValue(
      page([
        {
          id: 'run-1',
          run_number: 1,
          status: 'running',
          retry_count: 0,
          replan_count: 0,
          started_at: '2026-01-01T00:00:01Z',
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
      started_at: '2026-01-01T00:00:01Z',
      completed_at: null,
      token_usage: null,
    })
    vi.mocked(runApi.listSteps).mockResolvedValue(page([]))
    vi.mocked(runApi.listToolCalls).mockRejectedValue(new Error('tool calls unavailable'))

    const store = useDashboardStore()
    await store.refresh()

    expect(store.focusToolCallsError).toBe('工具调用加载失败，请稍后重试。')
    expect(store.focusToolCalls).toEqual([])
  })

  it('does not clear the focused run while a polling refresh is in flight', async () => {
    mockTaskTotals({ all: 1, running: 1, pending: 0, waiting_approval: 0, completed: 0 })
    vi.mocked(approvalApi.list).mockResolvedValue(page([], 0))
    const runItem = {
      id: 'run-1',
      run_number: 1,
      status: 'running' as const,
      retry_count: 0,
      replan_count: 0,
      started_at: '2026-01-01T00:00:01Z',
      completed_at: null,
    }
    vi.mocked(runApi.listForTask).mockResolvedValue(page([runItem]))
    vi.mocked(runApi.get).mockResolvedValue({
      ...runItem,
      task_id: 'task-1',
      token_usage: null,
    })
    const call: ToolCall = {
      id: 'call-1',
      tool_name: 'calculator',
      tool_version: null,
      logical_call_id: 'logical-1',
      status: 'running',
      risk_level: 'low',
      requires_approval: false,
      retry_count: 0,
      input: {},
      started_at: null,
      completed_at: null,
    }
    vi.mocked(runApi.listSteps).mockResolvedValue(page([]))
    vi.mocked(runApi.listToolCalls).mockResolvedValue(page([call]))

    const store = useDashboardStore()
    await store.refresh()
    expect(store.focusRun?.id).toBe('run-1')
    expect(store.focusToolCalls).toEqual([call])

    let resolveRefresh!: () => void
    const blocked = new Promise<void>((resolve) => {
      resolveRefresh = resolve
    })
    vi.mocked(runApi.listForTask).mockImplementationOnce(async () => {
      await blocked
      return page([runItem])
    })

    const polling = store.refresh()
    await Promise.resolve()
    // The previous run and calls remain visible while the new request is pending.
    expect(store.focusRun?.id).toBe('run-1')
    expect(store.focusToolCalls).toEqual([call])

    resolveRefresh()
    await polling
    expect(store.focusRun?.id).toBe('run-1')
  })
})

describe('dashboard session isolation', () => {
  it('clears private dashboard data when the auth session changes', async () => {
    mockTaskTotals({ all: 5, running: 2, pending: 1, waiting_approval: 0, completed: 2 })
    vi.mocked(approvalApi.list).mockResolvedValue(page([approval], 1))
    const run: RunListItem = {
      id: 'run-1',
      run_number: 1,
      status: 'running',
      retry_count: 0,
      replan_count: 0,
      started_at: '2026-01-01T00:00:00Z',
      completed_at: null,
    }
    const runDetail: RunDetail = { ...run, task_id: 'task-1', token_usage: null }
    vi.mocked(runApi.listForTask).mockResolvedValue(page([run], 1))
    vi.mocked(runApi.get).mockResolvedValue(runDetail)
    vi.mocked(runApi.listSteps).mockResolvedValue(page([], 0))
    vi.mocked(runApi.listToolCalls).mockResolvedValue(page([], 0))

    const store = useDashboardStore()
    await store.refresh()
    expect(store.summary.total).toBe(5)
    expect(store.recentTasks).toHaveLength(1)

    useAuthStore().clear()
    await flushPromises()
    expect(store.summary.total).toBeNull()
    expect(store.recentTasks).toEqual([])
    expect(store.focusTask).toBeNull()
    expect(store.initialized).toBe(false)
  })
})
