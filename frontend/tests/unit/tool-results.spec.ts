import { describe, expect, it } from 'vitest'
import { groupToolResults, toolCallAttempts } from '@/lib/toolResults'
import type { ToolCall, ToolResult } from '@/types/api'

function call(id: string, overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: `logical-${id}`,
    status: 'completed',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: { expression: '1+1' },
    started_at: '2026-11-29T06:00:00Z',
    completed_at: '2026-11-29T06:00:01Z',
    ...overrides,
  }
}

function result(
  id: string,
  callId: string,
  attempt: number,
  overrides: Partial<ToolResult> = {},
): ToolResult {
  return {
    id,
    tool_call_id: callId,
    attempt_number: attempt,
    outcome: 'succeeded',
    output: { value: 2 },
    error_type: null,
    error_message: null,
    execution_time_ms: 12,
    created_at: `2026-11-29T06:00:0${attempt}Z`,
    ...overrides,
  }
}

describe('tool result association', () => {
  it('associates results only by tool_call_id and keeps every attempt', () => {
    const calls = [call('call-1')]
    const results = [
      result('r2', 'call-1', 2, { outcome: 'succeeded', output: { value: 2 } }),
      result('r1', 'call-1', 1, { outcome: 'failed', error_type: 'tool_timeout' }),
    ]
    const grouped = groupToolResults(calls, results)
    expect(grouped.items).toHaveLength(1)
    expect(grouped.items[0]?.results.map((item) => item.attempt_number)).toEqual([1, 2])
    expect(grouped.items[0]?.latest?.id).toBe('r2')
    expect(grouped.orphanResults).toEqual([])
  })

  it('keeps repeated calls to the same tool separate', () => {
    const calls = [call('call-1'), call('call-2')]
    const results = [result('r1', 'call-1', 1), result('r2', 'call-2', 1)]
    const grouped = groupToolResults(calls, results)
    expect(grouped.items.map((item) => item.call.id)).toEqual(['call-1', 'call-2'])
    expect(grouped.items[0]?.results[0]?.id).toBe('r1')
    expect(grouped.items[1]?.results[0]?.id).toBe('r2')
  })

  it('surfaces orphan results instead of guessing a call by tool name', () => {
    const calls = [call('call-1')]
    const results = [result('r2', 'call-missing', 1)]
    const grouped = groupToolResults(calls, results)
    expect(grouped.items[0]?.results).toEqual([])
    expect(grouped.orphanResults.map((item) => item.id)).toEqual(['r2'])
  })

  it('computes attempt counts from real results when available', () => {
    const target = call('call-1', { retry_count: 0 })
    expect(toolCallAttempts(target, [])).toBe(1)
    expect(toolCallAttempts(target, [result('r1', 'call-1', 1), result('r2', 'call-1', 2)])).toBe(2)
  })
})
