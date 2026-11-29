import type { HealthOverallStatus } from '@/types/api'

export const HEALTH_STATUS_LABELS: Record<HealthOverallStatus | 'unknown', string> = {
  ready: '基础服务正常',
  degraded: '基础服务降级',
  unreachable: '基础服务不可达',
  unknown: '检测中',
}

export const HEALTH_STATUS_TONES: Record<HealthOverallStatus | 'unknown', string> = {
  ready: 'bg-emerald-500',
  degraded: 'bg-amber-500',
  unreachable: 'bg-rose-500',
  unknown: 'bg-slate-400',
}

export const CHECK_LABELS: Record<string, string> = {
  postgres: 'PostgreSQL',
  redis: 'Redis',
  checkpoint: 'Checkpoint',
}

export const CHECK_VALUE_LABELS: Record<string, string> = {
  ok: '正常',
  unavailable: '不可用',
  disabled: '未启用',
}

/** 后端 /health/ready 当前不返回 Runtime 状态；不得由前端配置推断。 */
export const RUNTIME_STATUS = {
  label: '未提供',
  description: '当前后端健康检查未公开 Agent Runtime 启用状态，无法据此确认执行引擎是否可用。',
} as const
