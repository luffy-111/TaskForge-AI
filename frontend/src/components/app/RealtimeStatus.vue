<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, CircleDot, Loader2, Radio, RefreshCw, WifiOff } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'
import type { RealtimeStatus } from '@/stores/runStream'

const props = defineProps<{
  status: RealtimeStatus
  errorMessage: string | null
  retryAttempt: number
  retryDelayMs: number
  lastEventAt: number | null
  lastEventId: number
  lastEventName: string | null
  taskStatus: string | null
}>()

const emit = defineEmits<{
  retry: []
}>()

const label = computed(() => {
  switch (props.status) {
    case 'connecting':
      return '正在连接实时更新…'
    case 'live':
      return '实时更新中'
    case 'reconnecting':
      return `正在重连实时更新（第 ${props.retryAttempt} 次）`
    case 'paused':
      return '页面隐藏，实时更新已暂停'
    case 'unavailable':
      return '实时更新暂不可用'
    case 'projection_error':
      return '实时记录可能不完整'
    case 'history_expired':
      return '历史执行事件已过期'
    case 'auth_expired':
      return '登录已过期'
    case 'ended':
      return '执行已结束，已停止实时连接'
    default:
      return '实时连接未启动'
  }
})

const detail = computed(() => {
  if (props.errorMessage) {
    return props.errorMessage
  }
  if (props.status === 'live') {
    return props.lastEventAt
      ? `最近事件 ${new Date(props.lastEventAt).toLocaleTimeString('zh-CN', { hour12: false })}`
      : '已连接，等待公开事件'
  }
  if (props.status === 'reconnecting' && props.retryDelayMs > 0) {
    return `约 ${Math.max(1, Math.round(props.retryDelayMs / 1000))} 秒后重试；任务状态仍以权威数据为准。`
  }
  if (props.status === 'paused') {
    return '返回页面后将从已确认的游标继续接收。'
  }
  if (
    props.status === 'unavailable' ||
    props.status === 'projection_error' ||
    props.status === 'history_expired'
  ) {
    return '已切换为有界 REST 同步；实时连接不代表任务失败。'
  }
  if (props.status === 'ended') {
    return '最终状态与完整最终回答以任务详情接口为准。'
  }
  if (props.status === 'idle') {
    return '历史终态 Run 默认使用 REST 查询。'
  }
  return '连接状态不代表 Agent 是否正在执行。'
})

const toneClass = computed(() => {
  switch (props.status) {
    case 'live':
      return 'border-success/30 bg-success/5 text-emerald-700 dark:text-emerald-300'
    case 'connecting':
    case 'reconnecting':
      return 'border-info/30 bg-info/5 text-sky-700 dark:text-sky-300'
    case 'unavailable':
    case 'projection_error':
    case 'history_expired':
    case 'auth_expired':
      return 'border-warning/30 bg-warning/5 text-amber-700 dark:text-amber-300'
    case 'paused':
      return 'border-border bg-muted/40 text-muted-foreground'
    default:
      return 'border-border bg-muted/30 text-muted-foreground'
  }
})

const icon = computed(() => {
  switch (props.status) {
    case 'live':
      return Radio
    case 'connecting':
    case 'reconnecting':
      return Loader2
    case 'unavailable':
    case 'projection_error':
    case 'history_expired':
      return WifiOff
    case 'auth_expired':
      return CircleAlert
    default:
      return CircleDot
  }
})

const canRetry = computed(
  () =>
    props.status === 'unavailable' ||
    props.status === 'projection_error' ||
    props.status === 'paused',
)

const executionHint = computed(() => {
  if (props.taskStatus === 'pending') {
    return '任务已创建，等待调度。'
  }
  if (props.taskStatus === 'waiting_approval') {
    return '任务正在等待人工审批。'
  }
  return null
})
</script>

<template>
  <div
    class="flex flex-wrap items-start gap-2 rounded-lg border px-3 py-2 text-[11px] leading-relaxed"
    :class="toneClass"
    role="status"
    :data-sse-status="status"
    :data-sse-last-event-id="lastEventId"
    :data-sse-last-event="lastEventName ?? ''"
  >
    <component
      :is="icon"
      :class="[
        'mt-0.5 h-3.5 w-3.5 shrink-0',
        status === 'connecting' || status === 'reconnecting' ? 'animate-spin' : '',
      ]"
      aria-hidden="true"
    />
    <div class="min-w-0 flex-1 space-y-0.5">
      <p class="font-medium">{{ label }}</p>
      <p class="text-muted-foreground">{{ detail }}</p>
      <p v-if="executionHint" class="text-muted-foreground">{{ executionHint }}</p>
    </div>
    <Button v-if="canRetry" variant="outline" size="sm" class="shrink-0" @click="emit('retry')">
      <RefreshCw class="h-3 w-3" aria-hidden="true" />
      重试
    </Button>
  </div>
</template>
