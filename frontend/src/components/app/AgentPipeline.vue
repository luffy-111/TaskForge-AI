<script setup lang="ts">
import { computed, type Component } from 'vue'
import {
  Ban,
  Check,
  CheckCircle2,
  Circle,
  CircleDashed,
  Clock3,
  Info,
  Loader2,
  Minus,
  ShieldAlert,
  Workflow,
  X,
  XCircle,
} from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip } from '@/components/ui/tooltip'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import { derivePipelineView, PIPELINE_STATE_LABELS, type PipelineStageState } from '@/lib/stage'
import { formatNumber } from '@/lib/format'
import type { ExecutionStep, RunDetail, TaskListItem, ToolCall } from '@/types/api'

const props = withDefaults(
  defineProps<{
    task: TaskListItem | null
    run: RunDetail | null
    steps: ExecutionStep[]
    toolCalls: ToolCall[]
    loading?: boolean
  }>(),
  { loading: false },
)

const view = computed(() =>
  derivePipelineView({
    task: props.task,
    run: props.run,
    steps: props.steps,
    toolCalls: props.toolCalls,
  }),
)

const stages = computed(() => view.value.stages)

const tokenText = computed(() => {
  const total = props.run?.token_usage?.total_tokens
  return total === null || total === undefined
    ? 'Token 用量暂无数据'
    : `本次运行 ${formatNumber(total)} Token`
})

interface ExecutionBanner {
  icon: Component
  title: string
  description: string
  toneClass: string
}

const banner = computed<ExecutionBanner | null>(() => {
  switch (view.value.executionState) {
    case 'awaiting_dispatch':
      return {
        icon: Clock3,
        title: '等待调度',
        description: '任务已进入队列，Agent 尚未开始执行。',
        toneClass:
          'border-warning/25 bg-warning/5 text-amber-700 dark:border-amber-400/25 dark:text-amber-300',
      }
    case 'running':
      if (view.value.hasActiveStage) {
        return null
      }
      return {
        icon: Loader2,
        title: 'Agent 正在执行',
        description: '当前阶段信息暂不可用，未将任何节点标记为正在执行。',
        toneClass: 'border-info/25 bg-info/5 text-info dark:border-sky-400/25 dark:text-sky-300',
      }
    case 'waiting_approval':
      return {
        icon: ShieldAlert,
        title: '等待人工审批',
        description: 'Agent 已暂停，审批通过后才会继续；可在任务详情或审批中心处理。',
        toneClass:
          'border-warning/25 bg-warning/5 text-amber-700 dark:border-amber-400/25 dark:text-amber-300',
      }
    case 'completed':
      return {
        icon: CheckCircle2,
        title: '执行完成',
        description: '任务已成功完成，结果已提交。',
        toneClass:
          'border-success/25 bg-success/5 text-success dark:border-emerald-400/25 dark:text-emerald-300',
      }
    case 'failed':
      return {
        icon: XCircle,
        title: '执行失败',
        description: '任务未成功完成；可在任务详情查看已持久化的失败原因与执行步骤。',
        toneClass:
          'border-destructive/25 bg-destructive/5 text-destructive dark:border-rose-400/25 dark:text-rose-300',
      }
    case 'cancelled':
      return {
        icon: Ban,
        title: '已取消',
        description: '任务已取消，执行未完成。',
        toneClass: 'border-border bg-muted/50 text-muted-foreground',
      }
    case 'unknown':
      return {
        icon: CircleDashed,
        title: '执行状态未知',
        description: '尚未获得足够的 Task / Run 数据。',
        toneClass: 'border-border bg-muted/50 text-muted-foreground',
      }
    default:
      return null
  }
})

function circleClass(state: PipelineStageState): string {
  switch (state) {
    case 'completed':
      return 'border-success/30 bg-success/10 text-success dark:text-emerald-300'
    case 'active':
      return 'border-primary bg-primary text-primary-foreground shadow-md shadow-primary/25'
    case 'waiting':
      return 'border-warning/40 bg-warning/10 text-amber-700 dark:text-amber-300'
    case 'failed':
      return 'border-destructive/40 bg-destructive/10 text-destructive dark:text-rose-300'
    case 'cancelled':
      return 'border-border bg-muted text-muted-foreground'
    case 'skipped':
      return 'border-border bg-background text-muted-foreground'
    case 'pending':
      return 'border-border bg-muted text-muted-foreground'
    default:
      return 'border-dashed border-border bg-background text-muted-foreground'
  }
}
</script>

<template>
  <Card class="overflow-hidden">
    <CardHeader
      class="flex flex-row items-start justify-between gap-3 space-y-0 border-b bg-muted/30"
    >
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <Workflow class="h-4 w-4 text-primary" aria-hidden="true" />
          执行流程
        </CardTitle>
        <p class="text-xs text-muted-foreground">最近一轮任务与运行的可观察状态</p>
      </div>
      <div class="flex items-center gap-1.5">
        <Badge v-if="run" variant="outline">运行 #{{ run.run_number }}</Badge>
        <Tooltip
          content="执行流程根据任务、执行、步骤与工具调用记录派生，并非后端 current_stage 字段；无可靠证据时不会虚构当前节点。"
        >
          <template #trigger>
            <button
              type="button"
              class="rounded-md p-1 text-muted-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              aria-label="关于执行流程的说明"
            >
              <Info class="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </template>
        </Tooltip>
      </div>
    </CardHeader>

    <CardContent class="space-y-5 pt-5">
      <div v-if="loading" class="space-y-4">
        <Skeleton class="h-5 w-2/3" />
        <div class="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <Skeleton v-for="index in 4" :key="index" class="h-24" />
        </div>
      </div>

      <EmptyState
        v-else-if="!task"
        title="暂无可观察的任务"
        description="创建任务后，这里会展示该任务的运行阶段与工具调用。"
      />

      <template v-else>
        <div class="flex flex-wrap items-center gap-2">
          <StatusBadge v-if="run" :status="run.status" kind="run" />
          <Badge v-else variant="muted">尚无执行运行</Badge>
          <span class="text-[11px] text-muted-foreground">{{ tokenText }}</span>
        </div>

        <p class="line-clamp-2 text-sm font-medium leading-relaxed" :title="task.objective">
          {{ task.objective }}
        </p>

        <div
          v-if="banner"
          :class="['flex items-start gap-2.5 rounded-lg border px-3 py-2.5', banner.toneClass]"
          role="status"
          :data-execution-state="view.executionState"
        >
          <component
            :is="banner.icon"
            :class="[
              'mt-0.5 h-4 w-4 shrink-0',
              view.executionState === 'running' ? 'animate-spin' : '',
            ]"
            aria-hidden="true"
          />
          <div class="min-w-0">
            <p class="text-xs font-semibold">{{ banner.title }}</p>
            <p class="mt-0.5 text-[11px] leading-relaxed opacity-90">{{ banner.description }}</p>
          </div>
        </div>

        <ol class="grid gap-4 sm:grid-cols-4 sm:gap-2">
          <li
            v-for="(stage, index) in stages"
            :key="stage.key"
            class="relative flex items-start gap-3 sm:flex-col sm:gap-2"
            :data-stage="stage.key"
            :data-state="stage.state"
          >
            <div
              v-if="index < stages.length - 1"
              class="absolute left-[15px] top-9 h-[calc(100%-4px)] w-px bg-border sm:left-8 sm:top-[15px] sm:h-px sm:w-[calc(100%-8px)]"
              aria-hidden="true"
            />
            <div
              :class="[
                'relative z-10 flex h-8 w-8 shrink-0 items-center justify-center rounded-full border',
                circleClass(stage.state),
              ]"
            >
              <Check v-if="stage.state === 'completed'" class="h-4 w-4" aria-hidden="true" />
              <Loader2
                v-else-if="stage.state === 'active'"
                class="h-4 w-4 animate-spin"
                aria-hidden="true"
              />
              <Clock3 v-else-if="stage.state === 'waiting'" class="h-4 w-4" aria-hidden="true" />
              <X v-else-if="stage.state === 'failed'" class="h-4 w-4" aria-hidden="true" />
              <Ban v-else-if="stage.state === 'cancelled'" class="h-4 w-4" aria-hidden="true" />
              <Minus v-else-if="stage.state === 'skipped'" class="h-4 w-4" aria-hidden="true" />
              <CircleDashed
                v-else-if="stage.state === 'unknown'"
                class="h-4 w-4"
                aria-hidden="true"
              />
              <Circle v-else class="h-3.5 w-3.5" aria-hidden="true" />
            </div>
            <div class="min-w-0 pt-0.5">
              <p class="text-xs font-semibold">{{ stage.title }}</p>
              <p class="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
                {{ stage.description }}
              </p>
              <p class="mt-1 text-[10px] font-medium tracking-wide text-muted-foreground/80">
                {{ PIPELINE_STATE_LABELS[stage.state] }}
              </p>
            </div>
          </li>
        </ol>
      </template>
    </CardContent>
  </Card>
</template>
