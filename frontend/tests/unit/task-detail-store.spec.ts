import { beforeEach, describe, expect, it, vi } from 'vitest'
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

vi.mock('@/api/tasks', () => ({
  taskApi: {
    get: vi.fn(),
    cancel: vi.fn(),
    delete: vi.fn(),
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

import { taskApi } from '@/api/tasks'
import { runApi } from '@/api/runs'
import { useTaskDetailStore } from '@/stores/taskDetail'

const task: TaskDetail = {
  id: 'task-1',
  objective: '计算 (128 * 36) + 579',
  status: 'completed',
  final_answer: '{"value": 5187}',
  total_tokens: 0,
  total_cost: null,
  cost_status: 'unknown',
  created_at: '2026-11-29T06:00:00Z',
  started_at: '2026-11-29T06:00:01Z',
  completed_at: '2026-11-29T06:01:00Z',
}

function runItem(id: string, runNumber: number): RunListItem {
  return {
    id,
    run_number: runNumber,
    status: 'completed',
    retry_count: 0,
    replan_count: runNumber > 1 ? 1 : 0,
    started_at: '2026-11-29T06:00:01Z',
    completed_at: '2026-11-29T06:01:00Z',
  }
}

function runDetail(item: RunListItem, taskId = 'task-1'): RunDetail {
  return {
    ...item,
    task_id: taskId,
    token_usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
  }
}

function page<T>(items: T[], total = items.length, pageNumber = 1, totalPages = 1): PageData<T> {
  return {
    items,
    total,
    page: pageNumber,
    page_size: 100,
    total_pages: totalPages,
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

const step1: ExecutionStep = {
  id: 'step-1',
  logical_id: 'calc',
  plan_version: 1,
  step_index: 0,
  step_type: 'tool',
  name: '计算',
  description: '调用计算器',
  status: 'completed',
  attempt_count: 1,
  error_message: null,
  started_at: '2026-11-29T06:00:02Z',
  completed_at: '2026-11-29T06:00:03Z',
}

const step2: ExecutionStep = { ...step1, id: 'step-2', plan_version: 2, step_index: 0 }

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
  output: { value: 5187 },
  error_type: null,
  error_message: null,
  execution_time_ms: 3,
  created_at: '2026-11-29T06:00:03Z',
}

function installHappyPath(): void {
  vi.mocked(taskApi.get).mockResolvedValue(task)
  vi.mocked(runApi.listForTask).mockResolvedValue(page([runItem('run-1', 1), runItem('run-2', 2)]))
  vi.mocked(runApi.get).mockImplementation(async (id: string) =>
    id === 'run-2' ? runDetail(runItem('run-2', 2)) : runDetail(runItem('run-1', 1)),
  )
  vi.mocked(runApi.listSteps).mockResolvedValue(page([step1]))
  vi.mocked(runApi.listToolCalls).mockResolvedValue(page([call]))
  vi.mocked(runApi.listToolResults).mockResolvedValue(page([result]))
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(taskApi.get).mockReset()
  vi.mocked(taskApi.cancel).mockReset()
  vi.mocked(taskApi.delete).mockReset()
  vi.mocked(runApi.listForTask).mockReset()
  vi.mocked(runApi.get).mockReset()
  vi.mocked(runApi.listSteps).mockReset()
  vi.mocked(runApi.listToolCalls).mockReset()
  vi.mocked(runApi.listToolResults).mockReset()
})

describe('task detail store', () => {
  it('selects the latest run by run_number, not the first API item', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(store.task?.id).toBe('task-1')
    expect(store.selectedRunId).toBe('run-2')
    expect(runApi.get).toHaveBeenCalledWith('run-2', expect.any(AbortSignal))
    expect(store.steps).toHaveLength(1)
    expect(store.toolCalls).toHaveLength(1)
    expect(store.toolResults).toHaveLength(1)
  })

  it('loads every run page before choosing the latest run', async () => {
    installHappyPath()
    vi.mocked(runApi.listForTask).mockImplementation(async (_taskId, pageNumber) =>
      pageNumber === 1
        ? page([runItem('run-1', 1)], 2, 1, 2)
        : page([runItem('run-2', 2)], 2, 2, 2),
    )
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(runApi.listForTask).toHaveBeenCalledWith('task-1', 2, 100, expect.any(AbortSignal))
    expect(store.selectedRunId).toBe('run-2')
    expect(store.runs).toHaveLength(2)
  })

  it('honors an explicit historical run from the route', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1', 'run-1')
    expect(store.selectedRunId).toBe('run-1')
    expect(runApi.get).toHaveBeenCalledWith('run-1', expect.any(AbortSignal))
  })

  it('keeps a user-selected historical run across polling refreshes', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    await store.selectRun('run-1')
    expect(store.selectedRunId).toBe('run-1')
    await store.refresh()
    expect(store.selectedRunId).toBe('run-1')
    expect(runApi.get).toHaveBeenLastCalledWith('run-1', expect.any(AbortSignal))
  })

  it('rejects a run that belongs to another task', async () => {
    installHappyPath()
    vi.mocked(runApi.get).mockResolvedValue(runDetail(runItem('run-1', 1), 'other-task'))
    const store = useTaskDetailStore()
    await store.openTask('task-1', 'run-1')
    expect(store.run).toBeNull()
    expect(store.runError).toContain('不属于当前任务')
  })

  it('aborts the previous task request and ignores its late response', async () => {
    let resolveFirst: ((value: TaskDetail) => void) | undefined
    let firstSignal: AbortSignal | undefined
    installHappyPath()
    vi.mocked(taskApi.get)
      .mockImplementationOnce(
        (_id: string, signal?: AbortSignal) =>
          new Promise<TaskDetail>((resolve) => {
            firstSignal = signal
            resolveFirst = resolve
          }),
      )
      .mockResolvedValueOnce({ ...task, id: 'task-2', objective: '第二个任务' })

    const store = useTaskDetailStore()
    const first = store.openTask('task-1')
    await Promise.resolve()
    const second = store.openTask('task-2')
    expect(firstSignal?.aborted).toBe(true)
    await second
    expect(store.task?.id).toBe('task-2')
    resolveFirst?.(task)
    await first
    expect(store.task?.id).toBe('task-2')
  })

  it('releases the sync guard when a manual refresh supersedes an in-flight sync', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')

    let resolveTask!: (value: TaskDetail) => void
    const deferred = new Promise<TaskDetail>((resolve) => {
      resolveTask = resolve
    })
    vi.mocked(taskApi.get).mockReset()
    vi.mocked(taskApi.get)
      .mockImplementationOnce(() => deferred)
      .mockResolvedValue({ ...task, status: 'running', completed_at: null })

    const sync = store.syncLive()
    await Promise.resolve()
    expect(store.syncing).toBe(true)

    // refresh bumps the generation while the SSE-triggered sync is still pending.
    const refreshing = store.refresh()
    resolveTask(task)
    await Promise.all([sync, refreshing])

    // The stale sync must still release its single-flight flag; otherwise every
    // later SSE/REST sync would only queue forever.
    expect(store.syncing).toBe(false)
    const callsBefore = vi.mocked(taskApi.get).mock.calls.length
    await store.syncLive()
    expect(vi.mocked(taskApi.get).mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('appends more steps with explicit pagination state', async () => {
    installHappyPath()
    vi.mocked(runApi.listSteps).mockImplementation(async (_runId, _planVersion, pageNumber) =>
      pageNumber === 1 ? page([step1], 2, 1, 2) : page([step2], 2, 2, 2),
    )
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(store.stepsHasMore).toBe(true)
    await store.loadMoreSteps()
    expect(store.steps.map((item) => item.id)).toEqual(['step-1', 'step-2'])
    expect(store.stepsHasMore).toBe(false)
  })

  it('keeps tool calls visible when tool results fail to load', async () => {
    installHappyPath()
    vi.mocked(runApi.listToolResults).mockRejectedValue(httpError(500, 50001))
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(store.toolCalls).toHaveLength(1)
    expect(store.resultsError).toContain('工具结果加载失败')
  })

  it('reports a 404 task as not found instead of an empty page', async () => {
    vi.mocked(taskApi.get).mockRejectedValue(httpError(404, 40401))
    const store = useTaskDetailStore()
    await store.openTask('missing')
    expect(store.task).toBeNull()
    expect(store.taskNotFound).toBe(true)
    expect(store.taskError).toContain('资源不存在')
  })

  it('reports a 409 cancellation conflict without pretending success', async () => {
    installHappyPath()
    vi.mocked(taskApi.get).mockResolvedValue({ ...task, status: 'running', final_answer: null })
    vi.mocked(taskApi.cancel).mockRejectedValue(httpError(409, 40902))
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    const outcome = await store.cancelTask()
    expect(outcome.ok).toBe(false)
    expect(outcome.message).toContain('当前状态不允许此操作')
    // A failed cancel must re-read the authoritative task instead of leaving stale state.
    expect(taskApi.get).toHaveBeenCalledTimes(2)
    expect(store.task?.status).toBe('running')
  })

  it('adopts the authoritative terminal status when a cancel loses a race', async () => {
    installHappyPath()
    vi.mocked(taskApi.get)
      .mockResolvedValueOnce({ ...task, status: 'running', final_answer: null })
      .mockResolvedValueOnce({ ...task, status: 'completed' })
    vi.mocked(taskApi.cancel).mockRejectedValue(httpError(409, 40902))
    const store = useTaskDetailStore()
    await store.openTask('task-1')

    const outcome = await store.cancelTask()

    expect(outcome.ok).toBe(false)
    expect(store.task?.status).toBe('completed')
    expect(store.canCancel).toBe(false)
  })
})

describe('task detail selection revision', () => {
  it('keeps a user selection that lands while an older refresh is still loading', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(store.selectedRunId).toBe('run-2')

    let releaseRuns!: (value: PageData<RunListItem>) => void
    vi.mocked(runApi.listForTask).mockImplementationOnce(
      () =>
        new Promise<PageData<RunListItem>>((resolve) => {
          releaseRuns = resolve
        }),
    )
    const refresh = store.refresh()
    await Promise.resolve()
    await store.selectRun('run-1')
    expect(store.selectedRunId).toBe('run-1')

    releaseRuns(page([runItem('run-1', 1), runItem('run-2', 2)]))
    await refresh

    expect(store.selectedRunId).toBe('run-1')
    expect(store.run?.id).toBe('run-1')
  })
})

describe('task detail delete', () => {
  it('deletes only terminal tasks, clears state on success and keeps state on failure', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')
    expect(store.canDelete).toBe(true)

    vi.mocked(taskApi.delete).mockRejectedValueOnce(new Error('network down'))
    const failed = await store.deleteTask()
    expect(failed.ok).toBe(false)
    expect(store.task?.id).toBe('task-1')

    vi.mocked(taskApi.delete).mockResolvedValueOnce(undefined)
    const ok = await store.deleteTask()
    expect(ok.ok).toBe(true)
    expect(taskApi.delete).toHaveBeenCalledWith('task-1')
    expect(store.task).toBeNull()
  })

  it('does not clear a task opened while the delete response is in flight', async () => {
    installHappyPath()
    const store = useTaskDetailStore()
    await store.openTask('task-1')

    let releaseDelete!: () => void
    vi.mocked(taskApi.delete).mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          releaseDelete = resolve
        }),
    )
    const deletion = store.deleteTask()
    await Promise.resolve()

    vi.mocked(taskApi.get).mockResolvedValue({ ...task, id: 'task-2' })
    await store.openTask('task-2')
    expect(store.task?.id).toBe('task-2')

    releaseDelete()
    const outcome = await deletion

    expect(outcome.ok).toBe(true)
    expect(store.task?.id).toBe('task-2')
  })
})
