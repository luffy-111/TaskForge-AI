import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import type { SseCloseReason, SseStreamOptions } from '@/lib/sse/transport'

const sseMock = vi.hoisted(() => {
  class SseAbortError extends Error {}
  class SseHttpError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  }
  return { consume: vi.fn(), SseAbortError, SseHttpError }
})

const taskMock = vi.hoisted(() => ({
  task: { status: 'running' } as { status: string } | null,
  run: { status: 'running' } as { status: string } | null,
  taskNotFound: false,
  setRealtimeMode: vi.fn(),
  syncLive: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('@/lib/sse/transport', () => ({
  consumeSseStream: sseMock.consume,
  SseAbortError: sseMock.SseAbortError,
  SseHttpError: sseMock.SseHttpError,
}))

vi.mock('@/stores/taskDetail', () => ({
  useTaskDetailStore: () => taskMock,
}))

import { useAuthStore } from '@/stores/auth'
import { useRunStreamStore } from '@/stores/runStream'

interface PendingCall {
  options: SseStreamOptions
  resolve: (reason: SseCloseReason) => void
  reject: (error: unknown) => void
}

let calls: PendingCall[] = []
let auth: ReturnType<typeof useAuthStore>

function installTransport(): void {
  sseMock.consume.mockImplementation(
    (options: SseStreamOptions) =>
      new Promise((resolve, reject) => {
        calls.push({ options, resolve, reject })
        options.signal.addEventListener('abort', () => reject(new sseMock.SseAbortError()))
      }),
  )
}

function eventFrame(id: number, event: string, data: Record<string, unknown>) {
  return {
    kind: 'event' as const,
    id: String(id),
    event,
    data: JSON.stringify(data),
    retry: null,
  }
}

async function start(
  runId = 'run-1',
  taskStatus = 'running',
  runStatus = 'running',
): Promise<ReturnType<typeof useRunStreamStore>> {
  const store = useRunStreamStore()
  void store.start({ taskId: 'task-1', runId, taskStatus, runStatus })
  await flushPromises()
  return store
}

beforeEach(() => {
  setActivePinia(createPinia())
  auth = useAuthStore()
  auth.accessToken = 'token-1'
  vi.spyOn(auth, 'refreshSession').mockImplementation(async () => {
    auth.accessToken = 'token-2'
    return 'token-2'
  })
  calls = []
  sseMock.consume.mockReset()
  installTransport()
  taskMock.task = { status: 'running' }
  taskMock.run = { status: 'running' }
  taskMock.taskNotFound = false
  taskMock.setRealtimeMode.mockReset()
  taskMock.syncLive.mockReset()
  taskMock.syncLive.mockResolvedValue(undefined)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('run stream store', () => {
  it('connects, opens and advances the cursor only after processing', async () => {
    const store = await start()
    expect(calls).toHaveLength(1)
    expect(calls[0].options.lastEventId).toBeNull()
    expect(store.status).toBe('connecting')

    calls[0].options.onOpen()
    expect(store.status).toBe('live')

    expect(calls[0].options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))).toBe(
      'continue',
    )
    expect(store.lastEventId).toBe(5)
    expect(store.recentEvents).toEqual([expect.objectContaining({ id: 5, event: 'step_started' })])

    store.stop()
    await flushPromises()
    expect(calls[0].options.signal.aborted).toBe(true)
  })

  it('deduplicates replayed events and keeps a bounded recent list', async () => {
    const store = await start()
    calls[0].options.onOpen()
    calls[0].options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))
    calls[0].options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))
    expect(store.recentEvents).toHaveLength(1)
    expect(store.lastEventId).toBe(5)
    store.stop()
    await flushPromises()
  })

  it('keeps Run-level cursors independent', async () => {
    const store = await start('run-a')
    calls[0].options.onOpen()
    calls[0].options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))
    store.stop()
    await flushPromises()

    await start('run-b')
    expect(store.lastEventId).toBe(0)
    // The event panel is scoped to the active Run; run-a events must not leak.
    expect(store.recentEvents).toHaveLength(0)
    expect(calls[1].options.lastEventId).toBeNull()
    store.stop()
    await flushPromises()

    await start('run-a')
    expect(store.lastEventId).toBe(5)
    expect(calls[2].options.lastEventId).toBe(5)
    store.stop()
    await flushPromises()
  })

  it('ignores unknown public events but still advances the cursor', async () => {
    const store = await start()
    calls[0].options.onOpen()
    expect(calls[0].options.onFrame(eventFrame(9, 'future_event', { x: 1 }))).toBe('continue')
    expect(store.lastEventId).toBe(9)
    expect(store.recentEvents).toHaveLength(0)
    store.stop()
    await flushPromises()
  })

  it('records approval_requested only with a valid approval id', async () => {
    const store = await start()
    calls[0].options.onOpen()
    calls[0].options.onFrame(
      eventFrame(6, 'approval_requested', {
        approval_id: '11111111-1111-4111-8111-111111111111',
        tool_name: 'test_approval_tool',
        risk_level: 'medium',
      }),
    )
    expect(store.pendingApprovalId).toBe('11111111-1111-4111-8111-111111111111')
    store.stop()
    await flushPromises()
  })

  it('stops at a terminal event and performs a final REST sync', async () => {
    taskMock.task = { status: 'completed' }
    taskMock.run = { status: 'completed' }
    const store = await start()
    calls[0].options.onOpen()
    expect(calls[0].options.onFrame(eventFrame(7, 'task_completed', { final_answer: 'x' }))).toBe(
      'stop',
    )
    calls[0].resolve('stop')
    await flushPromises()
    expect(store.status).toBe('ended')
    expect(store.terminalSeen).toBe(true)
    expect(taskMock.syncLive).toHaveBeenCalled()
  })

  it('stops without advancing the cursor on invalid JSON', async () => {
    const store = await start()
    calls[0].options.onOpen()
    const action = calls[0].options.onFrame({
      kind: 'event',
      id: '8',
      event: 'step_started',
      data: 'not-json',
      retry: null,
    })
    expect(action).toBe('stop')
    expect(store.status).toBe('unavailable')
    expect(store.lastEventId).toBe(0)
    await vi.waitFor(() => expect(taskMock.syncLive).toHaveBeenCalled())
    store.stop()
    await flushPromises()
  })

  it('stops on an invalid event id without advancing the cursor', async () => {
    const store = await start()
    calls[0].options.onOpen()
    const action = calls[0].options.onFrame({
      kind: 'event',
      id: 'abc',
      event: 'step_started',
      data: '{}',
      retry: null,
    })
    expect(action).toBe('stop')
    expect(store.status).toBe('unavailable')
    expect(store.lastEventId).toBe(0)
    store.stop()
    await flushPromises()
  })

  it('surfaces event_projection_failed and stops auto reconnecting', async () => {
    const store = await start()
    calls[0].options.onOpen()
    const action = calls[0].options.onFrame({
      kind: 'event',
      id: null,
      event: 'error',
      data: JSON.stringify({ error_type: 'event_projection_failed', message: 'bad' }),
      retry: null,
    })
    expect(action).toBe('stop')
    expect(store.status).toBe('projection_error')
    expect(store.projectionFailed).toBe(true)
    await vi.waitFor(() => expect(taskMock.syncLive).toHaveBeenCalled())
    store.stop()
    await flushPromises()
  })

  it('refreshes once on 401 and reconnects with the new token', async () => {
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(401, 'unauthorized')),
    )
    const store = await start()
    await flushPromises()
    expect(auth.refreshSession).toHaveBeenCalledTimes(1)
    expect(calls).toHaveLength(1)
    expect(calls[0].options.token).toBe('token-2')
    expect(store.status).toBe('connecting')
    store.stop()
    await flushPromises()
  })

  it('stops as auth_expired when a second 401 follows a refresh', async () => {
    sseMock.consume
      .mockImplementationOnce(() => Promise.reject(new sseMock.SseHttpError(401, 'unauthorized')))
      .mockImplementationOnce(() => Promise.reject(new sseMock.SseHttpError(401, 'unauthorized')))
    const store = await start()
    await flushPromises()
    await flushPromises()
    expect(auth.refreshSession).toHaveBeenCalledTimes(1)
    expect(store.status).toBe('auth_expired')
    store.stop()
    await flushPromises()
  })

  it('stops auto reconnect on 403/404 without pretending success', async () => {
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(403, 'forbidden')),
    )
    const store = await start()
    await flushPromises()
    expect(store.status).toBe('unavailable')
    expect(store.errorMessage).toContain('无权访问')
    expect(calls).toHaveLength(0)
    store.stop()
    await flushPromises()
  })

  it('treats an SSE-only 404 as a realtime channel fallback, not a missing task', async () => {
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(404, 'not found')),
    )
    const store = await start()
    await flushPromises()
    expect(store.status).toBe('unavailable')
    expect(store.errorMessage).toContain('实时通道暂不可用')
    expect(store.errorMessage).toContain('任务状态不受影响')
    expect(store.errorMessage).not.toContain('执行记录不存在')
    expect(taskMock.syncLive).toHaveBeenCalled()
    expect(taskMock.setRealtimeMode).toHaveBeenLastCalledWith('task-1', 'fallback')
    store.stop()
    await flushPromises()
  })

  it('keeps the resource 404 meaning when REST confirms the task is inaccessible', async () => {
    taskMock.syncLive.mockImplementation(async () => {
      taskMock.taskNotFound = true
      taskMock.task = null
    })
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(404, 'not found')),
    )
    const store = await start()
    await flushPromises()
    await flushPromises()
    expect(store.errorMessage).toContain('执行记录不存在或无权访问')
    expect(store.errorMessage).not.toContain('任务状态不受影响')
    store.stop()
    await flushPromises()
  })

  it('keeps 500 as a retryable reconnect instead of mapping it to 404', async () => {
    vi.useFakeTimers()
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(500, 'server error')),
    )
    const store = useRunStreamStore()
    void store.start({
      taskId: 'task-1',
      runId: 'run-1',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await vi.advanceTimersByTimeAsync(0)
    expect(store.status).toBe('reconnecting')
    expect(store.errorMessage).not.toContain('不存在')
    expect(store.errorMessage).not.toContain('实时通道暂不可用')
    store.stop()
    vi.useRealTimers()
  })

  it('treats a transient network interruption as reconnectable, not a task failure', async () => {
    vi.useFakeTimers()
    sseMock.consume.mockImplementationOnce(() => Promise.reject(new Error('network down')))
    const store = useRunStreamStore()
    void store.start({
      taskId: 'task-1',
      runId: 'run-1',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await vi.advanceTimersByTimeAsync(0)
    expect(store.status).toBe('reconnecting')
    expect(store.errorMessage).toContain('网络连接中断')
    expect(store.errorMessage).not.toContain('执行记录不存在')
    store.stop()
    vi.useRealTimers()
  })

  it('resets a rejected cursor once and reconnects from the beginning', async () => {
    sseMock.consume.mockImplementationOnce(() =>
      Promise.reject(new sseMock.SseHttpError(400, 'invalid cursor')),
    )
    const store = await start()
    await flushPromises()
    expect(calls).toHaveLength(1)
    expect(calls[0].options.lastEventId).toBeNull()
    expect(store.lastEventId).toBe(0)
    store.stop()
    await flushPromises()
  })

  it('refreshes after token_expired and reconnects with the same cursor', async () => {
    const store = await start()
    calls[0].options.onOpen()
    calls[0].options.onFrame(eventFrame(4, 'step_started', { step_id: 's' }))
    expect(calls[0].options.onFrame({ kind: 'comment', comment: 'token_expired' })).toBe(
      'reconnect',
    )
    calls[0].resolve('reconnect')
    await flushPromises()
    expect(auth.refreshSession).toHaveBeenCalledTimes(1)
    expect(calls).toHaveLength(2)
    expect(calls[1].options.token).toBe('token-2')
    expect(calls[1].options.lastEventId).toBe(4)
    store.stop()
    await flushPromises()
  })

  it('bounds repeated token_expired refreshes instead of looping forever', async () => {
    const store = await start()
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const call = calls[calls.length - 1]
      call.options.onOpen()
      expect(call.options.onFrame({ kind: 'comment', comment: 'token_expired' })).toBe('reconnect')
      call.resolve('reconnect')
      await flushPromises()
    }

    expect(auth.refreshSession).toHaveBeenCalledTimes(2)
    expect(store.status).toBe('auth_expired')
  })

  it('pauses on hidden and reconnects on visible', async () => {
    const store = await start()
    calls[0].options.onOpen()
    Object.defineProperty(document, 'hidden', { configurable: true, value: true })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(store.status).toBe('paused')
    expect(calls[0].options.signal.aborted).toBe(true)

    Object.defineProperty(document, 'hidden', { configurable: true, value: false })
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(calls).toHaveLength(2)
    store.stop()
    await flushPromises()
  })

  it('aborts the old connection on manual retry and ignores its late frames', async () => {
    const store = await start()
    calls[0].options.onOpen()
    expect(calls[0].options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))).toBe(
      'continue',
    )
    const first = calls[0]

    void store.retryNow()
    await flushPromises()

    expect(first.options.signal.aborted).toBe(true)
    expect(calls).toHaveLength(2)
    // 旧连接已换代：迟到帧必须被拒绝，不能推进游标或生成展示事件。
    expect(first.options.onFrame(eventFrame(6, 'step_started', { step_id: 'late' }))).toBe('stop')
    expect(store.lastEventId).toBe(5)
    expect(store.recentEvents.map((event) => event.id)).toEqual([5])

    store.stop()
    await flushPromises()
  })

  it('does not reset the reconnect budget on heartbeats alone', async () => {
    vi.useFakeTimers()
    const store = useRunStreamStore()
    void store.start({
      taskId: 'task-1',
      runId: 'run-1',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await vi.advanceTimersByTimeAsync(0)

    for (let attempt = 0; attempt < 8; attempt += 1) {
      const call = calls[calls.length - 1]
      if (!call) {
        break
      }
      call.options.onOpen()
      call.options.onFrame({ kind: 'comment', comment: 'heartbeat' })
      call.resolve('eof')
      await vi.advanceTimersByTimeAsync(20_000)
    }

    expect(store.status).toBe('unavailable')
    expect(calls.length).toBeLessThanOrEqual(7)
    vi.useRealTimers()
  })

  it('keeps bounded REST recovery when the terminal sync cannot confirm yet', async () => {
    vi.useFakeTimers()
    taskMock.task = { status: 'running' }
    taskMock.run = { status: 'running' }
    const store = useRunStreamStore()
    void store.start({
      taskId: 'task-1',
      runId: 'run-1',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await vi.advanceTimersByTimeAsync(0)

    const call = calls[0]
    call.options.onOpen()
    expect(call.options.onFrame(eventFrame(7, 'task_completed', {}))).toBe('stop')
    call.resolve('stop')
    await vi.advanceTimersByTimeAsync(2_000)

    // The event said terminal, but authoritative REST has not confirmed it yet:
    // never claim "ended"; stay recoverable through bounded REST refresh.
    expect(store.terminalSeen).toBe(true)
    expect(store.status).toBe('unavailable')
    expect(taskMock.setRealtimeMode).toHaveBeenLastCalledWith('task-1', 'fallback')
    expect(taskMock.syncLive.mock.calls.length).toBeGreaterThan(1)
    vi.useRealTimers()
  })

  it('stops immediately when the user logs out', async () => {
    const store = await start()
    calls[0].options.onOpen()
    auth.accessToken = null
    await flushPromises()
    expect(store.status).toBe('idle')
    expect(calls[0].options.signal.aborted).toBe(true)
  })

  it('drops stream identity on logout even after a manual stop', async () => {
    const store = await start('run-1')
    store.stop()
    await flushPromises()
    expect(store.status).toBe('idle')

    auth.clear()
    await flushPromises()

    expect(store.taskId).toBeNull()
    expect(store.runId).toBeNull()
    expect(store.recentEvents).toEqual([])
  })
})

describe('run stream generation and run context', () => {
  it('does not let a stale terminal sync close a newly selected run', async () => {
    const store = await start('run-a')
    const first = calls[0]
    first.options.onOpen()

    let releaseSync!: () => void
    taskMock.syncLive.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          releaseSync = resolve
        }),
    )
    expect(first.options.onFrame(eventFrame(1, 'task_completed', {}))).toBe('stop')
    first.resolve('stop')
    await flushPromises()

    void store.start({
      taskId: 'task-1',
      runId: 'run-b',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await flushPromises()
    const second = calls.at(-1)
    expect(second).toBeDefined()
    second?.options.onOpen()
    expect(store.runId).toBe('run-b')
    expect(store.status).toBe('live')

    releaseSync()
    await flushPromises()

    expect(store.runId).toBe('run-b')
    expect(store.status).toBe('live')
    expect(second?.options.signal.aborted).toBe(false)
    store.stop()
    await flushPromises()
  })

  it('does not let a stale loop clear the new connection controller', async () => {
    const store = await start('run-a')
    expect(calls).toHaveLength(1)

    // stopInternal() aborts run-a synchronously, then the new loop installs its
    // controller before run-a's abort continuation reaches finally.
    void store.start({
      taskId: 'task-1',
      runId: 'run-b',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await flushPromises()
    const second = calls.at(-1)
    expect(second).toBeDefined()
    expect(second?.options.signal.aborted).toBe(false)

    store.stop()
    await flushPromises()
    expect(second?.options.signal.aborted).toBe(true)
  })

  it('clears visible events and cursor when selecting a terminal run', async () => {
    const store = await start('run-a')
    const call = calls[0]
    call.options.onOpen()
    expect(call.options.onFrame(eventFrame(5, 'step_started', { step_id: 's' }))).toBe('continue')
    expect(store.recentEvents).toHaveLength(1)
    expect(store.lastEventId).toBe(5)

    store.showTerminalRun({ taskId: 'task-1', runId: 'run-terminal' })

    expect(store.runId).toBe('run-terminal')
    expect(store.status).toBe('ended')
    expect(store.recentEvents).toEqual([])
    expect(store.lastEventId).toBe(0)
    expect(store.lastEventName).toBeNull()
    expect(store.pendingApprovalId).toBeNull()
    expect(call.options.signal.aborted).toBe(true)

    void store.start({
      taskId: 'task-1',
      runId: 'run-c',
      taskStatus: 'running',
      runStatus: 'running',
    })
    await flushPromises()
    expect(calls.at(-1)?.options.lastEventId).toBeNull()
    store.stop()
    await flushPromises()
  })
})

describe('run stream history expiration', () => {
  it('stops reconnecting, clears the unreliable cache and falls back to REST', async () => {
    const store = await start()
    calls[0]?.options.onOpen()
    const action = calls[0]?.options.onFrame(eventFrame(9, 'history_expired', { floor: 12 }))
    expect(action).toBe('stop')
    expect(store.status).toBe('history_expired')
    expect(store.recentEvents).toHaveLength(0)
    expect(store.lastEventId).toBe(0)
    expect(store.errorMessage).toContain('历史执行事件已过期')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(taskMock.syncLive).toHaveBeenCalled()
  })
})
