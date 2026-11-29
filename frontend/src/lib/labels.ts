import type { Component } from 'vue'
import { BookOpen, Bot, LayoutDashboard, ListTodo, ScrollText, ShieldCheck } from 'lucide-vue-next'
import type {
  ApprovalStatus,
  PublicEventName,
  RiskLevel,
  RunStatus,
  StepStatus,
  TaskStatus,
  ToolCallStatus,
} from '@/types/api'

export interface NavItem {
  name: string
  label: string
  to: string
  icon: Component
  available: boolean
  hint?: string
}

export const NAV_ITEMS: readonly NavItem[] = [
  { name: 'home', label: '总览', to: '/', icon: LayoutDashboard, available: true },
  { name: 'tasks', label: '任务管理', to: '/tasks', icon: ListTodo, available: true },
  {
    name: 'agents',
    label: 'Agent 引擎',
    to: '/agents',
    icon: Bot,
    available: false,
    hint: '即将开放',
  },
  {
    name: 'approvals',
    label: '人工审批',
    to: '/approvals',
    icon: ShieldCheck,
    available: true,
  },
  {
    name: 'knowledge',
    label: '知识库',
    to: '/knowledge',
    icon: BookOpen,
    available: false,
    hint: '即将开放',
  },
  {
    name: 'logs',
    label: '执行日志',
    to: '/logs',
    icon: ScrollText,
    available: true,
  },
] as const

export const TASK_STATUS_LABELS: Record<TaskStatus, string> = {
  pending: '待执行',
  running: '执行中',
  waiting_approval: '等待审批',
  completed: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
}

export const RUN_STATUS_LABELS: Record<RunStatus, string> = {
  pending: '待执行',
  running: '执行中',
  waiting_approval: '等待审批',
  completed: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
}

export const STEP_STATUS_LABELS: Record<StepStatus, string> = {
  pending: '待执行',
  running: '执行中',
  completed: '已完成',
  failed: '执行失败',
  skipped: '已跳过',
}

export const TOOL_STATUS_LABELS: Record<ToolCallStatus, string> = {
  pending: '待执行',
  running: '执行中',
  completed: '已完成',
  failed: '执行失败',
  timeout: '执行超时',
  uncertain: '结果未知',
}

export const APPROVAL_STATUS_LABELS: Record<ApprovalStatus, string> = {
  pending: '待审批',
  approved: '已批准',
  rejected: '已拒绝',
  expired: '已过期',
}

export const RISK_LEVEL_LABELS: Record<RiskLevel, string> = {
  low: '低风险',
  medium: '中风险',
  high: '高风险',
  critical: '严重风险',
}

export const PUBLIC_EVENT_LABELS: Record<PublicEventName, string> = {
  task_started: '任务开始',
  task_completed: '任务完成',
  task_failed: '任务失败',
  task_cancelled: '任务取消',
  step_started: '步骤开始',
  step_completed: '步骤完成',
  step_failed: '步骤失败',
  tool_call_started: '工具调用开始',
  tool_call_completed: '工具调用完成',
  tool_call_failed: '工具调用失败',
  approval_requested: '请求人工审批',
  approval_approved: '审批已批准',
  approval_rejected: '审批已拒绝',
  plan_created: '计划已创建',
  plan_updated: '计划已更新',
  error: '实时错误',
}

export function taskStatusLabel(status: string): string {
  return TASK_STATUS_LABELS[status as TaskStatus] ?? '未知状态'
}

export function runStatusLabel(status: string): string {
  return RUN_STATUS_LABELS[status as RunStatus] ?? '未知状态'
}

export function stepStatusLabel(status: string): string {
  return STEP_STATUS_LABELS[status as StepStatus] ?? '未知状态'
}

export function toolStatusLabel(status: string): string {
  return TOOL_STATUS_LABELS[status as ToolCallStatus] ?? '未知状态'
}

export const TASK_STATUS_OPTIONS: readonly { value: TaskStatus; label: string }[] = (
  Object.keys(TASK_STATUS_LABELS) as TaskStatus[]
).map((value) => ({ value, label: TASK_STATUS_LABELS[value] }))

export const THEME_LABELS = {
  light: '浅色模式',
  dark: '深色模式',
  system: '跟随系统',
} as const

export const TEXT = {
  appName: 'TaskForge AI',
  appSubtitle: '智能任务工作台',
  operationsTitle: 'TaskForge 智能任务工作台',
  operationsSubtitle: '监控、管理与执行自主智能任务。',
  navOverview: '总览',
  navTasks: '任务管理',
  navAgents: 'Agent 引擎',
  navApprovals: '人工审批',
  navKnowledge: '知识库',
  navLogs: '执行日志',
  newTask: '新建任务',
  taskQueue: '任务队列',
  totalTasks: '任务总数',
  activeTasks: '活跃任务',
  completedTasks: '已完成任务',
  pendingApprovals: '待审批',
  contextKnowledge: '上下文与知识库',
  documentIngestion: '文档摄取',
  toolActivity: '工具调用',
  agentEngine: 'Agent 引擎',
  executionPipeline: '执行流程',
  systemHealth: '系统状态',
  allTime: '全部时间',
  loading: '加载中',
  retry: '重试',
  logout: '退出登录',
  refresh: '刷新',
  viewAll: '查看全部',
  emptyTasks: '暂无任务',
  emptyToolCalls: '暂无工具调用记录',
  knowledgeUnavailable: '知识库功能暂未开放',
  knowledgeUnavailableHint: '当前版本尚未提供文档上传与检索接口。',
  stageDerivedHint: '执行流程根据任务、执行与工具调用数据派生，并非后端原生阶段字段。',
  connectionSynced: '已同步',
  connectionLoading: '连接中',
  connectionError: '连接异常',
  connectionUnreachable: '无法连接',
  snapshotNote: '各项指标来自独立的实时 API 请求，可能存在轻微时间差。',
} as const
