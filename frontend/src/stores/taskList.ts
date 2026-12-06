import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { taskApi } from '@/api/tasks'
import { errorMessage } from '@/lib/errors'
import { createVisibilityPoller } from '@/lib/poller'
import { useAuthStore } from '@/stores/auth'
import type { TaskListItem, TaskStatus } from '@/types/api'

export type TaskFilter = TaskStatus | 'all'

const PAGE_SIZE_OPTIONS = [10, 20, 50] as const
const POLL_INTERVAL_MS = 10_000

export const useTaskListStore = defineStore('taskList', () => {
  const auth = useAuthStore()
  const items = ref<TaskListItem[]>([])
  const total = ref(0)
  const totalPages = ref(0)
  const page = ref(1)
  const pageSize = ref<number>(20)
  const filter = ref<TaskFilter>('all')
  const loading = ref(false)
  const initialized = ref(false)
  // 只有成功加载过至少一页数据才允许把 total 当作真实数量展示。
  const hasLoaded = ref(false)
  const error = ref<string | null>(null)
  const cancellingId = ref<string | null>(null)
  const deletingId = ref<string | null>(null)

  let requestId = 0
  let poller: ReturnType<typeof createVisibilityPoller> | null = null

  const isEmpty = computed(() => initialized.value && !loading.value && items.value.length === 0)
  const hasFilters = computed(() => filter.value !== 'all')

  async function fetch(): Promise<void> {
    const current = ++requestId
    if (!initialized.value) {
      loading.value = true
    }
    try {
      const result = await taskApi.list(
        filter.value === 'all' ? undefined : filter.value,
        page.value,
        pageSize.value,
      )
      if (current !== requestId) {
        return
      }
      items.value = result.items
      total.value = result.total
      totalPages.value = result.total_pages
      error.value = null
      initialized.value = true
      hasLoaded.value = true
    } catch (cause) {
      if (current !== requestId) {
        return
      }
      error.value = errorMessage(cause, '任务列表加载失败，请稍后重试。')
      initialized.value = true
    } finally {
      if (current === requestId) {
        loading.value = false
      }
    }
  }

  function setFilter(next: TaskFilter): void {
    if (filter.value === next) {
      return
    }
    filter.value = next
    page.value = 1
    items.value = []
    total.value = 0
    totalPages.value = 0
    initialized.value = false
    hasLoaded.value = false
    void fetch()
  }

  function setPage(next: number): void {
    const bounded = Math.min(Math.max(1, next), Math.max(1, totalPages.value))
    if (bounded === page.value) {
      return
    }
    page.value = bounded
    void fetch()
  }

  function setPageSize(next: number): void {
    if (!PAGE_SIZE_OPTIONS.includes(next as (typeof PAGE_SIZE_OPTIONS)[number])) {
      return
    }
    pageSize.value = next
    page.value = 1
    void fetch()
  }

  async function remove(id: string): Promise<{ ok: boolean; message: string }> {
    if (deletingId.value !== null) {
      return { ok: false, message: '正在删除另一个任务，请稍候。' }
    }
    deletingId.value = id
    try {
      await taskApi.delete(id)
      await fetch()
      return { ok: true, message: '任务已从列表中移除。' }
    } catch (cause) {
      // Never fake success: reload authoritative state (active task, deleted
      // elsewhere, or network failure) before reporting.
      await fetch()
      return { ok: false, message: errorMessage(cause, '删除任务失败，请刷新后重试。') }
    } finally {
      deletingId.value = null
    }
  }

  async function cancel(id: string): Promise<{ ok: boolean; message: string }> {
    if (cancellingId.value !== null) {
      return { ok: false, message: '正在取消另一个任务，请稍候。' }
    }
    cancellingId.value = id
    try {
      await taskApi.cancel(id)
      await fetch()
      return { ok: true, message: '任务已取消。' }
    } catch (cause) {
      // 取消失败（例如任务已并发完成或进入其他终态）后必须重新读取权威列表，
      // 不能把旧状态留在页面上，也不能把失败误报为取消成功。
      await fetch()
      return { ok: false, message: errorMessage(cause, '取消任务失败，请刷新后重试。') }
    } finally {
      cancellingId.value = null
    }
  }

  function start(): void {
    if (poller === null) {
      poller = createVisibilityPoller(fetch, POLL_INTERVAL_MS)
    }
    poller.start()
  }

  function stop(): void {
    poller?.stop()
  }

  function reset(): void {
    requestId += 1
    items.value = []
    total.value = 0
    totalPages.value = 0
    page.value = 1
    filter.value = 'all'
    loading.value = false
    initialized.value = false
    hasLoaded.value = false
    error.value = null
    cancellingId.value = null
    deletingId.value = null
  }

  // A token refresh keeps the same session; login/logout changes sessionEpoch
  // and must invalidate every private list/cache before the next account loads.
  watch(
    () => auth.sessionEpoch,
    () => reset(),
  )

  return {
    items,
    total,
    totalPages,
    page,
    pageSize,
    filter,
    loading,
    initialized,
    hasLoaded,
    error,
    cancellingId,
    deletingId,
    isEmpty,
    hasFilters,
    pageSizeOptions: PAGE_SIZE_OPTIONS,
    fetch,
    setFilter,
    setPage,
    setPageSize,
    cancel,
    remove,
    start,
    stop,
    reset,
  }
})
