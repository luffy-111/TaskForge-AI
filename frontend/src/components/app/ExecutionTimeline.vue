<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  CheckCircle2,
  Circle,
  Clock3,
  ListTree,
  Loader2,
  MinusCircle,
  RotateCcw,
  XCircle,
} from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import { durationBetween, formatDateTimeSeconds } from '@/lib/format'
import type { ExecutionStep, RunDetail, StepStatus } from '@/types/api'

const props = withDefaults(
  defineProps<{
    steps: ExecutionStep[]
    total: number
    run: RunDetail | null
    loading?: boolean
    error?: string | null
    hasMore?: boolean
    focusStepId?: string | null
    focusRequest?: number
  }>(),
  { loading: false, error: null, hasMore: false, focusStepId: null, focusRequest: 0 },
)

const emit = defineEmits<{
  retry: []
  loadMore: []
}>()

const STEP_TYPE_LABELS: Record<string, string> = {
  tool: '工具步骤',
  reasoning: '推理步骤',
  plan: '规划步骤',
  verification: '验证步骤',
  finalize: '结果整理',
}

const grouped = computed(() => {
  const map = new Map<number, ExecutionStep[]>()
  for (const step of props.steps) {
    const list = map.get(step.plan_version)
    if (list) {
      list.push(step)
    } else {
      map.set(step.plan_version, [step])
    }
  }
  return [...map.entries()]
    .sort((left, right) => right[0] - left[0])
    .map(([version, items]) => ({
      version,
      steps: items
        .slice()
        .sort((left, right) =>
          left.step_index === right.step_index
            ? left.id.localeCompare(right.id)
            : left.step_index - right.step_index,
        ),
    }))
})

const expanded = ref<Set<number>>(new Set())
const initializedRunId = ref<string | null>(null)

function latestVersion(): number | null {
  return grouped.value[0]?.version ?? null
}

/**
 * 每个 Run 首次加载时展开最新计划，并展开包含运行中步骤的计划。
 * 之后步骤增量更新不再改动展开状态，避免用户主动收起或滚动后被反复重置。
 */
watch(
  [() => props.run?.id ?? '', () => grouped.value.map((group) => group.version).join(',')],
  () => {
    if (grouped.value.length === 0) {
      return
    }
    const runKey = props.run?.id ?? ''
    if (initializedRunId.value === runKey) {
      return
    }
    initializedRunId.value = runKey
    const next = new Set<number>()
    const latest = latestVersion()
    if (latest !== null) {
      next.add(latest)
    }
    const runningPlan = props.steps.find((step) => step.status === 'running')?.plan_version
    if (runningPlan !== undefined) {
      next.add(runningPlan)
    }
    expanded.value = next
  },
  { immediate: true },
)

/** 仅在用户显式点击“定位到执行步骤”时展开并滚动，不随状态更新抢占焦点。 */
watch(
  () => props.focusRequest,
  async (value, previous) => {
    if (!value || value === previous || !props.focusStepId) {
      return
    }
    const step = props.steps.find((item) => item.id === props.focusStepId)
    if (step) {
      const next = new Set(expanded.value)
      next.add(step.plan_version)
      expanded.value = next
      await nextTick()
    }
    const target = document.querySelector(`[data-step-id="${props.focusStepId}"]`)
    const fallback = document.querySelector('[data-execution-steps]')
    ;(target ?? fallback)?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
  },
)

function toggleVersion(version: number): void {
  const next = new Set(expanded.value)
  if (next.has(version)) {
    next.delete(version)
  } else {
    next.add(version)
  }
  expanded.value = next
}

function isExpanded(version: number): boolean {
  return expanded.value.has(version)
}

function groupSummary(steps: ExecutionStep[]): string {
  const completed = steps.filter((step) => step.status === 'completed').length
  return `${completed}/${steps.length} 已完成`
}

function statusIcon(status: StepStatus) {
  switch (status) {
    case 'completed':
      return CheckCircle2
    case 'running':
      return Loader2
    case 'failed':
      return XCircle
    case 'skipped':
      return MinusCircle
    case 'pending':
      return Circle
    default:
      return Circle
  }
}

function iconClass(status: StepStatus): string {
  switch (status) {
    case 'completed':
      return 'text-success dark:text-emerald-300'
    case 'running':
      return 'text-info animate-spin'
    case 'failed':
      return 'text-destructive'
    case 'skipped':
      return 'text-muted-foreground'
    default:
      return 'text-muted-foreground'
  }
}

function duration(step: ExecutionStep): string {
  return durationBetween(step.started_at, step.completed_at)
}

function rowClass(step: ExecutionStep): string {
  if (step.status === 'running') {
    return 'bg-info/5 dark:bg-info/10'
  }
  if (step.status === 'failed') {
    return 'bg-destructive/5 dark:bg-destructive/10'
  }
  return ''
}
</script>

<template>
  <Card data-execution-steps id="execution-steps">
    <CardHeader
      class="flex flex-row items-start justify-between gap-3 space-y-0 border-b bg-muted/30"
    >
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <ListTree class="h-4 w-4 text-primary" aria-hidden="true" />
          执行步骤
        </CardTitle>
        <p
          class="text-xs text-muted-foreground"
          title="按真实 plan_version 分组；默认展开最新计划，历史版本保留可查。"
        >
          查看当前执行计划，也可展开历史版本。
        </p>
      </div>
      <div class="flex flex-col items-end gap-1">
        <Badge variant="outline">{{ total }} 条</Badge>
        <Badge v-if="run && run.replan_count > 0" variant="warning">
          重规划 {{ run.replan_count }} 次
        </Badge>
      </div>
    </CardHeader>

    <CardContent class="space-y-4 pt-4">
      <div v-if="loading && steps.length === 0" class="space-y-3" aria-busy="true">
        <Skeleton v-for="index in 3" :key="index" class="h-20" />
        <span class="sr-only" role="status">正在加载执行步骤…</span>
      </div>

      <div
        v-else-if="error && steps.length === 0"
        class="rounded-lg border border-destructive/20 bg-destructive/5 px-4 py-6 text-center"
        role="alert"
      >
        <p class="text-sm font-medium">执行步骤加载失败</p>
        <p class="mt-1 text-xs leading-relaxed text-muted-foreground">{{ error }}</p>
        <Button variant="outline" size="sm" class="mt-3" @click="emit('retry')">
          <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      </div>

      <EmptyState
        v-else-if="steps.length === 0"
        title="本次运行暂无执行步骤"
        description="该运行没有公开的执行步骤记录；这不等同于执行失败。"
      />

      <template v-else>
        <div
          v-if="error"
          class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ error }}
        </div>

        <section
          v-for="group in grouped"
          :key="group.version"
          class="overflow-hidden rounded-xl border"
          :data-plan-version="group.version"
        >
          <button
            type="button"
            class="flex w-full flex-wrap items-center gap-2 bg-muted/40 px-3 py-2.5 text-left transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            :aria-expanded="isExpanded(group.version)"
            @click="toggleVersion(group.version)"
          >
            <Badge :variant="group.version === grouped[0]?.version ? 'default' : 'muted'">
              计划 v{{ group.version }}
            </Badge>
            <span class="text-xs font-medium">执行计划版本 {{ group.version }}</span>
            <span class="text-[11px] text-muted-foreground">{{ groupSummary(group.steps) }}</span>
            <span
              v-if="group.version === grouped[0]?.version"
              class="rounded-full border border-primary/30 bg-primary/10 px-2 py-0.5 text-[10px] font-medium text-primary"
            >
              最新版本
            </span>
            <span class="ml-auto text-[11px] text-muted-foreground">
              {{ isExpanded(group.version) ? '收起' : '展开' }}
            </span>
          </button>

          <ol v-if="isExpanded(group.version)" class="divide-y">
            <li
              v-for="step in group.steps"
              :key="step.id"
              :class="['relative flex gap-3 px-3 py-3', rowClass(step)]"
              :data-step-id="step.id"
              :data-step-status="step.status"
            >
              <div class="flex flex-col items-center">
                <component
                  :is="statusIcon(step.status)"
                  :class="['mt-0.5 h-4 w-4 shrink-0', iconClass(step.status)]"
                  aria-hidden="true"
                />
                <span class="mt-1 w-px flex-1 bg-border" aria-hidden="true" />
              </div>
              <div class="min-w-0 flex-1 space-y-1.5">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="text-xs font-semibold">
                    {{ step.step_index + 1 }}. {{ step.name }}
                  </span>
                  <StatusBadge :status="step.status" kind="step" />
                  <Badge variant="outline">
                    {{ STEP_TYPE_LABELS[step.step_type] ?? step.step_type }}
                  </Badge>
                  <Badge v-if="step.attempt_count > 1" variant="warning">
                    尝试 {{ step.attempt_count }} 次
                  </Badge>
                </div>
                <p
                  v-if="step.description"
                  class="text-[11px] leading-relaxed text-muted-foreground"
                >
                  {{ step.description }}
                </p>
                <div
                  class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground"
                >
                  <span class="font-mono">{{ step.logical_id }}</span>
                  <span class="inline-flex items-center gap-1">
                    <Clock3 class="h-3 w-3" aria-hidden="true" />
                    {{ formatDateTimeSeconds(step.started_at) }} →
                    {{ formatDateTimeSeconds(step.completed_at) }}
                  </span>
                  <span>耗时 {{ duration(step) }}</span>
                </div>
                <p
                  v-if="step.error_message"
                  class="rounded-md border border-destructive/20 bg-destructive/5 px-2 py-1.5 text-[11px] leading-relaxed text-destructive"
                >
                  {{ step.error_message }}
                </p>
              </div>
            </li>
          </ol>
        </section>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="text-[11px] text-muted-foreground">
            已加载 {{ steps.length }} / {{ total }} 条执行步骤
          </p>
          <Button
            v-if="hasMore"
            variant="outline"
            size="sm"
            :loading="loading"
            @click="emit('loadMore')"
          >
            加载更多步骤
          </Button>
        </div>

        <p class="text-[10px] leading-relaxed text-muted-foreground">
          步骤状态来自后端持久化记录，不代表模型隐藏推理过程。
        </p>
      </template>
    </CardContent>
  </Card>
</template>
