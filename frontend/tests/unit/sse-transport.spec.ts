import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  SseAbortError,
  SseHttpError,
  SseTimeoutError,
  consumeSseStream,
  type SseStreamOptions,
} from '@/lib/sse/transport'
import { SseProtocolError } from '@/lib/sse/parser'

function streamFrom(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk)
      }
      controller.close()
    },
  })
}

function baseOptions(overrides: Partial<SseStreamOptions> = {}): SseStreamOptions {
  return {
    runId: 'run-1',
    token: 'secret-token',
    lastEventId: null,
    signal: new AbortController().signal,
    onOpen: vi.fn(),
    onFrame: vi.fn(() => 'continue' as const),
    ...overrides,
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('consumeSseStream', () => {
  it('sends Authorization and Last-Event-ID only in headers', async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(streamFrom([new TextEncoder().encode('id: 3\ndata: x\n\n')]), {
          status: 200,
          headers: { 'content-type': 'text/event-stream' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const options = baseOptions({ lastEventId: 2 })
    await consumeSseStream(options)

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/v1/runs/run-1/stream')
    expect(url).not.toContain('secret-token')
    const headers = init.headers as Record<string, string>
    expect(headers.Authorization).toBe('Bearer secret-token')
    expect(headers['Last-Event-ID']).toBe('2')
    expect(options.onOpen).toHaveBeenCalled()
    expect(options.onFrame).toHaveBeenCalledWith({
      kind: 'event',
      id: '3',
      event: null,
      data: 'x',
      retry: null,
    })
  })

  it('omits Last-Event-ID for the initial cursor', async () => {
    const fetchMock = vi.fn(
      async () =>
        new Response(streamFrom([]), {
          status: 200,
          headers: { 'content-type': 'text/event-stream' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)
    await consumeSseStream(baseOptions())
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect((init.headers as Record<string, string>)['Last-Event-ID']).toBeUndefined()
  })

  it('decodes a multi-byte UTF-8 character split across chunks', async () => {
    const encoded = new TextEncoder().encode('data: 你好\n\n')
    const split = 9 // 位于“你”的三字节序列中间
    const frames: unknown[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(streamFrom([encoded.slice(0, split), encoded.slice(split)]), {
            status: 200,
            headers: { 'content-type': 'text/event-stream' },
          }),
      ),
    )
    await consumeSseStream(
      baseOptions({
        onFrame: (frame) => {
          frames.push(frame)
          return 'continue'
        },
      }),
    )
    expect(frames).toEqual([{ kind: 'event', id: null, event: null, data: '你好', retry: null }])
  })

  it('stops reading when the frame handler asks to stop', async () => {
    const onFrame = vi.fn(() => 'stop' as const)
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            streamFrom([new TextEncoder().encode('id: 1\ndata: a\n\nid: 2\ndata: b\n\n')]),
            { status: 200, headers: { 'content-type': 'text/event-stream' } },
          ),
      ),
    )
    const reason = await consumeSseStream(baseOptions({ onFrame }))
    expect(reason).toBe('stop')
    expect(onFrame).toHaveBeenCalledTimes(1)
  })

  it('maps non-2xx responses to SseHttpError without leaking the token', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(JSON.stringify({ code: 40101, message: '未认证' }), {
            status: 401,
            headers: { 'content-type': 'application/json' },
          }),
      ),
    )
    await expect(consumeSseStream(baseOptions())).rejects.toMatchObject({
      name: 'SseHttpError',
      status: 401,
      message: '未认证',
    })
    await expect(consumeSseStream(baseOptions())).rejects.not.toThrow(/secret-token/)
  })

  it('rejects a non-SSE content type', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('not sse', { status: 200 })),
    )
    await expect(consumeSseStream(baseOptions())).rejects.toBeInstanceOf(SseProtocolError)
  })

  it('cancels and releases the reader when the signal aborts mid-stream', async () => {
    let cancelled = false
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(': heartbeat\n\n'))
      },
      cancel() {
        cancelled = true
      },
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(stream, {
            status: 200,
            headers: { 'content-type': 'text/event-stream' },
          }),
      ),
    )
    const controller = new AbortController()
    const onOpen = vi.fn()
    const promise = consumeSseStream(baseOptions({ signal: controller.signal, onOpen }))
    await vi.waitFor(() => expect(onOpen).toHaveBeenCalled())
    controller.abort()
    await expect(promise).resolves.toBe('eof')
    expect(cancelled).toBe(true)
  })

  it('exposes the error class for callers', () => {
    expect(new SseHttpError(429, 'busy').status).toBe(429)
  })
})

function abortableStream(signal: AbortSignal, first?: Uint8Array): ReadableStream<Uint8Array> {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      if (first) {
        controller.enqueue(first)
      }
      signal.addEventListener(
        'abort',
        () => {
          try {
            controller.error(new DOMException('Aborted', 'AbortError'))
          } catch {
            // Stream already closed/cancelled.
          }
        },
        { once: true },
      )
    },
    pull: () => new Promise<void>(() => undefined),
  })
}

describe('consumeSseStream timeouts', () => {
  it('aborts a connection that never produces a body byte', async () => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async (_url: string, init: RequestInit) =>
          new Response(abortableStream(init.signal as AbortSignal), {
            status: 200,
            headers: { 'content-type': 'text/event-stream' },
          }),
      ),
    )
    const promise = consumeSseStream(baseOptions({ connectTimeoutMs: 50, idleTimeoutMs: 500 }))
    promise.catch(() => undefined)
    await vi.advanceTimersByTimeAsync(50)
    await expect(promise).rejects.toBeInstanceOf(SseTimeoutError)
    vi.useRealTimers()
  })

  it('aborts after an idle window once the stream is open', async () => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async (_url: string, init: RequestInit) =>
          new Response(
            abortableStream(
              init.signal as AbortSignal,
              new TextEncoder().encode(': heartbeat\n\n'),
            ),
            { status: 200, headers: { 'content-type': 'text/event-stream' } },
          ),
      ),
    )
    const promise = consumeSseStream(baseOptions({ connectTimeoutMs: 500, idleTimeoutMs: 100 }))
    promise.catch(() => undefined)
    await vi.advanceTimersByTimeAsync(100)
    await expect(promise).rejects.toBeInstanceOf(SseTimeoutError)
    vi.useRealTimers()
  })

  it('lets heartbeat bytes keep the connection alive', async () => {
    vi.useFakeTimers()
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    const external = new AbortController()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async (_url: string, init: RequestInit) =>
          new Response(
            new ReadableStream<Uint8Array>({
              start(controller) {
                streamController = controller
                controller.enqueue(new TextEncoder().encode(': heartbeat\n\n'))
                ;(init.signal as AbortSignal).addEventListener(
                  'abort',
                  () => {
                    try {
                      controller.error(new DOMException('Aborted', 'AbortError'))
                    } catch {
                      // Already closed.
                    }
                  },
                  { once: true },
                )
              },
              pull: () => new Promise<void>(() => undefined),
            }),
            { status: 200, headers: { 'content-type': 'text/event-stream' } },
          ),
      ),
    )
    const promise = consumeSseStream(
      baseOptions({
        signal: external.signal,
        connectTimeoutMs: 500,
        idleTimeoutMs: 100,
      }),
    )
    let settled = false
    void promise.then(
      () => {
        settled = true
      },
      () => {
        settled = true
      },
    )
    await vi.advanceTimersByTimeAsync(80)
    streamController.enqueue(new TextEncoder().encode(': heartbeat\n\n'))
    await vi.advanceTimersByTimeAsync(80)
    expect(settled).toBe(false)
    external.abort()
    await expect(promise).rejects.toBeInstanceOf(SseAbortError)
    vi.useRealTimers()
  })

  it('does not let an old timeout abort a later connection', async () => {
    vi.useFakeTimers()
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async (_url: string, init: RequestInit) =>
          new Response(abortableStream(init.signal as AbortSignal), {
            status: 200,
            headers: { 'content-type': 'text/event-stream' },
          }),
      ),
    )
    const first = consumeSseStream(baseOptions({ connectTimeoutMs: 50 }))
    first.catch(() => undefined)
    await vi.advanceTimersByTimeAsync(10)
    const second = consumeSseStream(baseOptions({ connectTimeoutMs: 500, idleTimeoutMs: 500 }))
    let secondSettled = false
    void second.then(
      () => {
        secondSettled = true
      },
      () => {
        secondSettled = true
      },
    )
    second.catch(() => undefined)
    await vi.advanceTimersByTimeAsync(50)
    await expect(first).rejects.toBeInstanceOf(SseTimeoutError)
    expect(secondSettled).toBe(false)
    vi.useRealTimers()
  })
})

describe('consumeSseStream already-aborted signal', () => {
  it('rejects before opening a fetch', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const controller = new AbortController()
    controller.abort()
    await expect(
      consumeSseStream(baseOptions({ signal: controller.signal })),
    ).rejects.toBeInstanceOf(SseAbortError)
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
