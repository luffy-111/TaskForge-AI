import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { approvalApi } from '@/api/approvals'
import { runApi } from '@/api/runs'
import { taskApi } from '@/api/tasks'
import { errorMessage } from '@/lib/errors'
import { createVisibilityPoller } from '@/lib/poller'
import { useAuthStore } from '@/stores/auth'
import type { ExecutionStep, RunDetail, TaskListItem, ToolCall } from '@/types/api'

const POLL_INTERVAL_MS = 15_000
const RECENT_LIMIT = 6

export interface DashboardSummary {
  total: number | null
  unfinished: number | null
  pendingApprovals: number | null
  completed: number | null
}

function emptySummary(): DashboardSummary {
  return {
    total: null,
    unfinished: null,
    pendingApprovals: null,
    completed: null,
  }
}

function settledValue<T>(result: PromiseSettledResult<T>): T | null {
  return result.status === 'fulfilled' ? result.value : null
}

export const useDashboardStore = defineStore('dashboard', () => {
  const auth = useAuthStore()
  const summary = ref<DashboardSummary>(emptySummary())
  const recentTasks = ref<TaskListItem[]>([])
  const focusTask = ref<TaskListItem | null>(null)
  const focusRun = ref<RunDetail | null>(null)
  const focusSteps = ref<ExecutionStep[]>([])
  const focusToolCalls = ref<ToolCall[]>([])
  const focusToolCallsError = ref<string | null>(null)
  const focusLoading = ref(false)
  const loading = ref(false)
  const refreshing = ref(false)
  const initialized = ref(false)
  const error = ref<string | null>(null)
  const updatedAt = ref<number | null>(null)

  let requestId = 0
  let poller: ReturnType<typeof createVisibilityPoller> | null = null

  const partial = computed(() => Object.values(summary.value).some((value) => value === null))

  function clearFocus(): void {
    focusRun.value = null
    focusSteps.value = []
    focusToolCalls.value = []
    focusToolCallsError.value = null
  }

  async function loadFocus(task: TaskListItem | null, expectedRequest: number): Promise<void> {
    const previousTaskId = focusTask.value?.id
    focusTask.value = task
    if (!task) {
      clearFocus()
      focusLoading.value = false
      return
    }
    if (previousTaskId !== task.id) {
      clearFocus()
    }
    focusLoading.value = true
    try {
      const runs = await runApi.listForTask(task.id, 1, 1)
      if (expectedRequest !== requestId) {
        return
      }
      const run = runs.items[0]
      if (!run) {
        clearFocus()
        return
      }
      if (focusRun.value?.id !== run.id) {
        focusSteps.value = []
        focusToolCalls.value = []
        focusToolCallsError.value = null
      }
      const [detail, steps, calls] = await Promise.allSettled([
        runApi.get(run.id),
        runApi.listSteps(run.id),
        runApi.listToolCalls(run.id, 1, 8),
      ])
      if (expectedRequest !== requestId) {
        return
      }
      focusRun.value = settledValue(detail) ?? { ...run, task_id: task.id, token_usage: null }
      const stepPage = settledValue(steps)
      if (stepPage) {
        focusSteps.value = stepPage.items
      }
      const callPage = settledValue(calls)
      if (callPage) {
        focusToolCalls.value = callPage.items
        focusToolCallsError.value = null
      } else {
        // 保留旧数据供判断，但 UI 以错误态优先，不能伪装成“没有调用”。
        focusToolCallsError.value = '工具调用加载失败，请稍后重试。'
      }
    } catch {
      if (expectedRequest === requestId) {
        focusToolCallsError.value = '无法加载本次运行的调用记录，请稍后重试。'
      }
    } finally {
      if (expectedRequest === requestId) {
        focusLoading.value = false
      }
    }
  }

  async function refresh(): Promise<void> {
    const current = ++requestId
    if (!initialized.value) {
      loading.value = true
    } else {
      refreshing.value = true
    }
    try {
      const [all, running, pending, waiting, completed, approvals, recent] =
        await Promise.allSettled([
          taskApi.list(undefined, 1, 1),
          taskApi.list('running', 1, 1),
          taskApi.list('pending', 1, 1),
          taskApi.list('waiting_approval', 1, 1),
          taskApi.list('completed', 1, 1),
          approvalApi.list('pending', 1, 1),
          taskApi.list(undefined, 1, RECENT_LIMIT),
        ])
      if (current !== requestId) {
        return
      }

      const recentPage = settledValue(recent)
      const runningTotal = settledValue(running)?.total
      const pendingTotal = settledValue(pending)?.total
      const waitingTotal = settledValue(waiting)?.total
      const unfinishedKnown =
        runningTotal !== undefined && pendingTotal !== undefined && waitingTotal !== undefined

      summary.value = {
        total: settledValue(all)?.total ?? recentPage?.total ?? null,
        unfinished: unfinishedKnown ? runningTotal + pendingTotal + waitingTotal : null,
        pendingApprovals: settledValue(approvals)?.total ?? null,
        completed: settledValue(completed)?.total ?? null,
      }

      if (recentPage) {
        recentTasks.value = recentPage.items
        // 聚焦顺序固定为 执行中 → 等待审批 → 待执行 → 最近一条，
        // 避免最近列表顺序变化导致展示到非执行中的任务。
        const preferred =
          recentPage.items.find((task) => task.status === 'running') ??
          recentPage.items.find((task) => task.status === 'waiting_approval') ??
          recentPage.items.find((task) => task.status === 'pending') ??
          recentPage.items[0] ??
          null
        await loadFocus(preferred, current)
      }

      const failedCount = [all, running, pending, waiting, completed, approvals].filter(
        (result) => result.status === 'rejected',
      ).length
      error.value = failedCount >= 3 ? '工作台数据暂时无法完整加载。' : null
      updatedAt.value = Date.now()
      initialized.value = true
    } catch (cause) {
      if (current === requestId) {
        error.value = errorMessage(cause, '工作台数据加载失败，请稍后重试。')
        initialized.value = true
      }
    } finally {
      if (current === requestId) {
        loading.value = false
        refreshing.value = false
      }
    }
  }

  function start(): void {
    if (poller === null) {
      poller = createVisibilityPoller(refresh, POLL_INTERVAL_MS)
    }
    poller.start()
  }

  function stop(): void {
    poller?.stop()
  }

  function reset(): void {
    requestId += 1
    poller?.stop()
    summary.value = emptySummary()
    recentTasks.value = []
    focusTask.value = null
    clearFocus()
    focusLoading.value = false
    loading.value = false
    refreshing.value = false
    initialized.value = false
    error.value = null
    updatedAt.value = null
  }

  watch(
    () => auth.sessionEpoch,
    () => reset(),
  )

  return {
    summary,
    recentTasks,
    focusTask,
    focusRun,
    focusSteps,
    focusToolCalls,
    focusToolCallsError,
    focusLoading,
    loading,
    refreshing,
    initialized,
    error,
    updatedAt,
    partial,
    refresh,
    start,
    stop,
    reset,
  }
})
