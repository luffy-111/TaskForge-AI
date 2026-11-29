/**
 * SSE Transport：Fetch + ReadableStream。
 *
 * 原生 EventSource 无法携带 Authorization 头，因此这里显式读取流。令牌只放
 * 请求头，绝不放 URL、Last-Event-ID 或存储；任何日志与错误都不包含完整头。
 */

import { API_BASE_URL } from '@/api/client'
import { SseParser, SseProtocolError, type SseFrame } from '@/lib/sse/parser'

const MAX_ERROR_BODY_BYTES = 4096
const MAX_ERROR_BODY_CHARS = 4096

export type SseFrameAction = 'continue' | 'reconnect' | 'stop'
export type SseCloseReason = 'eof' | 'reconnect' | 'stop'

export class SseHttpError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'SseHttpError'
    this.status = status
  }
}

export class SseAbortError extends Error {
  constructor() {
    super('SSE 连接已取消')
    this.name = 'SseAbortError'
  }
}

export interface SseStreamOptions {
  runId: string
  token: string
  lastEventId: number | null
  signal: AbortSignal
  onOpen: () => void
  onFrame: (frame: SseFrame) => SseFrameAction
}

function streamUrl(runId: string): string {
  return `${API_BASE_URL}/runs/${encodeURIComponent(runId)}/stream`
}

async function readErrorMessage(response: Response): Promise<string> {
  const fallback = `实时连接失败（HTTP ${response.status}）`
  if (!response.body) {
    return fallback
  }
  try {
    // 错误体也必须限流读取并释放连接，不能把任意大小的响应整个读进内存。
    const reader = response.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let text = ''
    let bytes = 0
    try {
      while (bytes < MAX_ERROR_BODY_BYTES) {
        const chunk = await reader.read()
        if (chunk.done) {
          break
        }
        bytes += chunk.value.byteLength
        text += decoder.decode(chunk.value, { stream: true })
      }
    } finally {
      await reader.cancel().catch(() => undefined)
      reader.releaseLock()
    }
    text = (text + decoder.decode()).slice(0, MAX_ERROR_BODY_CHARS)
    if (!text) {
      return fallback
    }
    try {
      const parsed: unknown = JSON.parse(text)
      if (parsed !== null && typeof parsed === 'object') {
        const message = (parsed as { message?: unknown }).message
        if (typeof message === 'string' && message.trim()) {
          return message.trim()
        }
      }
    } catch {
      // 非 JSON 错误体只使用状态码，不回显原始内容。
    }
    return fallback
  } catch {
    return fallback
  }
}

/**
 * 建立一次 SSE 连接并消费到 EOF / 主动重连 / 主动停止。
 * 调用方负责重连、游标与认证刷新；本函数不重试。
 */
export async function consumeSseStream(options: SseStreamOptions): Promise<SseCloseReason> {
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    Authorization: `Bearer ${options.token}`,
    'Cache-Control': 'no-cache',
  }
  if (options.lastEventId !== null && options.lastEventId > 0) {
    headers['Last-Event-ID'] = String(options.lastEventId)
  }

  let response: Response
  try {
    response = await fetch(streamUrl(options.runId), {
      method: 'GET',
      headers,
      cache: 'no-store',
      credentials: 'omit',
      redirect: 'error',
      signal: options.signal,
    })
  } catch (cause) {
    if (options.signal.aborted) {
      throw new SseAbortError()
    }
    throw cause
  }

  if (!response.ok) {
    throw new SseHttpError(response.status, await readErrorMessage(response))
  }
  const contentType = response.headers.get('content-type') ?? ''
  if (!contentType.toLowerCase().includes('text/event-stream')) {
    await response.body?.cancel().catch(() => undefined)
    throw new SseProtocolError('实时连接返回了非 SSE 内容')
  }
  if (!response.body) {
    throw new SseProtocolError('实时连接没有可读取的响应体')
  }

  options.onOpen()
  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  const parser = new SseParser()
  let closed = false
  let reason: SseCloseReason | null = null

  const abortReader = (): void => {
    void reader.cancel().catch(() => undefined)
  }
  options.signal.addEventListener('abort', abortReader, { once: true })

  try {
    while (reason === null) {
      let chunk: ReadableStreamReadResult<Uint8Array>
      try {
        chunk = await reader.read()
      } catch (cause) {
        if (options.signal.aborted) {
          throw new SseAbortError()
        }
        throw cause
      }
      if (chunk.done) {
        closed = true
        break
      }
      const frames = parser.feed(decoder.decode(chunk.value, { stream: true }))
      for (const frame of frames) {
        const action = options.onFrame(frame)
        if (action !== 'continue') {
          reason = action
          break
        }
      }
    }
    if (reason === null) {
      const tail = decoder.decode()
      if (tail) {
        for (const frame of parser.feed(tail)) {
          const action = options.onFrame(frame)
          if (action !== 'continue') {
            reason = action
            break
          }
        }
      }
      parser.end()
      return 'eof'
    }
    return reason
  } finally {
    options.signal.removeEventListener('abort', abortReader)
    if (!closed) {
      void reader.cancel().catch(() => undefined)
    }
    reader.releaseLock()
  }
}
