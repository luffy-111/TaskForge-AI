import { describe, expect, it } from 'vitest'
import {
  parseFinalAnswer,
  passedCheckCount,
  verificationStatusLabel,
  verificationTone,
} from '@/lib/finalAnswer'
import { STRUCTURED_ANSWER, STRUCTURED_RAW } from '../fixtures/structured-answer'

describe('parseFinalAnswer', () => {
  it('parses the real Finalize JSON schema without changing values', () => {
    const parsed = parseFinalAnswer(STRUCTURED_RAW)
    expect(parsed).not.toBeNull()
    expect(parsed?.stage).toBe('03-c-verified')
    expect(parsed?.verification.status).toBe('passed')
    expect(parsed?.verification.answerBasis).toEqual(['calculator 的真实持久化结果为 5187。'])
    expect(parsed?.verification.checks).toHaveLength(2)
    expect(passedCheckCount(parsed?.verification.checks ?? [])).toBe(2)
    expect(parsed?.completedSteps[0]?.toolName).toBe('calculator')
    expect(parsed?.toolResults[0]?.data).toEqual({ value: 5187 })
  })

  it('returns null for invalid JSON, arrays and unknown schemas', () => {
    expect(parseFinalAnswer(null)).toBeNull()
    expect(parseFinalAnswer('')).toBeNull()
    expect(parseFinalAnswer('not json')).toBeNull()
    expect(parseFinalAnswer('[]')).toBeNull()
    expect(parseFinalAnswer('{"value":5187}')).toBeNull()
    expect(parseFinalAnswer('{"verification":{}}')).toBeNull()
    // Real Finalize can truncate oversized answers; the partial JSON must fall back
    // to safe text instead of being presented as a structured result.
    expect(parseFinalAnswer('{"stage":"03-c-verified","verification":{"status":')).toBeNull()
    expect(
      parseFinalAnswer(JSON.stringify({ verification: { summary: '只有摘要' } })),
    ).not.toBeNull()
  })

  it('filters malformed fields instead of throwing', () => {
    const parsed = parseFinalAnswer(
      JSON.stringify({
        verification: {
          status: 'failed',
          summary: 123,
          unmet_criteria: ['缺少证据', 9, null],
          answer_basis: 'not-an-array',
          checks: [{ code: 'x' }, { code: 'ok', passed: false, message: '未通过' }, null],
          evidence: [{ kind: 'step' }, { kind: 'tool_result', id: 'abc' }],
        },
        completed_steps: [null, { name: '步骤', status: 'failed' }],
        tool_results: [{ tool_name: 'calculator', attempt_number: 'one' }],
        acceptance_criteria: ['条件', false],
      }),
    )
    expect(parsed?.verification.summary).toBe('')
    expect(parsed?.verification.unmetCriteria).toEqual(['缺少证据'])
    expect(parsed?.verification.answerBasis).toEqual([])
    expect(parsed?.verification.checks).toEqual([{ code: 'ok', passed: false, message: '未通过' }])
    expect(parsed?.verification.evidence).toEqual([{ kind: 'tool_result', id: 'abc' }])
    expect(parsed?.completedSteps).toEqual([
      { id: null, name: '步骤', status: 'failed', toolName: null, output: null },
    ])
    expect(parsed?.toolResults[0]?.attemptNumber).toBeNull()
    expect(parsed?.acceptanceCriteria).toEqual(['条件'])
  })

  it('keeps the original fixture values intact', () => {
    expect(parseFinalAnswer(STRUCTURED_RAW)?.completedSteps[0]?.output).toEqual(
      STRUCTURED_ANSWER.completed_steps[0].output,
    )
  })
})

describe('verification labels', () => {
  it('maps real verification statuses to product labels and tones', () => {
    expect(verificationStatusLabel('passed')).toBe('验证通过')
    expect(verificationStatusLabel('target_achieved')).toBe('验证通过')
    expect(verificationStatusLabel('failed')).toBe('验证未通过')
    expect(verificationStatusLabel('blocked')).toBe('执行受阻')
    expect(verificationStatusLabel('custom_status')).toBe('custom_status')
    expect(verificationTone('passed')).toBe('success')
    expect(verificationTone('failed')).toBe('destructive')
    expect(verificationTone('blocked')).toBe('warning')
  })
})

describe('multi-tool and multi-step structured answers', () => {
  it('keeps every completed step and tool result without rewriting evidence', () => {
    const raw = JSON.stringify({
      stage: '03-c-verified',
      objective: '多工具验收',
      verification: {
        status: 'passed',
        summary: '两种工具证据一致',
        unmet_criteria: [],
        answer_basis: ['calculator 与时钟结果均为真实持久化证据'],
        checks: [{ code: 'tool_evidence_complete', passed: true, message: 'ok' }],
        evidence: [
          { kind: 'step', id: 'step-calc' },
          { kind: 'tool_result', id: 'result-calc' },
          { kind: 'tool_result', id: 'result-clock' },
        ],
      },
      acceptance_criteria: ['结果 5187', '时间来自工具'],
      completed_steps: [
        {
          id: 'calc',
          name: '计算',
          status: 'completed',
          tool_name: 'calculator',
          output: { value: 5187 },
        },
        {
          id: 'clock',
          name: '取时间',
          status: 'completed',
          tool_name: 'get_current_time',
          output: { timezone: 'UTC' },
        },
        {
          id: 'summary',
          name: '总结',
          status: 'completed',
          tool_name: null,
          output: { type: 'reasoning' },
        },
      ],
      tool_results: [
        { tool_name: 'calculator', outcome: 'succeeded', attempt_number: 1, data: { value: 5187 } },
        {
          tool_name: 'get_current_time',
          outcome: 'succeeded',
          attempt_number: 2,
          data: { timezone: 'UTC' },
        },
      ],
    })
    const parsed = parseFinalAnswer(raw)
    expect(parsed?.completedSteps.map((step) => step.id)).toEqual(['calc', 'clock', 'summary'])
    expect(parsed?.toolResults.map((item) => item.toolName)).toEqual([
      'calculator',
      'get_current_time',
    ])
    expect(parsed?.toolResults[1]?.attemptNumber).toBe(2)
    expect(parsed?.toolResults[0]?.data).toEqual({ value: 5187 })
    expect(parsed?.verification.evidence).toHaveLength(3)
  })

  it('does not invent a structured answer for failed, cancelled or truncated payloads', () => {
    expect(parseFinalAnswer('')).toBeNull()
    expect(
      parseFinalAnswer('{"stage":"03-c-verified","verification":{"status":"passed"}'),
    ).toBeNull()
    expect(
      parseFinalAnswer(JSON.stringify({ verification: { summary: '执行失败' } }))?.verification
        .status,
    ).toBe('unknown')
  })
})
