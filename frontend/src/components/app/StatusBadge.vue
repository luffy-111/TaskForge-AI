<script setup lang="ts">
import { computed } from 'vue'
import { Badge } from '@/components/ui/badge'
import {
  APPROVAL_STATUS_LABELS,
  RISK_LEVEL_LABELS,
  STEP_STATUS_LABELS,
  TASK_STATUS_LABELS,
  TOOL_STATUS_LABELS,
} from '@/lib/labels'
import type { BadgeVariants } from '@/components/ui/badge'

type BadgeTone = NonNullable<BadgeVariants['variant']>

const props = defineProps<{
  status: string
  kind?: 'task' | 'run' | 'step' | 'tool' | 'approval' | 'risk'
}>()

const LABELS: Record<string, Record<string, string>> = {
  task: TASK_STATUS_LABELS,
  run: TASK_STATUS_LABELS,
  step: STEP_STATUS_LABELS,
  tool: TOOL_STATUS_LABELS,
  approval: APPROVAL_STATUS_LABELS,
  risk: RISK_LEVEL_LABELS,
}

const TONES: Record<string, BadgeTone> = {
  pending: 'muted',
  running: 'info',
  waiting_approval: 'warning',
  completed: 'success',
  failed: 'destructive',
  cancelled: 'muted',
  skipped: 'muted',
  timeout: 'destructive',
  uncertain: 'warning',
  approved: 'success',
  rejected: 'destructive',
  expired: 'muted',
  low: 'success',
  medium: 'warning',
  high: 'destructive',
  critical: 'destructive',
}

const label = computed(() => {
  const map = LABELS[props.kind ?? 'task'] ?? {}
  return map[props.status] ?? '未知状态'
})

const tone = computed<BadgeTone>(() => TONES[props.status] ?? 'muted')
const pulsing = computed(() => props.status === 'running')
</script>

<template>
  <Badge :variant="tone" :aria-label="`状态：${label}`">
    <span
      :class="['h-1.5 w-1.5 rounded-full bg-current', pulsing ? 'animate-pulse' : '']"
      aria-hidden="true"
    />
    {{ label }}
  </Badge>
</template>
