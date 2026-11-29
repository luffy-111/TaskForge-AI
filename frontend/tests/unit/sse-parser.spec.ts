import { describe, expect, it } from 'vitest'
import { SseParser, SseProtocolError } from '@/lib/sse/parser'

describe('SseParser', () => {
  it('parses id, event and data', () => {
    const parser = new SseParser()
    expect(parser.feed('id: 7\nevent: step_started\ndata: {"a":1}\n\n')).toEqual([
      { kind: 'event', id: '7', event: 'step_started', data: '{"a":1}', retry: null },
    ])
  })

  it('joins multi-line data with newlines', () => {
    const parser = new SseParser()
    const frames = parser.feed('data: line1\ndata: line2\n\n')
    expect(frames).toEqual([
      { kind: 'event', id: null, event: null, data: 'line1\nline2', retry: null },
    ])
  })

  it('handles CRLF line endings', () => {
    const parser = new SseParser()
    const frames = parser.feed('id: 3\r\nevent: ping\r\ndata: x\r\n\r\n')
    expect(frames).toEqual([{ kind: 'event', id: '3', event: 'ping', data: 'x', retry: null }])
  })

  it('emits comments and retry frames', () => {
    const parser = new SseParser()
    expect(parser.feed(': heartbeat\n\n')).toEqual([{ kind: 'comment', comment: 'heartbeat' }])
    expect(parser.feed('retry: 2500\n\n')).toEqual([{ kind: 'retry', retry: 2500 }])
  })

  it('parses multiple events in one chunk', () => {
    const parser = new SseParser()
    const frames = parser.feed('id: 1\ndata: a\n\nid: 2\ndata: b\n\n')
    expect(frames.map((frame) => (frame.kind === 'event' ? frame.id : null))).toEqual(['1', '2'])
  })

  it('parses one event across multiple chunks', () => {
    const parser = new SseParser()
    expect(parser.feed('id: 9\nevent: step_')).toEqual([])
    expect(parser.feed('started\ndata: {"x":')).toEqual([])
    expect(parser.feed('1}\n\n')).toEqual([
      { kind: 'event', id: '9', event: 'step_started', data: '{"x":1}', retry: null },
    ])
  })

  it('strips a leading BOM', () => {
    const parser = new SseParser()
    expect(parser.feed('﻿id: 1\ndata: x\n\n')).toEqual([
      { kind: 'event', id: '1', event: null, data: 'x', retry: null },
    ])
  })

  it('keeps event fields with a retry value', () => {
    const parser = new SseParser()
    expect(parser.feed('retry: 1000\nid: 4\ndata: x\n\n')).toEqual([
      { kind: 'event', id: '4', event: null, data: 'x', retry: 1000 },
    ])
  })

  it('discards an incomplete event at natural EOF', () => {
    const parser = new SseParser()
    expect(parser.feed('id: 1\ndata: partial')).toEqual([])
    expect(parser.end()).toEqual([])
    expect(parser.feed('id: 2\ndata: next\n\n')).toEqual([
      { kind: 'event', id: '2', event: null, data: 'next', retry: null },
    ])
  })

  it('rejects unbounded event data', () => {
    const parser = new SseParser()
    const huge = 'x'.repeat(64 * 1024 + 1)
    expect(() => parser.feed(`data: ${huge}\n\n`)).toThrow(SseProtocolError)
  })

  it('rejects an unbounded line buffer', () => {
    const parser = new SseParser()
    expect(() => parser.feed('data: ' + 'x'.repeat(128 * 1024 + 1))).toThrow(SseProtocolError)
  })
})
