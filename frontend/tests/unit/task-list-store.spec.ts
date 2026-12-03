import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { PageData, TaskListItem } from '@/types/api'

vi.mock('@/api/tasks', () => ({
  taskApi: {
    list: vi.fn(),
    cancel: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
  },
}))

import { taskApi } from '@/api/tasks'
import { useAuthStore } from '@/stores/auth'
import { useTaskListStore } from '@/stores/taskList'

const task: TaskListItem = {
  id: 'task-1',
  objective: '整理行业动态',
  status: 'pending',
  total_tokens: 0,
  created_at: '2026-01-01T00:00:00Z',
  completed_at: null,
}

function page(overrides: Partial<PageData<TaskListItem>> = {}): PageData<TaskListItem> {
  return {
    items: [task],
    total: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
    ...overrides,
  }
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(taskApi.list).mockReset()
  vi.mocked(taskApi.cancel).mockReset()
})

describe('task list store', () => {
  it('loads the unfiltered first page and exposes an empty-state flag', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page({ total: 23, total_pages: 2 }))
    const store = useTaskListStore()
    await store.fetch()

    expect(taskApi.list).toHaveBeenCalledWith(undefined, 1, 20)
    expect(store.items).toHaveLength(1)
    expect(store.total).toBe(23)
    expect(store.totalPages).toBe(2)
    expect(store.isEmpty).toBe(false)
    expect(store.error).toBeNull()
  })

  it('resets to page one when the status filter changes', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page())
    const store = useTaskListStore()
    store.page = 3
    await store.fetch()
    vi.mocked(taskApi.list).mockClear()

    store.setFilter('running')
    await Promise.resolve()
    await Promise.resolve()

    expect(store.filter).toBe('running')
    expect(store.page).toBe(1)
    expect(taskApi.list).toHaveBeenCalledWith('running', 1, 20)
    expect(store.hasFilters).toBe(true)
  })

  it('clamps page navigation to the available range', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page({ total: 40, total_pages: 2 }))
    const store = useTaskListStore()
    await store.fetch()

    store.setPage(99)
    await Promise.resolve()
    await Promise.resolve()
    expect(store.page).toBe(2)
    expect(taskApi.list).toHaveBeenLastCalledWith(undefined, 2, 20)

    store.setPage(-5)
    await Promise.resolve()
    await Promise.resolve()
    expect(store.page).toBe(1)
  })

  it('ignores a late response from an older request', async () => {
    const first = deferred<PageData<TaskListItem>>()
    const second = deferred<PageData<TaskListItem>>()
    vi.mocked(taskApi.list).mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise)
    const store = useTaskListStore()

    const firstFetch = store.fetch()
    const secondFetch = store.fetch()
    second.resolve(page({ items: [{ ...task, id: 'new', objective: '新结果' }] }))
    await secondFetch
    first.resolve(page({ items: [{ ...task, id: 'old', objective: '旧结果' }] }))
    await firstFetch

    expect(store.items[0]?.objective).toBe('新结果')
  })

  it('surfaces Chinese errors and keeps initialized state', async () => {
    vi.mocked(taskApi.list).mockRejectedValue(new Error('boom'))
    const store = useTaskListStore()
    await store.fetch()

    expect(store.error).toBe('任务列表加载失败，请稍后重试。')
    expect(store.initialized).toBe(true)
    expect(store.loading).toBe(false)
  })

  it('refreshes after a successful cancel and reports failures', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page())
    vi.mocked(taskApi.cancel).mockResolvedValue({ id: 'task-1', status: 'cancelled' })
    const store = useTaskListStore()
    await store.fetch()
    vi.mocked(taskApi.list).mockClear()

    await expect(store.cancel('task-1')).resolves.toEqual({
      ok: true,
      message: '任务已取消。',
    })
    expect(taskApi.cancel).toHaveBeenCalledWith('task-1')
    expect(taskApi.list).toHaveBeenCalledTimes(1)

    vi.mocked(taskApi.cancel).mockRejectedValue(new Error('conflict'))
    await expect(store.cancel('task-1')).resolves.toEqual({
      ok: false,
      message: '取消任务失败，请刷新后重试。',
    })
    expect(store.cancellingId).toBeNull()
  })

  it('reconciles the authoritative list after a failed cancel', async () => {
    vi.mocked(taskApi.list)
      .mockResolvedValueOnce(page())
      .mockResolvedValueOnce(page({ items: [{ ...task, status: 'completed' }] }))
    vi.mocked(taskApi.cancel).mockRejectedValue(new Error('conflict'))
    const store = useTaskListStore()
    await store.fetch()

    const outcome = await store.cancel('task-1')

    expect(outcome.ok).toBe(false)
    expect(taskApi.list).toHaveBeenCalledTimes(2)
    expect(store.items[0]?.status).toBe('completed')
  })

  it('rejects overlapping cancel requests while one is in flight', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page())
    let release!: (value: { id: string; status: 'cancelled' }) => void
    vi.mocked(taskApi.cancel).mockReturnValue(
      new Promise((resolve) => {
        release = resolve
      }),
    )
    const store = useTaskListStore()
    const first = store.cancel('task-1')
    const second = await store.cancel('task-2')
    expect(second.ok).toBe(false)
    expect(second.message).toContain('正在取消')
    release({ id: 'task-1', status: 'cancelled' })
    await first
  })
})

describe('task list session isolation', () => {
  it('clears cached private tasks when the auth session changes', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page())
    const store = useTaskListStore()
    await store.fetch()
    expect(store.items).toHaveLength(1)

    useAuthStore().clear()
    await flushPromises()
    expect(store.items).toEqual([])
    expect(store.total).toBe(0)
    expect(store.hasLoaded).toBe(false)
  })

  it('drops a late response from the previous session', async () => {
    let release!: (value: PageData<TaskListItem>) => void
    vi.mocked(taskApi.list).mockImplementationOnce(
      () =>
        new Promise<PageData<TaskListItem>>((resolve) => {
          release = resolve
        }),
    )
    const store = useTaskListStore()
    const pending = store.fetch()
    useAuthStore().clear()
    await flushPromises()
    release(page())
    await pending
    expect(store.items).toEqual([])
  })
})
