import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { useAuthStore } from '@/stores/auth'
import { useTaskDetailStore } from '@/stores/taskDetail'
import type { PublicEventName } from '@/types/api'
import {
  SseAbortError,
  SseHttpError,
  consumeSseStream,
  type SseFrameAction,
  type SseStreamOptions,
} from '@/lib/sse/transport'
import { SseProtocolError, type SseFrame } from '@/lib/sse/parser'

export type RealtimeStatus =
  | 'idle'
  | 'connecting'
  | 'live'
  | 'reconnecting'
  | 'paused'
  | 'unavailable'
  | 'ended'
  | 'auth_expired'
  | 'projection_error'
  | 'history_expired'

export interface RecentRealtimeEvent {
  id: number
  event: PublicEventName
  receivedAt: number
}

const KNOWN_EVENTS: ReadonlySet<string> = new Set<PublicEventName>([
  'task_started',
  'task_completed',
  'task_failed',
  'task_cancelled',
  'step_started',
  'step_completed',
  'step_failed',
  'tool_call_started',
  'tool_call_completed',
  'tool_call_failed',
  'approval_requested',
  'approval_approved',
  'approval_rejected',
  'plan_created',
  'plan_updated',
  'error',
])

const TERMINAL_EVENTS: ReadonlySet<string> = new Set([
  'task_completed',
  'task_failed',
  'task_cancelled',
])

const TERMINAL_TASK_STATUSES = new Set(['completed', 'failed', 'cancelled'])
const MAX_RECONNECT_ATTEMPTS = 6
const DEFAULT_RETRY_MS = 3000
const MIN_RETRY_MS = 1000
const MAX_RETRY_MS = 15_000
const STABLE_CONNECTION_MS = 10_000
const MAX_EVENT_SEQUENCE = 2_147_483_647
const MAX_RECENT_EVENTS = 100
const MAX_CURSORS = 20
const SYNC_DEBOUNCE_MS = 400
const FINAL_SYNC_ATTEMPTS = 4
const FINAL_SYNC_DELAY_MS = 300

function clampRetry(value: number): number {
  if (!Number.isFinite(value)) {
    return DEFAULT_RETRY_MS
  }
  return Math.min(MAX_RETRY_MS, Math.max(MIN_RETRY_MS, Math.round(value)))
}

function parseEventId(value: string | null): number | null {
  if (value === null || !/^[0-9]{1,10}$/.test(value)) {
    return null
  }
  const parsed = Number(value)
  if (!Number.isSafeInteger(parsed) || parsed > MAX_EVENT_SEQUENCE) {
    return null
  }
  return parsed
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function eventData(raw: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(raw)
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function uuidString(value: unknown): string | null {
  if (typeof value !== 'string') {
    return null
  }
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)) {
    return null
  }
  return value
}

function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    const timer = setTimeout(finish, ms)
    function finish(): void {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    signal.addEventListener('abort', finish, { once: true })
  })
}

export const useRunStreamStore = defineStore('runStream', () => {
  const auth = useAuthStore()
  const taskStore = useTaskDetailStore()

  const status = ref<RealtimeStatus>('idle')
  const taskId = ref<string | null>(null)
  const runId = ref<string | null>(null)
  const lastEventId = ref<number>(0)
  const lastEventName = ref<string | null>(null)
  const lastEventAt = ref<number | null>(null)
  const retryAttempt = ref(0)
  const retryDelayMs = ref(0)
  const errorMessage = ref<string | null>(null)
  const terminalSeen = ref(false)
  const pendingApprovalId = ref<string | null>(null)
  const recentEvents = ref<RecentRealtimeEvent[]>([])
  const projectionFailed = ref(false)

  const connected = computed(() => status.value === 'live')
  const isActive = computed(
    () =>
      status.value === 'connecting' || status.value === 'live' || status.value === 'reconnecting',
  )

  let generation = 0
  let active = false
  let paused = false
  let controller: AbortController | null = null
  let failures = 0
  let openedAt: number | null = null
  let authRefreshUsed = false
  let tokenExpiredRefreshes = 0
  let cursorResetUsed = false
  let baseRetryMs = DEFAULT_RETRY_MS
  let refreshBeforeNextConnect = false
  let shutdownBackoff = false
  let syncTimer: ReturnType<typeof setTimeout> | null = null
  let visibilityAttached = false
  const cursors = new Map<string, number>()

  function rememberCursor(id: string, cursor: number): void {
    if (cursors.size >= MAX_CURSORS && !cursors.has(id)) {
      const oldest = cursors.keys().next().value
      if (oldest !== undefined) {
        cursors.delete(oldest)
      }
    }
    cursors.set(id, cursor)
  }

  function advanceCursor(id: number): void {
    if (id <= lastEventId.value) {
      return
    }
    lastEventId.value = id
    if (runId.value) {
      rememberCursor(runId.value, id)
    }
  }

  function pushRecent(event: PublicEventName, id: number | null): void {
    if (id === null) {
      return
    }
    if (recentEvents.value.some((item) => item.id === id)) {
      return
    }
    const next = recentEvents.value.concat({ id, event, receivedAt: Date.now() })
    recentEvents.value =
      next.length > MAX_RECENT_EVENTS ? next.slice(next.length - MAX_RECENT_EVENTS) : next
  }

  function modeFor(next: RealtimeStatus): 'fallback' | 'calibration' | 'off' {
    switch (next) {
      case 'live':
      case 'paused':
        return 'calibration'
      case 'connecting':
      case 'reconnecting':
      case 'unavailable':
      case 'projection_error':
      case 'auth_expired':
      case 'history_expired':
        return 'fallback'
      case 'ended':
      case 'idle':
      default:
        return 'off'
    }
  }

  function setStatus(next: RealtimeStatus): void {
    status.value = next
    if (taskId.value) {
      taskStore.setRealtimeMode(taskId.value, modeFor(next))
    }
  }

  function scheduleSync(immediate: boolean): void {
    if (syncTimer !== null) {
      clearTimeout(syncTimer)
      syncTimer = null
    }
    const delayMs = immediate ? 0 : SYNC_DEBOUNCE_MS
    syncTimer = setTimeout(() => {
      syncTimer = null
      void taskStore.syncLive()
    }, delayMs)
  }

  function handleStreamError(data: Record<string, unknown>): SseFrameAction {
    const errorType = typeof data.error_type === 'string' ? data.error_type : ''
    const message = typeof data.message === 'string' ? data.message : ''
    if (errorType === 'event_projection_failed') {
      projectionFailed.value = true
      errorMessage.value = '实时记录可能不完整：服务端无法公开某条已持久化事件。'
      active = false
      setStatus('projection_error')
      scheduleSync(true)
      return 'stop'
    }
    if (errorType === 'stream_unavailable') {
      errorMessage.value = '实时事件暂不可用，正在尝试恢复。'
      return 'continue'
    }
    errorMessage.value = message || '实时更新出现错误，请以权威数据为准。'
    return 'continue'
  }

  function handleFrame(frame: SseFrame): SseFrameAction {
    if (frame.kind === 'comment') {
      lastEventAt.value = Date.now()
      // 心跳只证明连接仍存活，不代表业务进展；不能重置重连预算，
      // 否则“连上→心跳→断开”的抖动会形成无界重连。
      const comment = frame.comment.trim()
      if (comment === 'token_expired') {
        refreshBeforeNextConnect = true
        return 'reconnect'
      }
      if (comment === 'connection_expired') {
        return 'reconnect'
      }
      if (comment === 'server_shutdown') {
        shutdownBackoff = true
        return 'reconnect'
      }
      return 'continue'
    }
    if (frame.kind === 'retry') {
      baseRetryMs = clampRetry(frame.retry)
      return 'continue'
    }

    const name = frame.event
    if (!name) {
      errorMessage.value = '实时事件缺少事件名，已停止自动重连。'
      active = false
      setStatus('unavailable')
      scheduleSync(true)
      return 'stop'
    }
    if (frame.retry !== null) {
      // 同一事件块内的 retry 字段同样影响后续退避。
      baseRetryMs = clampRetry(frame.retry)
    }
    const data = eventData(frame.data)
    if (data === null) {
      // JSON 不合法：不推进游标、不伪造业务事件；交给 REST 权威数据。
      errorMessage.value = '实时事件数据无法解析，已切换为权威数据。'
      active = false
      setStatus('unavailable')
      scheduleSync(true)
      return 'stop'
    }

    if (name === 'error') {
      return handleStreamError(data)
    }

    if (name === 'history_expired') {
      const floor = data.floor
      if (typeof floor !== 'number' || !Number.isSafeInteger(floor) || floor < 0) {
        errorMessage.value = '历史过期边界无效，已切换为权威数据。'
        active = false
        setStatus('unavailable')
        scheduleSync(true)
        return 'stop'
      }
      // Persisted events before floor are gone. The cache is unreliable; stop
      // automatic reconnects and let REST Task/Run data become authoritative.
      recentEvents.value = []
      lastEventName.value = null
      lastEventAt.value = null
      pendingApprovalId.value = null
      terminalSeen.value = false
      if (runId.value) {
        rememberCursor(runId.value, 0)
      }
      lastEventId.value = 0
      active = false
      errorMessage.value =
        '历史执行事件已过期，已切换为权威 REST 数据；任务状态与最终答案不受影响。'
      setStatus('history_expired')
      scheduleSync(true)
      return 'stop'
    }

    if (!KNOWN_EVENTS.has(name)) {
      // 已成功解析但不在当前公开契约中；安全忽略，不生成步骤或工具记录。
      const unknownId = parseEventId(frame.id)
      if (unknownId !== null) {
        advanceCursor(unknownId)
      }
      return 'continue'
    }

    const id = parseEventId(frame.id)
    if (id === null) {
      errorMessage.value = '实时事件序号不合法，已停止自动重连。'
      active = false
      setStatus('unavailable')
      scheduleSync(true)
      return 'stop'
    }
    if (id <= lastEventId.value) {
      // 重放/重复事件：不重复生成任何实体。
      return 'continue'
    }

    failures = 0
    lastEventName.value = name
    lastEventAt.value = Date.now()
    pushRecent(name as PublicEventName, id)

    if (name === 'approval_requested') {
      pendingApprovalId.value = uuidString(data.approval_id)
    } else if (name === 'approval_approved' || name === 'approval_rejected') {
      pendingApprovalId.value = null
    }

    const terminal = TERMINAL_EVENTS.has(name)
    if (terminal) {
      terminalSeen.value = true
    }
    advanceCursor(id)
    scheduleSync(terminal)
    return terminal ? 'stop' : 'continue'
  }

  async function sleepBackoff(signal: AbortSignal, reason: string): Promise<boolean> {
    failures += 1
    retryAttempt.value = failures
    if (failures > MAX_RECONNECT_ATTEMPTS) {
      active = false
      errorMessage.value = '实时更新暂不可用，已切换为权威数据与低频刷新。'
      setStatus('unavailable')
      scheduleSync(true)
      return false
    }
    const multiplier = 2 ** (failures - 1)
    const candidate = shutdownBackoff
      ? Math.max(baseRetryMs, 5000) * multiplier
      : baseRetryMs * multiplier
    shutdownBackoff = false
    retryDelayMs.value = Math.min(MAX_RETRY_MS, candidate)
    errorMessage.value = reason
    setStatus('reconnecting')
    await delay(retryDelayMs.value, signal)
    return active
  }

  /**
   * SSE 端点 404 只说明实时通道不可用，不等于任务资源不存在。
   * 先以 REST 校准确认任务仍可访问，再使用回退提示；若 REST 本身返回 404，
   * 由 Task Store 的权威 not-found 状态接管，不能把两种情况混为一谈。
   */
  async function confirmChannelFallback(
    gen: number,
    expectedTaskId: string | null,
    expectedRunId: string | null,
  ): Promise<void> {
    await taskStore.syncLive()
    if (gen !== generation || taskId.value !== expectedTaskId || runId.value !== expectedRunId) {
      return
    }
    if (taskStore.taskNotFound || !taskStore.task) {
      errorMessage.value = '执行记录不存在或无权访问。'
      return
    }
    errorMessage.value = '实时通道暂不可用，已回退任务状态同步；任务状态不受影响。'
  }

  async function refreshAccessToken(gen: number): Promise<boolean> {
    const token = await auth.refreshSession()
    if (gen !== generation) {
      return false
    }
    if (!token) {
      active = false
      errorMessage.value = '登录状态已失效，请重新登录。'
      setStatus('auth_expired')
      return false
    }
    return true
  }

  async function finalSync(
    gen: number,
    expectedTaskId: string | null,
    expectedRunId: string | null,
  ): Promise<boolean> {
    const isCurrent = (): boolean =>
      gen === generation && taskId.value === expectedTaskId && runId.value === expectedRunId
    for (let attempt = 0; attempt < FINAL_SYNC_ATTEMPTS; attempt += 1) {
      if (!isCurrent()) {
        return false
      }
      await taskStore.syncLive()
      if (!isCurrent()) {
        return false
      }
      const taskStatus = taskStore.task?.status
      const runStatus = taskStore.run?.status
      if (
        taskStatus !== undefined &&
        TERMINAL_TASK_STATUSES.has(taskStatus) &&
        (runStatus === undefined || ['completed', 'failed', 'cancelled'].includes(runStatus))
      ) {
        return true
      }
      await new Promise((resolve) => setTimeout(resolve, FINAL_SYNC_DELAY_MS))
    }
    return false
  }

  /**
   * 终态事件之后必须先拿到权威终态，再宣称“已结束”。若最终同步暂时失败，
   * 保留有界 REST 刷新而不是停在过期状态；后续同步成功会由 Task Store 停止轮询。
   *
   * 整个流程绑定发起时的连接代际与 Task/Run 身份。切到新任务后，旧流程的
   * await 结果必须被丢弃，不能修改新连接的 active/status/error。
   */
  async function finishTerminal(
    gen: number,
    expectedTaskId: string | null,
    expectedRunId: string | null,
  ): Promise<void> {
    const synced = await finalSync(gen, expectedTaskId, expectedRunId)
    if (gen !== generation || taskId.value !== expectedTaskId || runId.value !== expectedRunId) {
      return
    }
    active = false
    if (synced) {
      errorMessage.value = null
      setStatus('ended')
      return
    }
    errorMessage.value = '执行已结束，但最终权威数据暂未同步；已切换为有界 REST 刷新。'
    setStatus('unavailable')
    scheduleSync(true)
  }

  async function runLoop(gen: number, initialController: AbortController): Promise<void> {
    let currentController: AbortController | null = initialController
    while (active && gen === generation) {
      if (paused) {
        setStatus('paused')
        return
      }
      if (terminalSeen.value) {
        await finishTerminal(gen, taskId.value, runId.value)
        return
      }
      currentController ??= new AbortController()
      const signal = currentController.signal
      controller = currentController
      try {
        if (failures === 0) {
          setStatus('connecting')
        }
        const options: SseStreamOptions = {
          runId: runId.value ?? '',
          token: auth.accessToken ?? '',
          lastEventId: lastEventId.value > 0 ? lastEventId.value : null,
          signal,
          onOpen: () => {
            if (!active || gen !== generation) {
              return
            }
            openedAt = Date.now()
            authRefreshUsed = false
            setStatus('live')
            scheduleSync(true)
          },
          onFrame: (frame) => (gen === generation ? handleFrame(frame) : 'stop'),
        }
        const reason = await consumeSseStream(options)
        if (!active || gen !== generation) {
          return
        }
        // 连接稳定存活过一段时间才重置失败预算；短暂连上/心跳/立即 EOF 不算。
        if (openedAt !== null && Date.now() - openedAt >= STABLE_CONNECTION_MS) {
          failures = 0
        }
        if (terminalSeen.value) {
          await finishTerminal(gen, taskId.value, runId.value)
          return
        }
        if (reason === 'stop') {
          return
        }
        if (reason === 'reconnect' && refreshBeforeNextConnect) {
          refreshBeforeNextConnect = false
          tokenExpiredRefreshes += 1
          if (tokenExpiredRefreshes > 2) {
            active = false
            errorMessage.value = '登录状态反复失效，请重新登录。'
            setStatus('auth_expired')
            return
          }
          if (!(await refreshAccessToken(gen))) {
            return
          }
          continue
        }
        if (reason === 'eof' && typeof document !== 'undefined' && document.hidden) {
          paused = true
          setStatus('paused')
          return
        }
        if (!(await sleepBackoff(signal, '实时连接已断开，正在重连。'))) {
          return
        }
      } catch (cause) {
        if (!active || gen !== generation) {
          return
        }
        if (paused || signal.aborted) {
          setStatus('paused')
          return
        }
        if (cause instanceof SseAbortError) {
          return
        }
        if (cause instanceof SseHttpError) {
          if (cause.status === 401) {
            if (authRefreshUsed) {
              active = false
              errorMessage.value = '登录状态已失效，请重新登录。'
              setStatus('auth_expired')
              return
            }
            authRefreshUsed = true
            if (!(await refreshAccessToken(gen))) {
              return
            }
            continue
          }
          if (cause.status === 403 || cause.status === 404) {
            active = false
            setStatus('unavailable')
            scheduleSync(true)
            if (cause.status === 403) {
              errorMessage.value = '当前账户无权访问该执行流。'
              return
            }
            // 404 分工：SSE 通道缺失使用回退提示；REST 资源 404 仍由权威状态处理。
            errorMessage.value = '实时通道暂不可用，已回退任务状态同步；任务状态不受影响。'
            void confirmChannelFallback(gen, taskId.value, runId.value)
            return
          }
          if (cause.status === 400) {
            if (!cursorResetUsed) {
              cursorResetUsed = true
              lastEventId.value = 0
              recentEvents.value = []
              lastEventName.value = null
              lastEventAt.value = null
              if (runId.value) {
                rememberCursor(runId.value, 0)
              }
              continue
            }
            active = false
            errorMessage.value = '实时游标无效，已切换为权威数据。'
            setStatus('unavailable')
            scheduleSync(true)
            return
          }
          if (cause.status === 429 || cause.status === 503) {
            if (!(await sleepBackoff(signal, cause.message))) {
              return
            }
            continue
          }
          if (!(await sleepBackoff(signal, cause.message))) {
            return
          }
          continue
        }
        if (cause instanceof SseProtocolError) {
          active = false
          errorMessage.value = '实时事件格式异常，已切换为权威数据。'
          setStatus('unavailable')
          scheduleSync(true)
          return
        }
        if (!(await sleepBackoff(signal, '网络连接中断，正在重连。'))) {
          return
        }
      } finally {
        // A stale runLoop may finish after a newer generation already installed
        // its connection. It may only release state it still owns; clearing the
        // shared controller/openedAt would make the new connection unabortable
        // until the next frame or timeout.
        if (gen === generation) {
          if (controller === currentController) {
            controller = null
          }
          openedAt = null
        }
        currentController = null
      }
    }
  }

  function start(options: {
    taskId: string
    runId: string
    taskStatus: string
    runStatus: string
  }): Promise<void> {
    stopInternal('switch', false)
    taskId.value = options.taskId
    runId.value = options.runId
    errorMessage.value = null
    projectionFailed.value = false
    terminalSeen.value =
      TERMINAL_TASK_STATUSES.has(options.taskStatus) ||
      ['completed', 'failed', 'cancelled'].includes(options.runStatus)
    pendingApprovalId.value = null
    // 实时事件是当前 Run 的展示缓存；切换 Run 时不得残留上一个 Run 的事件。
    recentEvents.value = []
    lastEventName.value = null
    lastEventAt.value = null
    failures = 0
    openedAt = null
    tokenExpiredRefreshes = 0
    retryAttempt.value = 0
    retryDelayMs.value = 0
    baseRetryMs = DEFAULT_RETRY_MS
    authRefreshUsed = false
    cursorResetUsed = false
    refreshBeforeNextConnect = false
    shutdownBackoff = false
    const stored = cursors.get(options.runId) ?? 0
    lastEventId.value = stored
    if (terminalSeen.value) {
      active = false
      setStatus('ended')
      return Promise.resolve()
    }
    active = true
    paused = false
    attachVisibility()
    setStatus('connecting')
    const gen = ++generation
    const task = runLoop(gen, new AbortController())
    return task
  }

  function stopInternal(reason: 'manual' | 'switch' | 'logout', resetCursors: boolean): void {
    active = false
    paused = false
    generation += 1
    controller?.abort()
    controller = null
    if (syncTimer !== null) {
      clearTimeout(syncTimer)
      syncTimer = null
    }
    detachVisibility()
    if (resetCursors) {
      cursors.clear()
      recentEvents.value = []
      pendingApprovalId.value = null
      lastEventId.value = 0
      lastEventName.value = null
      lastEventAt.value = null
    } else if (reason === 'switch') {
      // 切换 Run/Task 时可见事件与 Last-Event 展示只能属于当前上下文；
      // 按 Run 隔离的恢复游标仍保留在 cursors 中，由 start() 恢复。
      recentEvents.value = []
      pendingApprovalId.value = null
      lastEventId.value = 0
      lastEventName.value = null
      lastEventAt.value = null
    }
    if (reason === 'logout') {
      taskId.value = null
      runId.value = null
      terminalSeen.value = false
      errorMessage.value = null
      projectionFailed.value = false
      setStatus('idle')
    } else if (status.value !== 'ended') {
      setStatus('idle')
    }
  }

  function stop(reason: 'manual' | 'unmount' | 'logout' = 'manual'): void {
    stopInternal(
      reason === 'logout' ? 'logout' : reason === 'unmount' ? 'switch' : 'manual',
      reason === 'logout',
    )
  }

  /**
   * Select a terminal Run without opening SSE. The visible event cache and
   * Last-Event cursor must be cleared even though no new connection starts.
   */
  function showTerminalRun(options: { taskId: string; runId: string }): void {
    stopInternal('switch', false)
    taskId.value = options.taskId
    runId.value = options.runId
    terminalSeen.value = true
    active = false
    paused = false
    errorMessage.value = null
    projectionFailed.value = false
    setStatus('ended')
  }

  function retryNow(): Promise<void> | null {
    if (!runId.value || !taskId.value) {
      return null
    }
    if (terminalSeen.value) {
      // 终态事件已到但最终权威同步曾失败：只重新做 REST 同步，不重建 SSE。
      errorMessage.value = null
      return taskStore.syncLive()
    }
    // 手动重试必须终止旧连接并提升代际；否则旧流仍可送达帧并污染新连接。
    generation += 1
    controller?.abort()
    controller = null
    openedAt = null
    active = true
    paused = false
    failures = 0
    tokenExpiredRefreshes = 0
    retryAttempt.value = 0
    authRefreshUsed = false
    cursorResetUsed = false
    refreshBeforeNextConnect = false
    errorMessage.value = null
    projectionFailed.value = false
    attachVisibility()
    setStatus('connecting')
    const gen = generation
    return runLoop(gen, new AbortController())
  }

  function onVisibilityChange(): void {
    if (!active) {
      return
    }
    if (document.hidden) {
      paused = true
      generation += 1
      controller?.abort()
      controller = null
      setStatus('paused')
      return
    }
    if (terminalSeen.value) {
      return
    }
    paused = false
    errorMessage.value = null
    setStatus('connecting')
    const gen = ++generation
    void runLoop(gen, new AbortController())
  }

  function attachVisibility(): void {
    if (visibilityAttached || typeof document === 'undefined') {
      return
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    visibilityAttached = true
  }

  function detachVisibility(): void {
    if (!visibilityAttached || typeof document === 'undefined') {
      return
    }
    document.removeEventListener('visibilitychange', onVisibilityChange)
    visibilityAttached = false
  }

  watch(
    () => auth.accessToken,
    (token) => {
      if (!token && (active || status.value !== 'idle')) {
        stop('logout')
      }
    },
  )

  watch(
    () => auth.sessionEpoch,
    () => {
      // Unlike the accessToken watch, this also runs when the stream was
      // stopped manually and already idle: logout must still drop the previous
      // session's task/run identity and per-Run cursors.
      stop('logout')
    },
  )

  // 终态事件的最终同步可能由有界 REST 轮询补齐；权威终态落地后清除临时错误，
  // 避免页面已显示 completed 却仍挂着“暂未同步”的告警。
  watch(
    () => taskStore.task?.status,
    (taskStatus) => {
      if (!taskStatus || !TERMINAL_TASK_STATUSES.has(taskStatus)) {
        return
      }
      if (
        terminalSeen.value &&
        (status.value === 'unavailable' || status.value === 'projection_error')
      ) {
        errorMessage.value = null
        setStatus('ended')
      }
    },
  )

  function reset(): void {
    stopInternal('logout', true)
    taskId.value = null
    runId.value = null
    terminalSeen.value = false
    errorMessage.value = null
    projectionFailed.value = false
    setStatus('idle')
  }

  return {
    status,
    taskId,
    runId,
    lastEventId,
    lastEventName,
    lastEventAt,
    retryAttempt,
    retryDelayMs,
    errorMessage,
    terminalSeen,
    pendingApprovalId,
    recentEvents,
    projectionFailed,
    connected,
    isActive,
    start,
    stop,
    showTerminalRun,
    retryNow,
    reset,
  }
})
