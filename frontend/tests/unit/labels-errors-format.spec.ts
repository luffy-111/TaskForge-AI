import { describe, expect, it } from 'vitest'
import {
  APPROVAL_STATUS_LABELS,
  RISK_LEVEL_LABELS,
  TASK_STATUS_LABELS,
  stepStatusLabel,
  taskStatusLabel,
  toolStatusLabel,
} from '@/lib/labels'
import { errorMessage, isForbidden, isNetworkError, isUnauthorized } from '@/lib/errors'
import {
  durationBetween,
  formatDateTime,
  formatDurationMs,
  formatNumber,
  taskLifetime,
  truncate,
} from '@/lib/format'
import { derivePipeline, derivePipelineView, unknownPipeline } from '@/lib/stage'
import {
  AxiosError,
  AxiosHeaders,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios'
import type { ExecutionStep, RunDetail, TaskListItem, ToolCall } from '@/types/api'

function axiosError(status: number, data: unknown, withResponse = true): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig
  const response = {
    status,
    statusText: '',
    data,
    headers: new AxiosHeaders(),
    config,
  } as AxiosResponse
  return new AxiosError(
    'request failed',
    String(status),
    config,
    undefined,
    withResponse ? response : undefined,
  )
}

describe('Chinese labels', () => {
  it('maps every backend task and approval status to Chinese', () => {
    expect(Object.values(TASK_STATUS_LABELS)).toEqual([
      '待执行',
      '执行中',
      '等待审批',
      '已完成',
      '执行失败',
      '已取消',
    ])
    expect(APPROVAL_STATUS_LABELS.pending).toBe('待审批')
    expect(RISK_LEVEL_LABELS.critical).toBe('严重风险')
    expect(taskStatusLabel('waiting_approval')).toBe('等待审批')
    expect(stepStatusLabel('skipped')).toBe('已跳过')
    expect(toolStatusLabel('uncertain')).toBe('结果未知')
  })

  it('never exposes raw English enum values for unknown statuses', () => {
    expect(taskStatusLabel('unknown_backend_value')).toBe('未知状态')
  })
})

describe('error mapping', () => {
  it('maps stable business codes to Chinese messages', () => {
    const error = axiosError(409, { code: 40904, message: 'conflict' })
    expect(errorMessage(error)).toContain('幂等键')
    expect(errorMessage(axiosError(409, { code: 40905 }))).toContain('已删除')
    expect(errorMessage(axiosError(429, { code: 42903 }))).toContain('个人上限')
    expect(errorMessage(axiosError(429, { code: 42904 }))).toContain('系统上限')
    expect(isForbidden(axiosError(403, { code: 40301 }))).toBe(true)
    expect(isUnauthorized(axiosError(401, { code: 40102 }))).toBe(true)
  })

  it('maps network failures without leaking backend details', () => {
    const error = axiosError(500, { code: 50001, message: 'traceback secret' }, false)
    expect(isNetworkError(error)).toBe(true)
    expect(errorMessage(error)).toBe('无法连接服务，请检查网络或稍后重试。')
    const serverError = errorMessage(axiosError(500, { code: 50001, message: 'secret' }))
    expect(serverError).toBe('服务内部错误，请稍后重试。')
    expect(serverError).not.toContain('secret')
  })
})

describe('formatting', () => {
  it('formats zh-CN dates and rejects invalid input', () => {
    expect(formatDateTime('2026-11-29T06:05:00Z')).toMatch(/2026\/11\/29/)
    expect(formatDateTime(null)).toBe('—')
    expect(formatDateTime('not-a-date')).toBe('—')
  })

  it('formats numbers and durations honestly', () => {
    expect(formatNumber(1230)).toBe('1,230')
    expect(formatNumber(null)).toBe('—')
    expect(formatDurationMs(65_000)).toBe('1 分 5 秒')
    expect(durationBetween(null, '2026-01-01T00:00:00Z')).toBe('—')
    expect(taskLifetime('2026-01-01T00:00:00Z', null)).toBeNull()
    expect(truncate('abcdef', 3)).toBe('abc…')
  })
})

describe('pipeline derivation', () => {
  const task: TaskListItem = {
    id: 'task-1',
    objective: 'demo',
    status: 'running',
    total_tokens: 0,
    created_at: '2026-01-01T00:00:00Z',
    completed_at: null,
  }
  const run: RunDetail = {
    id: 'run-1',
    task_id: 'task-1',
    run_number: 1,
    status: 'running',
    retry_count: 0,
    replan_count: 0,
    started_at: '2026-01-01T00:00:01Z',
    completed_at: null,
    token_usage: null,
  }
  const runningCall: ToolCall = {
    id: 'call',
    tool_name: 'calculator',
    tool_version: null,
    logical_call_id: 'logical',
    status: 'running',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: {},
    started_at: null,
    completed_at: null,
  }
  const runningStep: ExecutionStep = {
    id: 'step',
    logical_id: 'logical',
    plan_version: 1,
    step_index: 1,
    step_type: 'tool',
    name: '计算',
    description: null,
    status: 'running',
    attempt_count: 1,
    error_message: null,
    started_at: null,
    completed_at: null,
  }

  it('never marks a pending task as running', () => {
    const pendingTask = { ...task, status: 'pending' as const }
    const pendingRun = { ...run, status: 'pending' as const, started_at: null }
    const view = derivePipelineView({
      task: pendingTask,
      run: pendingRun,
      steps: [],
      toolCalls: [],
    })
    expect(view.executionState).toBe('awaiting_dispatch')
    expect(view.hasActiveStage).toBe(false)
    expect(view.stages.map((stage) => stage.state)).toEqual([
      'completed',
      'pending',
      'pending',
      'pending',
    ])
    expect(view.stages.some((stage) => stage.state === 'active')).toBe(false)
  })

  it('does not invent a stage when a running run has no stage evidence', () => {
    const view = derivePipelineView({ task, run, steps: [], toolCalls: [] })
    expect(view.executionState).toBe('running')
    expect(view.hasActiveStage).toBe(false)
    expect(view.stages.map((stage) => stage.state)).toEqual([
      'completed',
      'pending',
      'pending',
      'pending',
    ])
  })

  it('marks the tool stage active only from a real running tool call/step', () => {
    const view = derivePipelineView({
      task,
      run,
      steps: [runningStep],
      toolCalls: [runningCall],
    })
    expect(view.stages.find((stage) => stage.key === 'plan')?.state).toBe('completed')
    expect(view.stages.find((stage) => stage.key === 'tool')?.state).toBe('active')
    expect(view.hasActiveStage).toBe(true)
  })

  it('uses a running reasoning step for the plan stage', () => {
    const reasoning = { ...runningStep, step_type: 'reasoning' }
    const view = derivePipelineView({ task, run, steps: [reasoning], toolCalls: [] })
    expect(view.stages.find((stage) => stage.key === 'plan')?.state).toBe('active')
    expect(view.stages.find((stage) => stage.key === 'tool')?.state).toBe('pending')
  })

  it('shows waiting approval without a fake running node', () => {
    const view = derivePipelineView({
      task: { ...task, status: 'waiting_approval' },
      run: { ...run, status: 'waiting_approval' },
      steps: [],
      toolCalls: [],
    })
    expect(view.executionState).toBe('waiting_approval')
    expect(view.hasActiveStage).toBe(false)
    expect(view.stages.find((stage) => stage.key === 'tool')?.state).toBe('waiting')
  })

  it('marks completed tasks as complete without fake failed/cancelled states', () => {
    const view = derivePipelineView({
      task: { ...task, status: 'completed' },
      run: { ...run, status: 'completed', completed_at: '2026-01-01T00:00:05Z' },
      steps: [{ ...runningStep, status: 'completed' }],
      toolCalls: [{ ...runningCall, status: 'completed' }],
    })
    expect(view.executionState).toBe('completed')
    expect(view.stages.every((stage) => ['completed', 'skipped'].includes(stage.state))).toBe(true)
    expect(view.stages.find((stage) => stage.key === 'result')?.state).toBe('completed')
  })

  it('does not present failed tasks as completed', () => {
    const view = derivePipelineView({
      task: { ...task, status: 'failed' },
      run: { ...run, status: 'failed', completed_at: '2026-01-01T00:00:05Z' },
      steps: [{ ...runningStep, status: 'failed' }],
      toolCalls: [{ ...runningCall, status: 'failed' }],
    })
    expect(view.executionState).toBe('failed')
    expect(view.stages.find((stage) => stage.key === 'tool')?.state).toBe('failed')
    expect(view.stages.some((stage) => stage.state === 'completed')).toBe(true)
    expect(view.stages.find((stage) => stage.key === 'result')?.state).not.toBe('completed')
  })

  it('presents cancelled tasks as cancelled, not completed', () => {
    const view = derivePipelineView({
      task: { ...task, status: 'cancelled' },
      run: { ...run, status: 'cancelled', completed_at: '2026-01-01T00:00:05Z' },
      steps: [],
      toolCalls: [],
    })
    expect(view.executionState).toBe('cancelled')
    expect(view.stages.find((stage) => stage.key === 'result')?.state).toBe('cancelled')
    expect(view.stages.every((stage) => stage.state === 'completed')).toBe(false)
  })

  it('returns unknown states when no data exists', () => {
    expect(unknownPipeline().every((stage) => stage.state === 'unknown')).toBe(true)
    const view = derivePipelineView({ task: null, run: null, steps: [], toolCalls: [] })
    expect(view.executionState).toBe('unknown')
    expect(view.stages[0]?.state).toBe('unknown')
  })

  it('keeps the array-returning helper compatible', () => {
    expect(derivePipeline({ task, run, steps: [], toolCalls: [] })[0]?.title).toBe('接收任务')
  })
})
