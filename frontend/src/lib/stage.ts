import type { ExecutionStep, RunStatus, TaskListItem, TaskStatus, ToolCall } from '@/types/api'

export type PipelineStageKey = 'receive' | 'plan' | 'tool' | 'result'
export type PipelineStageState =
  'completed' | 'active' | 'pending' | 'waiting' | 'failed' | 'cancelled' | 'skipped' | 'unknown'

export type ExecutionState =
  | 'awaiting_dispatch'
  | 'running'
  | 'waiting_approval'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'unknown'

export interface PipelineStage {
  key: PipelineStageKey
  title: string
  description: string
  state: PipelineStageState
}

export interface PipelineView {
  stages: PipelineStage[]
  executionState: ExecutionState
  hasActiveStage: boolean
}

export interface PipelineInput {
  task?: TaskListItem | null
  run?: {
    status: RunStatus
    started_at: string | null
    completed_at: string | null
  } | null
  steps: ExecutionStep[]
  toolCalls: ToolCall[]
}

const STAGE_META: Record<PipelineStageKey, { title: string; description: string }> = {
  receive: { title: '接收任务', description: '任务已进入执行队列' },
  plan: { title: '规划与分析', description: '生成或复用执行计划' },
  tool: { title: '工具执行', description: '调用工具并观察结果' },
  result: { title: '结果输出', description: '验证结果并提交终态' },
}

const TERMINAL_STEP_STATUSES = new Set(['completed', 'failed', 'skipped'])
const ACTIVE_CALL_STATUSES = new Set(['pending', 'running'])
const FAILED_CALL_STATUSES = new Set(['failed', 'timeout', 'uncertain'])

/** Task 状态优先；仅当 Task 仍为 pending 而 Run 已推进时采用 Run 状态。 */
function effectiveStatus(input: PipelineInput): TaskStatus | RunStatus | 'unknown' {
  const taskStatus = input.task?.status
  const runStatus = input.run?.status
  if (taskStatus && taskStatus !== 'pending') {
    return taskStatus
  }
  if (runStatus && runStatus !== 'pending') {
    return runStatus
  }
  return taskStatus ?? runStatus ?? 'unknown'
}

function executionStateFrom(status: TaskStatus | RunStatus | 'unknown'): ExecutionState {
  switch (status) {
    case 'pending':
      return 'awaiting_dispatch'
    case 'running':
      return 'running'
    case 'waiting_approval':
      return 'waiting_approval'
    case 'completed':
      return 'completed'
    case 'failed':
      return 'failed'
    case 'cancelled':
      return 'cancelled'
    default:
      return 'unknown'
  }
}

function stage(
  key: PipelineStageKey,
  state: PipelineStageState,
  description?: string,
): PipelineStage {
  return {
    key,
    ...STAGE_META[key],
    description: description ?? STAGE_META[key].description,
    state,
  }
}

/**
 * UI 派生视图，不是后端 current_stage 字段。
 *
 * 证据优先级：
 * - 真实 running ToolCall / step_type=tool 的 running Step → 工具执行活跃；
 * - 真实 running 的非 tool Step（当前后端为 reasoning）→ 规划活跃；
 * - 没有任何运行中证据时不猜测当前节点，仅由 executionState 提示总体状态；
 * - pending 永远是“等待调度”，不会显示任何 active 节点。
 */
export function derivePipelineView(input: PipelineInput): PipelineView {
  const { task, run, steps, toolCalls } = input
  if (!task && !run) {
    return {
      stages: unknownPipeline(),
      executionState: 'unknown',
      hasActiveStage: false,
    }
  }

  const status = effectiveStatus(input)
  const executionState = executionStateFrom(status)
  const hasSteps = steps.length > 0
  const hasCalls = toolCalls.length > 0
  const hasPlanEvidence = hasSteps || hasCalls || status === 'waiting_approval'
  const runningSteps = steps.filter((item) => item.status === 'running')
  const runningPlanStep = runningSteps.some((item) => item.step_type !== 'tool')
  const runningToolStep = runningSteps.some((item) => item.step_type === 'tool')
  const runningCalls = toolCalls.filter((call) => ACTIVE_CALL_STATUSES.has(call.status))
  const failedCalls = toolCalls.filter((call) => FAILED_CALL_STATUSES.has(call.status))
  const failedToolStep = steps.some((item) => item.step_type === 'tool' && item.status === 'failed')
  const failedPlanStep = steps.some((item) => item.step_type !== 'tool' && item.status === 'failed')
  const hasToolSteps = steps.some((item) => item.step_type === 'tool')
  const stepsSettled = hasSteps && steps.every((item) => TERMINAL_STEP_STATUSES.has(item.status))
  const callsSettled = hasCalls && toolCalls.every((call) => !ACTIVE_CALL_STATUSES.has(call.status))

  let receive: PipelineStageState = 'completed'
  let plan: PipelineStageState = 'pending'
  let tool: PipelineStageState = 'pending'
  let result: PipelineStageState = 'pending'

  switch (executionState) {
    case 'awaiting_dispatch':
      receive = 'completed'
      plan = 'pending'
      tool = 'pending'
      result = 'pending'
      break

    case 'running': {
      plan = hasPlanEvidence ? 'completed' : 'pending'
      if (runningPlanStep) {
        plan = 'active'
      }

      if (runningCalls.length > 0 || runningToolStep) {
        tool = 'active'
      } else if (failedToolStep || failedCalls.length > 0) {
        tool = 'failed'
      } else if (hasCalls && callsSettled) {
        tool = 'completed'
      } else if (hasToolSteps) {
        tool = stepsSettled ? 'completed' : 'pending'
      } else if (hasSteps && stepsSettled) {
        tool = 'skipped'
      } else {
        tool = 'pending'
      }

      if (stepsSettled && runningCalls.length === 0 && !runningToolStep && !runningPlanStep) {
        result = 'active'
      } else {
        result = 'pending'
      }
      break
    }

    case 'waiting_approval':
      plan = 'completed'
      tool = 'waiting'
      result = 'pending'
      break

    case 'completed':
      receive = 'completed'
      plan = 'completed'
      tool = hasCalls || hasToolSteps ? 'completed' : 'skipped'
      result = 'completed'
      break

    case 'failed': {
      plan = failedPlanStep ? 'failed' : hasPlanEvidence ? 'completed' : 'pending'
      tool = failedToolStep
        ? 'failed'
        : failedCalls.length > 0
          ? 'failed'
          : hasCalls || hasToolSteps
            ? 'completed'
            : 'pending'
      const earlierFailure = plan === 'failed' || tool === 'failed'
      result = earlierFailure ? 'pending' : 'failed'
      break
    }

    case 'cancelled':
      plan = hasPlanEvidence ? 'completed' : 'pending'
      tool = hasCalls || hasToolSteps ? 'cancelled' : 'pending'
      result = 'cancelled'
      break

    default:
      receive = 'unknown'
      plan = 'unknown'
      tool = 'unknown'
      result = 'unknown'
      break
  }

  const stages = [
    stage('receive', receive),
    stage(
      'plan',
      plan,
      runningPlanStep ? 'Agent 正在规划或分析当前步骤' : STAGE_META.plan.description,
    ),
    stage(
      'tool',
      tool,
      tool === 'waiting'
        ? '等待人工审批后才会执行工具'
        : tool === 'skipped'
          ? '本次执行没有使用工具'
          : STAGE_META.tool.description,
    ),
    stage('result', result),
  ]

  return {
    stages,
    executionState,
    hasActiveStage: stages.some((item) => item.state === 'active'),
  }
}

export function derivePipeline(input: PipelineInput): PipelineStage[] {
  return derivePipelineView(input).stages
}

export function unknownPipeline(): PipelineStage[] {
  return (Object.keys(STAGE_META) as PipelineStageKey[]).map((key) => stage(key, 'unknown'))
}

export const PIPELINE_STATE_LABELS: Record<PipelineStageState, string> = {
  completed: '已完成',
  active: '进行中',
  pending: '待执行',
  waiting: '等待审批',
  failed: '执行失败',
  cancelled: '已取消',
  skipped: '未使用',
  unknown: '状态未知',
}
