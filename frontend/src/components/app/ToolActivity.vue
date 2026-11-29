<script setup lang="ts">
import { computed } from 'vue'
import { AlertTriangle, RotateCcw, Wrench } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import { RISK_LEVEL_LABELS } from '@/lib/labels'
import { durationBetween, truncate } from '@/lib/format'
import type { TaskListItem, ToolCall } from '@/types/api'

const props = withDefaults(
  defineProps<{
    calls: ToolCall[]
    task?: TaskListItem | null
    error?: string | null
    loading?: boolean
  }>(),
  { task: null, error: null, loading: false },
)

const emit = defineEmits<{
  retry: []
}>()

const emptyCopy = computed(() => {
  if (!props.task) {
    return {
      title: '尚未有可观察的任务',
      description: '创建任务并开始执行后，这里会展示工具调用记录。',
    }
  }
  if (props.task.status === 'pending') {
    return {
      title: '任务尚未开始执行',
      description: '任务正在等待调度，Agent 还没有产生任何工具调用。',
    }
  }
  if (props.task.status === 'waiting_approval') {
    return {
      title: '等待审批，暂无工具调用',
      description: '当前运行正在等待人工审批；审批通过后才会继续执行工具。',
    }
  }
  if (props.task.status === 'running') {
    return {
      title: '尚未产生工具调用',
      description: 'Agent 正在执行，但当前运行还没有可展示的工具调用记录。',
    }
  }
  return {
    title: '本次运行没有工具调用',
    description: '该任务已结束，本次运行没有产生工具调用记录。',
  }
})

function inputSummary(call: ToolCall): string {
  const text = JSON.stringify(call.input ?? {})
  return truncate(text, 130)
}
</script>

<template>
  <Card>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <Wrench class="h-4 w-4 text-primary" aria-hidden="true" />
        工具调用
      </CardTitle>
      <Badge v-if="calls.length > 0 && !error" variant="muted">{{ calls.length }} 条</Badge>
    </CardHeader>
    <CardContent class="pt-4">
      <div v-if="loading" class="space-y-3" :aria-busy="true">
        <Skeleton v-for="index in 3" :key="index" class="h-16" />
        <span class="sr-only" role="status">正在加载工具调用…</span>
      </div>

      <div
        v-else-if="error"
        class="flex flex-col items-center rounded-xl border border-destructive/20 bg-destructive/5 px-4 py-6 text-center"
        role="alert"
      >
        <div
          class="mb-3 flex h-11 w-11 items-center justify-center rounded-full bg-destructive/10 text-destructive"
        >
          <AlertTriangle class="h-5 w-5" aria-hidden="true" />
        </div>
        <p class="text-sm font-medium">工具调用加载失败</p>
        <p class="mt-1 max-w-sm text-xs leading-relaxed text-muted-foreground">
          {{ error }} 这不代表本次运行没有调用记录。
        </p>
        <Button variant="outline" size="sm" class="mt-4" @click="emit('retry')">
          <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      </div>

      <div
        v-else-if="calls.length === 0"
        class="flex flex-col items-center justify-center px-4 py-8 text-center"
      >
        <div
          class="relative mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-dashed border-border bg-muted/40 text-muted-foreground"
        >
          <Wrench class="h-5 w-5" aria-hidden="true" />
          <span
            class="absolute inset-0 rounded-2xl ring-1 ring-inset ring-background/60"
            aria-hidden="true"
          />
        </div>
        <p class="text-sm font-medium">{{ emptyCopy.title }}</p>
        <p class="mt-1.5 max-w-xs text-[11px] leading-relaxed text-muted-foreground">
          {{ emptyCopy.description }}
        </p>
      </div>

      <ul v-else class="space-y-2.5">
        <li
          v-for="call in calls"
          :key="call.id"
          class="rounded-lg border bg-background px-3 py-2.5"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span class="min-w-0 truncate font-mono text-xs font-semibold" :title="call.tool_name">
              {{ call.tool_name }}
            </span>
            <StatusBadge :status="call.status" kind="tool" />
            <Badge v-if="call.requires_approval" variant="warning">需审批</Badge>
            <Badge v-if="call.status !== 'completed'" variant="outline">
              {{ RISK_LEVEL_LABELS[call.risk_level] }}
            </Badge>
            <span class="ml-auto text-[10px] tabular-nums text-muted-foreground">
              {{ durationBetween(call.started_at, call.completed_at) }}
            </span>
          </div>
          <p
            class="mt-1.5 truncate font-mono text-[10px] text-muted-foreground"
            :title="inputSummary(call)"
          >
            {{ inputSummary(call) }}
          </p>
        </li>
      </ul>
    </CardContent>
  </Card>
</template>
