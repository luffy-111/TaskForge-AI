/** 与后端 API 契约一一对应的公开类型（Batch 04-C-1）。 */

export interface ApiEnvelope<T> {
  code: number
  message: string
  data: T
}

export interface ApiErrorBody {
  code: number
  message: string
  details?: Record<string, unknown>
}

export interface PageData<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

/* ------------------------------------------------------------------ auth */

export interface UserPublic {
  id: string
  email: string
  nickname: string | null
  created_at: string
}

export interface TokenPair {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface LoginResult extends TokenPair {
  user: UserPublic
}

export interface RegisterResult {
  id: string
  email: string
  nickname: string | null
  created_at: string
}

/* ------------------------------------------------------------------ conversation */

export interface ConversationListItem {
  id: string
  title: string
  message_count: number
  last_message_at: string | null
  created_at: string
  updated_at: string
}

export interface ConversationDetail {
  id: string
  title: string
  message_count: number
  created_at: string
  updated_at: string
}

export interface ConversationCreated {
  id: string
  title: string
  created_at: string
}

export type MessageRole = 'user' | 'assistant' | 'system'
export type ContentType = 'text' | 'markdown'

export interface Message {
  id: string
  role: MessageRole
  content: string
  content_type: ContentType
  created_at: string
}

/* ------------------------------------------------------------------ task */

export type TaskStatus =
  'pending' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled'

export type CostStatus = 'unknown' | 'unpriced' | 'estimated' | 'actual'

export interface CreateTaskPayload {
  objective: string
  conversation_id?: string
  attachment_ids?: string[]
  config?: Record<string, unknown>
}

export interface TaskCreated {
  id: string
  objective: string
  status: TaskStatus
  created_at: string
}

export interface TaskListItem {
  id: string
  objective: string
  status: TaskStatus
  total_tokens: number
  created_at: string
  completed_at: string | null
}

export interface TaskDetail {
  id: string
  objective: string
  status: TaskStatus
  final_answer: string | null
  total_tokens: number
  total_cost: string | null
  cost_status: CostStatus
  created_at: string
  started_at: string | null
  completed_at: string | null
}

export interface TaskCancelled {
  id: string
  status: TaskStatus
}

/* ------------------------------------------------------------------ run */

export type RunStatus =
  'pending' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled'

export type StepStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped'
export type ToolCallStatus =
  'pending' | 'running' | 'completed' | 'failed' | 'timeout' | 'uncertain'
export type ToolOutcome = 'succeeded' | 'failed' | 'uncertain'
export type RiskLevel = 'low' | 'medium' | 'high' | 'critical'

export interface RunTokenUsage {
  prompt_tokens: number | null
  completion_tokens: number | null
  total_tokens: number | null
}

export interface RunListItem {
  id: string
  run_number: number
  status: RunStatus
  retry_count: number
  replan_count: number
  started_at: string | null
  completed_at: string | null
}

export type ToolHistoryStatus = 'available' | 'partial' | 'cleared' | 'retained'

export interface RunDetail extends RunListItem {
  task_id: string
  token_usage: RunTokenUsage | null
  tool_history_status?: ToolHistoryStatus
}

export interface ExecutionStep {
  id: string
  logical_id: string
  plan_version: number
  step_index: number
  step_type: string
  name: string
  description: string | null
  status: StepStatus
  attempt_count: number
  error_message: string | null
  started_at: string | null
  completed_at: string | null
}

export interface ToolCall {
  id: string
  tool_name: string
  tool_version: string | null
  logical_call_id: string
  status: ToolCallStatus
  risk_level: RiskLevel
  requires_approval: boolean
  retry_count: number
  input: Record<string, unknown>
  started_at: string | null
  completed_at: string | null
}

export interface ToolResult {
  id: string
  tool_call_id: string
  attempt_number: number
  outcome: ToolOutcome
  output: Record<string, unknown> | null
  error_type: string | null
  error_message: string | null
  execution_time_ms: number | null
  created_at: string
}

/* ------------------------------------------------------------------ approval */

export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'expired'
export type ApprovalDecisionStatus = 'approved' | 'rejected'

export interface ApprovalListItem {
  id: string
  task_id: string
  title: string
  description: string | null
  risk_level: RiskLevel
  request_data: Record<string, unknown>
  status: ApprovalStatus
  expires_at: string
  created_at: string
}

export interface ApprovalDetail extends ApprovalListItem {
  decided_at: string | null
  decision_reason: string | null
}

export interface ApprovalDecisionRequest {
  reason?: string
}

export interface ApprovalDecisionOut {
  id: string
  status: ApprovalDecisionStatus
  decided_at: string
}

/* ------------------------------------------------------------------ health */

export type HealthOverallStatus = 'ready' | 'degraded' | 'unreachable'

export interface HealthSnapshot {
  status: HealthOverallStatus
  checks: Record<string, string>
  checked_at: number
}

/* ------------------------------------------------------------------ SSE 公开事件（后续批次使用） */

export type PublicEventName =
  | 'task_started'
  | 'task_completed'
  | 'task_failed'
  | 'task_cancelled'
  | 'step_started'
  | 'step_completed'
  | 'step_failed'
  | 'tool_call_started'
  | 'tool_call_completed'
  | 'tool_call_failed'
  | 'approval_requested'
  | 'approval_approved'
  | 'approval_rejected'
  | 'plan_created'
  | 'plan_updated'
  | 'error'

export interface PublicEvent<TData extends Record<string, unknown> = Record<string, unknown>> {
  id: number | null
  event: PublicEventName
  data: TData
}
