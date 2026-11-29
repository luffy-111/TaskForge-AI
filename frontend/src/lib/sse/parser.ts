/**
 * 标准 text/event-stream 增量解析器。
 *
 * 只负责协议分帧，不解释业务事件。网络分片、UTF-8 解码由 Transport 负责；
 * 本模块保证 LF / CRLF、多行 data、注释、retry、同一 Chunk 多事件与单事件
 * 跨 Chunk 都按标准 SSE 语义处理。
 */

export const MAX_SSE_EVENT_CHARS = 64 * 1024
export const MAX_SSE_BUFFER_CHARS = 128 * 1024

export type SseFrame =
  | { kind: 'event'; id: string | null; event: string | null; data: string; retry: number | null }
  | { kind: 'comment'; comment: string }
  | { kind: 'retry'; retry: number }

export class SseProtocolError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'SseProtocolError'
  }
}

export class SseParser {
  private buffer = ''
  private started = false
  private id: string | null = null
  private eventName: string | null = null
  private dataLines: string[] = []
  private commentLines: string[] = []
  private retry: number | null = null

  /** 追加一个已解码的文本分片，返回本次可交付的完整帧。 */
  feed(chunk: string): SseFrame[] {
    if (!this.started) {
      this.started = true
      if (chunk.startsWith('﻿')) {
        chunk = chunk.slice(1)
      }
    }
    this.buffer += chunk
    const frames: SseFrame[] = []
    let newline = this.buffer.indexOf('\n')
    while (newline >= 0) {
      let line = this.buffer.slice(0, newline)
      this.buffer = this.buffer.slice(newline + 1)
      if (line.endsWith('\r')) {
        line = line.slice(0, -1)
      }
      this.consumeLine(line, frames)
      newline = this.buffer.indexOf('\n')
    }
    if (this.buffer.length > MAX_SSE_BUFFER_CHARS) {
      throw new SseProtocolError('SSE 行缓冲超过上限')
    }
    return frames
  }

  /**
   * 流自然结束。按 SSE 规范丢弃没有空行结尾的未完成事件，
   * 绝不把半个事件当作完整业务事件。
   */
  end(): SseFrame[] {
    this.reset()
    this.buffer = ''
    this.started = false
    return []
  }

  private consumeLine(line: string, frames: SseFrame[]): void {
    if (line === '') {
      this.dispatch(frames)
      return
    }
    if (line.startsWith(':')) {
      this.commentLines.push(line.slice(1).trimStart())
      return
    }
    const colon = line.indexOf(':')
    const field = colon >= 0 ? line.slice(0, colon) : line
    let value = colon >= 0 ? line.slice(colon + 1) : ''
    if (value.startsWith(' ')) {
      value = value.slice(1)
    }
    switch (field) {
      case 'id':
        this.id = value
        break
      case 'event':
        this.eventName = value
        break
      case 'data':
        this.dataLines.push(value)
        break
      case 'retry':
        if (/^[0-9]{1,9}$/.test(value)) {
          this.retry = Number(value)
        }
        break
      default:
        // 未知字段按 SSE 规范忽略。
        break
    }
  }

  private dispatch(frames: SseFrame[]): void {
    const hasEvent = this.dataLines.length > 0 || this.eventName !== null || this.id !== null
    if (hasEvent) {
      const data = this.dataLines.join('\n')
      if (data.length > MAX_SSE_EVENT_CHARS) {
        throw new SseProtocolError('SSE 事件数据超过上限')
      }
      frames.push({
        kind: 'event',
        id: this.id,
        event: this.eventName,
        data,
        retry: this.retry,
      })
    } else if (this.commentLines.length > 0) {
      frames.push({ kind: 'comment', comment: this.commentLines.join('\n') })
    } else if (this.retry !== null) {
      frames.push({ kind: 'retry', retry: this.retry })
    }
    this.reset()
  }

  private reset(): void {
    this.id = null
    this.eventName = null
    this.dataLines = []
    this.commentLines = []
    this.retry = null
  }
}
