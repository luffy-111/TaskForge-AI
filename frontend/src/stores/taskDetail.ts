import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { runApi } from '@/api/runs'
import { taskApi } from '@/api/tasks'
import { errorMessage, isAxiosError, isCanceled } from '@/lib/errors'
import { createVisibilityPoller } from '@/lib/poller'
import { latestRun, sortRuns } from '@/lib/runSelection'
import { useAuthStore } from '@/stores/auth'
import type {
  ExecutionStep,
  RunDetail,
  RunListItem,
  TaskDetail,
  ToolCall,
  ToolResult,
} from '@/types/api'

const POLL_INTERVAL_MS = 5_000
const CALIBRATION_INTERVAL_MS = 30_000
const RUN_PAGE_SIZE = 100
const RUN_MAX_PAGES = 10
const DETAIL_PAGE_SIZE = 100

export type RealtimeMode = 'fallback' | 'calibration' | 'off'

const TERMINAL_TASK_STATUSES = new Set(['completed', 'failed', 'cancelled'])
const CANCELLABLE_TASK_STATUSES = new Set(['pending', 'running', 'waiting_approval'])

function mergeById<T extends { id: string }>(current: T[], incoming: T[]): T[] {
  const seen = new Set(current.map((item) => item.id))
  const merged = current.slice()
  for (const item of incoming) {
    if (!seen.has(item.id)) {
      seen.add(item.id)
      merged.push(item)
    }
  }
  return merged
}

/** 更新同 ID 实体并追加新实体；不会丢弃已加载的后续分页。 */
function upsertById<T extends { id: string }>(current: T[], incoming: T[]): T[] {
  const incomingById = new Map(incoming.map((item) => [item.id, item]))
  const seen = new Set<string>()
  const merged = current.map((item) => {
    seen.add(item.id)
    return incomingById.get(item.id) ?? item
  })
  for (const item of incoming) {
    if (!seen.has(item.id)) {
      seen.add(item.id)
      merged.push(item)
    }
  }
  return merged
}

export const useTaskDetailStore = defineStore('taskDetail', () => {
  const auth = useAuthStore()
  const task = ref<TaskDetail | null>(null)
  const taskLoading = ref(false)
  const taskError = ref<string | null>(null)
  const taskNotFound = ref(false)

  const runs = ref<RunListItem[]>([])
  const runsTotal = ref(0)
  const runsLoading = ref(false)
  const runsError = ref<string | null>(null)
  const runsTruncated = ref(false)
  const selectedRunId = ref<string | null>(null)

  const run = ref<RunDetail | null>(null)
  const runLoading = ref(false)
  const runError = ref<string | null>(null)

  const steps = ref<ExecutionStep[]>([])
  const stepsTotal = ref(0)
  const stepsPage = ref(1)
  const stepsLoading = ref(false)
  const stepsError = ref<string | null>(null)

  const toolCalls = ref<ToolCall[]>([])
  const callsTotal = ref(0)
  const callsPage = ref(1)
  const callsLoading = ref(false)
  const callsError = ref<string | null>(null)

  const toolResults = ref<ToolResult[]>([])
  const resultsTotal = ref(0)
  const resultsPage = ref(1)
  const resultsLoading = ref(false)
  const resultsError = ref<string | null>(null)

  const cancelling = ref(false)
  const deleting = ref(false)
  const refreshing = ref(false)
  const syncing = ref(false)
  const realtimeMode = ref<RealtimeMode>('fallback')
  const lastUpdated = ref<number | null>(null)

  let currentTaskId: string | null = null
  let generation = 0
  let selectionRevision = 0
  let runGeneration = 0
  let fastPoller: ReturnType<typeof createVisibilityPoller> | null = null
  let calibrationPoller: ReturnType<typeof createVisibilityPoller> | null = null
  let pendingSync = false
  let syncToken = 0
  let refreshToken = 0
  let taskAbort: AbortController | null = null
  let runAbort: AbortController | null = null

  function restartTaskSignal(): AbortSignal {
    taskAbort?.abort()
    taskAbort = new AbortController()
    return taskAbort.signal
  }

  function restartRunSignal(): AbortSignal {
    runAbort?.abort()
    runAbort = new AbortController()
    return runAbort.signal
  }

  function abortAll(): void {
    taskAbort?.abort()
    runAbort?.abort()
    taskAbort = null
    runAbort = null
  }

  const stepsHasMore = computed(() => steps.value.length < stepsTotal.value)
  const callsHasMore = computed(() => toolCalls.value.length < callsTotal.value)
  const resultsHasMore = computed(() => toolResults.value.length < resultsTotal.value)
  const canCancel = computed(() =>
    Boolean(task.value && CANCELLABLE_TASK_STATUSES.has(task.value.status)),
  )
  const canDelete = computed(() =>
    Boolean(task.value && TERMINAL_TASK_STATUSES.has(task.value.status)),
  )
  const isTerminal = computed(() =>
    Boolean(task.value && TERMINAL_TASK_STATUSES.has(task.value.status)),
  )
  const waitingApproval = computed(() => task.value?.status === 'waiting_approval')

  function clearRunData(): void {
    runGeneration += 1
    runAbort?.abort()
    runAbort = null
    run.value = null
    runError.value = null
    runLoading.value = false
    steps.value = []
    stepsTotal.value = 0
    stepsPage.value = 1
    stepsLoading.value = false
    stepsError.value = null
    toolCalls.value = []
    callsTotal.value = 0
    callsPage.value = 1
    callsLoading.value = false
    callsError.value = null
    toolResults.value = []
    resultsTotal.value = 0
    resultsPage.value = 1
    resultsLoading.value = false
    resultsError.value = null
  }

  function clearAll(): void {
    generation += 1
    abortAll()
    task.value = null
    taskLoading.value = false
    taskError.value = null
    taskNotFound.value = false
    runs.value = []
    runsTotal.value = 0
    runsLoading.value = false
    runsError.value = null
    runsTruncated.value = false
    selectedRunId.value = null
    cancelling.value = false
    deleting.value = false
    refreshing.value = false
    syncing.value = false
    realtimeMode.value = 'off'
    lastUpdated.value = null
    clearRunData()
  }

  async function fetchAllRuns(
    taskId: string,
    signal: AbortSignal,
  ): Promise<{ items: RunListItem[]; total: number; truncated: boolean }> {
    const first = await runApi.listForTask(taskId, 1, RUN_PAGE_SIZE, signal)
    let items = first.items.slice()
    const limitedPages = Math.min(first.total_pages, RUN_MAX_PAGES)
    for (let page = 2; page <= limitedPages; page += 1) {
      const next = await runApi.listForTask(taskId, page, RUN_PAGE_SIZE, signal)
      items = items.concat(next.items)
    }
    return {
      items: sortRuns(mergeById(items, [])),
      total: first.total,
      truncated: first.total_pages > limitedPages,
    }
  }

  async function loadStepsFirst(
    gen: number,
    token: number,
    runId: string,
    signal: AbortSignal,
  ): Promise<void> {
    stepsLoading.value = true
    stepsError.value = null
    try {
      const page = await runApi.listSteps(runId, undefined, 1, DETAIL_PAGE_SIZE, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      steps.value = page.items
      stepsTotal.value = page.total
      stepsPage.value = 1
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        stepsError.value = `执行步骤加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        stepsLoading.value = false
      }
    }
  }

  async function loadCallsFirst(
    gen: number,
    token: number,
    runId: string,
    signal: AbortSignal,
  ): Promise<void> {
    callsLoading.value = true
    callsError.value = null
    try {
      const page = await runApi.listToolCalls(runId, 1, DETAIL_PAGE_SIZE, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      toolCalls.value = page.items
      callsTotal.value = page.total
      callsPage.value = 1
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        callsError.value = `工具调用加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        callsLoading.value = false
      }
    }
  }

  async function loadResultsFirst(
    gen: number,
    token: number,
    runId: string,
    signal: AbortSignal,
  ): Promise<void> {
    resultsLoading.value = true
    resultsError.value = null
    try {
      const page = await runApi.listToolResults(runId, undefined, 1, DETAIL_PAGE_SIZE, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      toolResults.value = page.items
      resultsTotal.value = page.total
      resultsPage.value = 1
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        resultsError.value = `工具结果加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        resultsLoading.value = false
      }
    }
  }

  async function loadRun(gen: number, requestedRunId: string, signal: AbortSignal): Promise<void> {
    if (gen !== generation) {
      return
    }
    const token = ++runGeneration
    run.value = null
    runError.value = null
    runLoading.value = true
    steps.value = []
    stepsTotal.value = 0
    stepsPage.value = 1
    stepsError.value = null
    toolCalls.value = []
    callsTotal.value = 0
    callsPage.value = 1
    callsError.value = null
    toolResults.value = []
    resultsTotal.value = 0
    resultsPage.value = 1
    resultsError.value = null

    try {
      const detail = await runApi.get(requestedRunId, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      if (!task.value || detail.task_id !== task.value.id) {
        runError.value = '该运行不属于当前任务，无法展示其执行记录。'
        return
      }
      run.value = detail
      selectedRunId.value = detail.id
      await Promise.all([
        loadStepsFirst(gen, token, detail.id, signal),
        loadCallsFirst(gen, token, detail.id, signal),
        loadResultsFirst(gen, token, detail.id, signal),
      ])
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        runError.value = `运行详情加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        runLoading.value = false
      }
    }
  }

  async function loadRuns(
    gen: number,
    requestedRunId: string | null,
    taskSignal: AbortSignal,
    selectionAtStart: number,
  ): Promise<void> {
    if (!task.value) {
      return
    }
    const taskId = task.value.id
    runsLoading.value = true
    runsError.value = null
    try {
      const page = await fetchAllRuns(taskId, taskSignal)
      if (gen !== generation) {
        return
      }
      runs.value = page.items
      runsTotal.value = page.total
      runsTruncated.value = page.truncated

      // A REST refresh may finish after the user explicitly selected another
      // Run. It may update the list, but it must not move the current selection.
      if (selectionAtStart !== selectionRevision) {
        return
      }

      if (requestedRunId) {
        // URL 指定的 Run 必须经过归属校验；即使不在已加载分页中也要先取详情，
        // 不能静默回退到最新 Run 而掩盖跨任务组合。
        selectedRunId.value = requestedRunId
        await loadRun(gen, requestedRunId, restartRunSignal())
        return
      }

      const target = latestRun(page.items)
      if (!target) {
        selectedRunId.value = null
        clearRunData()
        return
      }
      selectedRunId.value = target.id
      await loadRun(gen, target.id, restartRunSignal())
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation) {
        runsError.value = `执行记录加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation) {
        runsLoading.value = false
      }
    }
  }

  async function openTask(taskId: string, requestedRunId: string | null = null): Promise<void> {
    generation += 1
    selectionRevision += 1
    const gen = generation
    const selectionAtStart = selectionRevision
    currentTaskId = taskId
    task.value = null
    taskError.value = null
    taskNotFound.value = false
    taskLoading.value = true
    // 新任务/新代际使旧请求失效：必须同步清空同类请求的单一飞行标记，
    // 否则被换代但未进入 finally 的旧请求会让后续 SSE 同步永久排队。
    refreshing.value = false
    syncing.value = false
    pendingSync = false
    runs.value = []
    runsTotal.value = 0
    runsError.value = null
    runsTruncated.value = false
    selectedRunId.value = null
    lastUpdated.value = null
    clearRunData()
    const signal = restartTaskSignal()

    try {
      const detail = await taskApi.get(taskId, signal)
      if (gen !== generation) {
        return
      }
      task.value = detail
      await loadRuns(gen, requestedRunId, signal, selectionAtStart)
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation) {
        taskNotFound.value =
          isAxiosError(cause) && (cause.response?.status === 404 || cause.response?.status === 422)
        taskError.value = errorMessage(cause, '任务详情加载失败，请稍后重试。')
      }
    } finally {
      if (gen === generation) {
        taskLoading.value = false
        lastUpdated.value = Date.now()
      }
    }
    maybeStopPolling()
  }

  async function refresh(): Promise<void> {
    if (!currentTaskId || refreshing.value) {
      return
    }
    const gen = ++generation
    const requested = selectedRunId.value
    const selectionAtStart = selectionRevision
    const signal = restartTaskSignal()
    const token = ++refreshToken
    refreshing.value = true
    try {
      const detail = await taskApi.get(currentTaskId, signal)
      if (gen !== generation) {
        return
      }
      task.value = detail
      taskError.value = null
      taskNotFound.value = false
      await loadRuns(gen, requested, signal, selectionAtStart)
      if (gen === generation) {
        lastUpdated.value = Date.now()
      }
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation) {
        taskError.value = errorMessage(cause, '任务详情加载失败，请稍后重试。')
      }
    } finally {
      // 只有最新一次刷新可以释放锁；若 openTask 已清空标记并启动新刷新，
      // 旧请求不得误清新请求的单一飞行状态。
      if (token === refreshToken) {
        refreshing.value = false
        if (pendingSync && gen === generation) {
          pendingSync = false
          void syncLive()
        }
      }
    }
    maybeStopPolling()
  }

  /**
   * SSE 触发的增量权威同步：更新实体并合并分页，不重置已加载的历史。
   * 同一时间只允许一个同步；期间到达的事件合并为一次后续同步。
   */
  async function syncLive(): Promise<void> {
    if (!currentTaskId || !task.value) {
      return
    }
    if (refreshing.value || syncing.value) {
      pendingSync = true
      return
    }
    const gen = generation
    const requested = selectedRunId.value
    const signal = restartTaskSignal()
    const token = ++syncToken
    syncing.value = true
    let stage: 'task' | 'run' = 'task'
    try {
      const detail = await taskApi.get(currentTaskId, signal)
      if (gen !== generation) {
        return
      }
      task.value = detail
      taskError.value = null
      taskNotFound.value = false
      stage = 'run'

      const first = await runApi.listForTask(currentTaskId, 1, RUN_PAGE_SIZE, signal)
      if (gen !== generation) {
        return
      }
      runs.value = sortRuns(upsertById(runs.value, first.items))
      runsTotal.value = first.total
      runsTruncated.value = first.total > runs.value.length

      if (!requested) {
        lastUpdated.value = Date.now()
        return
      }
      const detailRun = await runApi.get(requested, signal)
      if (gen !== generation || selectedRunId.value !== requested) {
        return
      }
      if (!task.value || detailRun.task_id !== task.value.id) {
        runError.value = '该运行不属于当前任务，无法展示其执行记录。'
        return
      }
      run.value = detailRun
      const [stepsPage, callsPage, resultsPage] = await Promise.all([
        runApi.listSteps(requested, undefined, 1, DETAIL_PAGE_SIZE, signal),
        runApi.listToolCalls(requested, 1, DETAIL_PAGE_SIZE, signal),
        runApi.listToolResults(requested, undefined, 1, DETAIL_PAGE_SIZE, signal),
      ])
      if (gen !== generation || selectedRunId.value !== requested) {
        return
      }
      steps.value = upsertById(steps.value, stepsPage.items)
      stepsTotal.value = stepsPage.total
      toolCalls.value = upsertById(toolCalls.value, callsPage.items)
      callsTotal.value = callsPage.total
      toolResults.value = upsertById(toolResults.value, resultsPage.items)
      resultsTotal.value = resultsPage.total
      lastUpdated.value = Date.now()
    } catch (cause) {
      if (isCanceled(cause) || gen !== generation) {
        return
      }
      if (isAxiosError(cause) && cause.response?.status === 404) {
        if (stage === 'task') {
          taskNotFound.value = true
          taskError.value = '任务不存在或无权访问。'
        } else {
          runError.value = '该运行不存在或无权访问。'
        }
      } else if (!taskError.value) {
        taskError.value = `实时同步失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      // 单一飞行锁必须释放，但只能由最新一次同步释放；被新任务取代的旧同步
      // 不得清掉新同步的锁。
      if (token === syncToken) {
        syncing.value = false
        if (pendingSync && gen === generation) {
          pendingSync = false
          void syncLive()
        } else {
          pendingSync = false
        }
      }
      maybeStopPolling()
    }
  }

  async function selectRun(runId: string): Promise<void> {
    if (!task.value || selectedRunId.value === runId) {
      return
    }
    selectionRevision += 1
    selectedRunId.value = runId
    await loadRun(generation, runId, restartRunSignal())
  }

  async function loadMoreSteps(): Promise<void> {
    if (!run.value || stepsLoading.value || !stepsHasMore.value) {
      return
    }
    const signal = runAbort?.signal
    if (!signal) {
      return
    }
    const gen = generation
    const token = runGeneration
    const runId = run.value.id
    const nextPage = stepsPage.value + 1
    stepsLoading.value = true
    stepsError.value = null
    try {
      const page = await runApi.listSteps(runId, undefined, nextPage, DETAIL_PAGE_SIZE, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      steps.value = mergeById(steps.value, page.items)
      stepsTotal.value = page.total
      stepsPage.value = nextPage
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        stepsError.value = `更多执行步骤加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        stepsLoading.value = false
      }
    }
  }

  async function loadMoreCalls(): Promise<void> {
    if (!run.value || callsLoading.value || !callsHasMore.value) {
      return
    }
    const signal = runAbort?.signal
    if (!signal) {
      return
    }
    const gen = generation
    const token = runGeneration
    const runId = run.value.id
    const nextPage = callsPage.value + 1
    callsLoading.value = true
    callsError.value = null
    try {
      const page = await runApi.listToolCalls(runId, nextPage, DETAIL_PAGE_SIZE, signal)
      if (gen !== generation || token !== runGeneration) {
        return
      }
      toolCalls.value = mergeById(toolCalls.value, page.items)
      callsTotal.value = page.total
      callsPage.value = nextPage
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        callsError.value = `更多工具调用加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        callsLoading.value = false
      }
    }
  }

  async function loadMoreResults(): Promise<void> {
    if (!run.value || resultsLoading.value || !resultsHasMore.value) {
      return
    }
    const signal = runAbort?.signal
    if (!signal) {
      return
    }
    const gen = generation
    const token = runGeneration
    const runId = run.value.id
    const nextPage = resultsPage.value + 1
    resultsLoading.value = true
    resultsError.value = null
    try {
      const page = await runApi.listToolResults(
        runId,
        undefined,
        nextPage,
        DETAIL_PAGE_SIZE,
        signal,
      )
      if (gen !== generation || token !== runGeneration) {
        return
      }
      toolResults.value = mergeById(toolResults.value, page.items)
      resultsTotal.value = page.total
      resultsPage.value = nextPage
    } catch (cause) {
      if (isCanceled(cause)) {
        return
      }
      if (gen === generation && token === runGeneration) {
        resultsError.value = `更多工具结果加载失败：${errorMessage(cause, '请稍后重试。')}`
      }
    } finally {
      if (gen === generation && token === runGeneration) {
        resultsLoading.value = false
      }
    }
  }

  async function deleteTask(): Promise<{ ok: boolean; message: string }> {
    if (!task.value || !canDelete.value || deleting.value) {
      return { ok: false, message: '当前任务不能删除。' }
    }
    const taskId = task.value.id
    const gen = generation
    deleting.value = true
    try {
      await taskApi.delete(taskId)
      // A task switch during the in-flight delete must not clear the newly
      // opened task's state; the deleted task is gone either way.
      if (gen === generation && currentTaskId === taskId) {
        clearAll()
      }
      return { ok: true, message: '任务已删除并从列表中移除。' }
    } catch (cause) {
      // A failed delete must not remove the authoritative task from the page.
      if (gen === generation) {
        deleting.value = false
      }
      return { ok: false, message: errorMessage(cause, '删除任务失败，请刷新后重试。') }
    }
  }

  async function cancelTask(): Promise<{ ok: boolean; message: string }> {
    if (!task.value) {
      return { ok: false, message: '任务尚未加载完成。' }
    }
    if (!CANCELLABLE_TASK_STATUSES.has(task.value.status)) {
      return { ok: false, message: '当前任务状态不可取消，请刷新后重试。' }
    }
    if (cancelling.value) {
      return { ok: false, message: '正在提交取消请求，请稍候。' }
    }
    cancelling.value = true
    try {
      await taskApi.cancel(task.value.id)
      await refresh()
      return { ok: true, message: '任务已取消。' }
    } catch (cause) {
      // 取消与完成并发时，以服务端最终状态为准：失败后重新读取权威任务详情。
      await refresh()
      return { ok: false, message: errorMessage(cause, '取消任务失败，请稍后重试。') }
    } finally {
      cancelling.value = false
    }
  }

  function ensureFastPoller(): ReturnType<typeof createVisibilityPoller> {
    if (fastPoller === null) {
      fastPoller = createVisibilityPoller(() => {
        if (currentTaskId && !isTerminal.value) {
          return syncLive()
        }
        return undefined
      }, POLL_INTERVAL_MS)
    }
    return fastPoller
  }

  function ensureCalibrationPoller(): ReturnType<typeof createVisibilityPoller> {
    if (calibrationPoller === null) {
      calibrationPoller = createVisibilityPoller(() => {
        if (currentTaskId && !isTerminal.value) {
          return syncLive()
        }
        return undefined
      }, CALIBRATION_INTERVAL_MS)
    }
    return calibrationPoller
  }

  function maybeStopPolling(): void {
    if (isTerminal.value) {
      fastPoller?.stop()
      calibrationPoller?.stop()
      realtimeMode.value = 'off'
    }
  }

  /** 根据 SSE 连接状态选择降级轮询或低频校准，绝不同时高频重复请求。 */
  function setRealtimeMode(taskId: string, mode: RealtimeMode): void {
    if (taskId !== currentTaskId) {
      return
    }
    realtimeMode.value = mode
    if (isTerminal.value || mode === 'off') {
      fastPoller?.stop()
      calibrationPoller?.stop()
      return
    }
    if (mode === 'fallback') {
      calibrationPoller?.stop()
      ensureFastPoller().start()
      return
    }
    fastPoller?.stop()
    ensureCalibrationPoller().start()
  }

  function startPolling(taskId: string, mode: RealtimeMode = 'fallback'): void {
    setRealtimeMode(taskId, mode)
    maybeStopPolling()
  }

  function stopPolling(): void {
    fastPoller?.stop()
    calibrationPoller?.stop()
  }

  function stopRealtime(): void {
    stopPolling()
    realtimeMode.value = 'off'
  }

  function reset(): void {
    currentTaskId = null
    stopPolling()
    abortAll()
    pendingSync = false
    clearAll()
  }

  watch(
    () => auth.sessionEpoch,
    () => reset(),
  )

  return {
    task,
    taskLoading,
    taskError,
    taskNotFound,
    runs,
    runsTotal,
    runsLoading,
    runsError,
    runsTruncated,
    selectedRunId,
    run,
    runLoading,
    runError,
    steps,
    stepsTotal,
    stepsLoading,
    stepsError,
    toolCalls,
    callsTotal,
    callsLoading,
    callsError,
    toolResults,
    resultsTotal,
    resultsLoading,
    resultsError,
    cancelling,
    refreshing,
    syncing,
    realtimeMode,
    lastUpdated,
    stepsHasMore,
    callsHasMore,
    resultsHasMore,
    canCancel,
    canDelete,
    deleting,
    isTerminal,
    waitingApproval,
    openTask,
    refresh,
    syncLive,
    selectRun,
    loadMoreSteps,
    loadMoreCalls,
    loadMoreResults,
    cancelTask,
    deleteTask,
    startPolling,
    setRealtimeMode,
    stopPolling,
    stopRealtime,
    reset,
  }
})
