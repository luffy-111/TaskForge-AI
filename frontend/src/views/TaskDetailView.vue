<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  CalendarClock,
  CircleAlert,
  FileQuestion,
  FolderOpen,
  RefreshCw,
  Trash2,
  XCircle,
} from 'lucide-vue-next'
import { toast } from 'vue-sonner'
import PageHeader from '@/components/app/PageHeader.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import ErrorState from '@/components/app/ErrorState.vue'
import RunHistory from '@/components/app/RunHistory.vue'
import RunSummary from '@/components/app/RunSummary.vue'
import TokenUsageCard from '@/components/app/TokenUsageCard.vue'
import ExecutionTimeline from '@/components/app/ExecutionTimeline.vue'
import ToolCallsPanel from '@/components/app/ToolCallsPanel.vue'
import FinalAnswerCard from '@/components/app/FinalAnswerCard.vue'
import RealtimeStatus from '@/components/app/RealtimeStatus.vue'
import RealtimeEvents from '@/components/app/RealtimeEvents.vue'
import TaskApprovalCard from '@/components/app/TaskApprovalCard.vue'
import { Button, buttonVariants } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { Skeleton } from '@/components/ui/skeleton'
import { useTaskDetailStore } from '@/stores/taskDetail'
import { useRunStreamStore, type RealtimeStatus as RealtimeStatusValue } from '@/stores/runStream'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/lib/format'
import type { RunStatus } from '@/types/api'

const route = useRoute()
const router = useRouter()
const store = useTaskDetailStore()
const stream = useRunStreamStore()
const auth = useAuthStore()

const TERMINAL_RUN_STATUSES = new Set<RunStatus>(['completed', 'failed', 'cancelled'])

const cancelOpen = ref(false)
const cancelError = ref<string | null>(null)
const deleteOpen = ref(false)
const deleteError = ref<string | null>(null)
const focusFailureRequest = ref(0)
let disposed = false

interface FailureSummary {
  message: string
  source: string
  stepId: string | null
  long: boolean
}

/**
 * 失败摘要只使用已加载的权威记录：ExecutionStep.error_message 优先，
 * 其次 ToolResult.error_message；Task / Run 没有独立的 failure_reason 字段。
 * 仅在 Task 或 Run 已确认 failed 时展示，普通步骤失败不等同于任务失败。
 */
const failureInfo = computed<FailureSummary | null>(() => {
  const taskFailed = store.task?.status === 'failed'
  const runFailed = store.run?.status === 'failed'
  if (!taskFailed && !runFailed) {
    return null
  }
  const steps = store.steps
    .slice()
    .sort(
      (left, right) =>
        right.plan_version - left.plan_version ||
        left.step_index - right.step_index ||
        left.id.localeCompare(right.id),
    )
  const step =
    steps.find((item) => item.status === 'failed' && item.error_message) ??
    steps.find((item) => item.error_message)
  if (step?.error_message) {
    return {
      message: step.error_message,
      source: `执行步骤 · ${step.name}`,
      stepId: step.id,
      long: isLongMessage(step.error_message),
    }
  }
  const results = store.toolResults
    .slice()
    .sort((left, right) => right.attempt_number - left.attempt_number)
  const result =
    results.find((item) => item.outcome === 'failed' && item.error_message) ??
    results.find((item) => item.error_message)
  if (result?.error_message) {
    const call = store.toolCalls.find((item) => item.id === result.tool_call_id)
    return {
      message: result.error_message,
      source: call
        ? `工具结果 · ${call.tool_name}（第 ${result.attempt_number} 次尝试）`
        : `工具结果（第 ${result.attempt_number} 次尝试）`,
      stepId: null,
      long: isLongMessage(result.error_message),
    }
  }
  return { message: '', source: '', stepId: null, long: false }
})

function isLongMessage(message: string): boolean {
  return message.length > 180 || message.split('\n').length > 3
}

function locateFailure(): void {
  focusFailureRequest.value += 1
}

const taskId = computed(() => String(route.params.taskId ?? ''))
const routeRunId = computed(() =>
  typeof route.params.runId === 'string' && route.params.runId ? route.params.runId : null,
)

const displayedRealtimeStatus = computed<RealtimeStatusValue>(() => {
  if (store.task && store.isTerminal) {
    return 'ended'
  }
  if (store.run && TERMINAL_RUN_STATUSES.has(store.run.status)) {
    return 'ended'
  }
  return stream.status
})

const lastSyncedText = computed(() => {
  if (store.isTerminal) {
    return '任务已进入终态，已停止自动刷新'
  }
  if (!store.lastUpdated) {
    return ''
  }
  const time = new Date(store.lastUpdated).toLocaleTimeString('zh-CN', { hour12: false })
  if (stream.status === 'live') {
    return `实时更新中 · 最近同步 ${time}`
  }
  if (stream.status === 'connecting' || stream.status === 'reconnecting') {
    return `正在连接实时更新 · 最近同步 ${time}`
  }
  return `实时更新暂不可用 · 每 5 秒使用权威 REST 同步（最近 ${time}）`
})

const footerHint = computed(() => {
  if (store.isTerminal) {
    return '执行已结束；本页展示来自权威 REST 接口的历史记录，分页数量会明确标注。'
  }
  if (stream.status === 'live') {
    return '实时更新中；执行步骤、工具调用与最终回答仍以权威 REST 数据为准，分页数量会明确标注。'
  }
  if (stream.status === 'unavailable' || stream.status === 'projection_error') {
    return '实时更新暂不可用；当前使用有界 REST 同步，不宣称已恢复全部实时事件。'
  }
  return '正在建立实时更新；当前展示已确认的权威数据，分页数量会明确标注。'
})

function syncStream(): void {
  if (disposed) {
    return
  }
  const task = store.task
  const run = store.run
  if (!task || !run) {
    stream.stop('unmount')
    return
  }
  if (store.isTerminal || TERMINAL_RUN_STATUSES.has(run.status)) {
    stream.showTerminalRun({ taskId: task.id, runId: run.id })
    return
  }
  if (stream.runId === run.id && stream.status !== 'idle' && stream.status !== 'ended') {
    return
  }
  void stream.start({
    taskId: task.id,
    runId: run.id,
    taskStatus: task.status,
    runStatus: run.status,
  })
}

async function load(): Promise<void> {
  if (!taskId.value) {
    return
  }
  await store.openTask(taskId.value, routeRunId.value)
  if (!disposed) {
    store.startPolling(taskId.value, 'fallback')
    syncStream()
  }
}

function onApprovalDecided(): void {
  void store.syncLive()
}

function selectRun(runId: string): void {
  if (runId === routeRunId.value) {
    return
  }
  void router.replace({
    name: 'task-run',
    params: { taskId: taskId.value, runId },
  })
}

function askCancel(): void {
  cancelError.value = null
  cancelOpen.value = true
}

async function confirmCancel(): Promise<void> {
  cancelError.value = null
  const result = await store.cancelTask()
  if (result.ok) {
    toast.success(result.message)
    cancelOpen.value = false
  } else {
    cancelError.value = result.message
  }
}

function askDelete(): void {
  deleteError.value = null
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  deleteError.value = null
  const result = await store.deleteTask()
  if (result.ok) {
    stream.stop('unmount')
    store.stopPolling()
    toast.success(result.message)
    deleteOpen.value = false
    await router.replace({ name: 'tasks' })
    return
  }
  deleteError.value = result.message
}

async function onRefresh(): Promise<void> {
  await store.refresh()
}

onMounted(() => {
  void load()
})

onUnmounted(() => {
  disposed = true
  // reset 同时中止连接并清空当前 Run 的事件/游标缓存，避免下次挂载短暂显示旧页面数据。
  stream.reset()
  store.stopPolling()
  // 使卸载后仍在途的请求失效，避免旧任务/旧 Run 的响应写回 Store。
  store.reset()
})

watch(taskId, () => {
  stream.stop('unmount')
  void load()
})

watch(routeRunId, (value) => {
  if (value && value !== store.selectedRunId) {
    void store.selectRun(value)
  }
})

watch([() => store.selectedRunId, () => store.run?.status, () => store.task?.status], () => {
  syncStream()
})

watch(
  () => auth.isAuthenticated,
  (authenticated) => {
    if (!authenticated) {
      stream.stop('logout')
    }
  },
)
</script>

<template>
  <div class="space-y-6" data-task-detail>
    <PageHeader
      eyebrow="任务详情"
      title="任务详情"
      description="查看任务目标、运行历史与 Agent 的真实执行记录。"
    >
      <template #actions>
        <RouterLink
          to="/tasks"
          :class="buttonVariants({ variant: 'outline' })"
          aria-label="返回任务列表"
        >
          <ArrowLeft class="h-4 w-4" aria-hidden="true" />
          返回任务列表
        </RouterLink>
        <Button
          variant="outline"
          :disabled="store.refreshing || store.taskLoading"
          @click="onRefresh"
        >
          <RefreshCw
            :class="['h-4 w-4', store.refreshing ? 'animate-spin' : '']"
            aria-hidden="true"
          />
          刷新
        </Button>
        <Button
          v-if="store.canDelete"
          variant="outline"
          class="text-destructive hover:bg-destructive/10 hover:text-destructive"
          :disabled="store.deleting"
          @click="askDelete"
        >
          <Trash2 class="h-4 w-4" aria-hidden="true" />
          删除任务
        </Button>
        <Button
          v-if="store.canCancel"
          variant="destructive"
          :disabled="store.cancelling"
          @click="askCancel"
        >
          <XCircle class="h-4 w-4" aria-hidden="true" />
          取消任务
        </Button>
      </template>
    </PageHeader>

    <div
      v-if="store.taskLoading && !store.task"
      class="grid gap-4 xl:grid-cols-[35fr_65fr]"
      aria-busy="true"
    >
      <div class="space-y-4">
        <Skeleton class="h-48" />
        <Skeleton class="h-64" />
      </div>
      <div class="space-y-4">
        <Skeleton class="h-40" />
        <Skeleton class="h-72" />
      </div>
    </div>

    <EmptyState
      v-else-if="store.taskNotFound || (store.taskError && !store.task)"
      :icon="FileQuestion"
      :title="store.taskNotFound ? '任务不存在或无权访问' : '任务详情加载失败'"
      :description="
        store.taskNotFound
          ? '任务 ID 非法、任务不存在，或当前账户无权访问该任务。'
          : (store.taskError ?? '请稍后重试。')
      "
    >
      <template #action>
        <div class="flex flex-wrap justify-center gap-2">
          <Button variant="outline" @click="load">重试</Button>
          <RouterLink to="/tasks" :class="buttonVariants({ variant: 'default' })">
            返回任务列表
          </RouterLink>
        </div>
      </template>
    </EmptyState>

    <template v-else-if="store.task">
      <div
        data-detail-layout
        class="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,35fr)_minmax(0,65fr)]"
      >
        <div
          data-detail-left
          class="contents xl:sticky xl:top-20 xl:block xl:space-y-4 xl:self-start"
        >
          <Card class="order-1 min-w-0" data-task-info>
            <CardHeader
              class="flex flex-row items-start justify-between gap-3 space-y-0 border-b bg-muted/30"
            >
              <CardTitle class="text-sm">任务信息</CardTitle>
              <StatusBadge :status="store.task.status" kind="task" />
            </CardHeader>
            <CardContent class="space-y-4 pt-4">
              <div>
                <p
                  class="text-[10px] font-medium uppercase tracking-[0.12em] text-muted-foreground"
                >
                  任务目标
                </p>
                <p
                  class="mt-1 whitespace-pre-wrap break-words text-sm font-medium leading-relaxed"
                  data-task-objective
                >
                  {{ store.task.objective }}
                </p>
              </div>

              <dl class="grid gap-2 text-[11px] sm:grid-cols-2 xl:grid-cols-1">
                <div
                  class="flex items-center justify-between gap-2 rounded-lg bg-muted/40 px-3 py-2"
                >
                  <dt class="shrink-0 text-muted-foreground">任务 ID</dt>
                  <dd
                    class="max-w-[65%] break-all text-right font-mono text-[10px]"
                    :title="store.task.id"
                  >
                    {{ store.task.id }}
                  </dd>
                </div>
                <div
                  class="flex items-center justify-between gap-2 rounded-lg bg-muted/40 px-3 py-2"
                >
                  <dt class="text-muted-foreground">创建时间</dt>
                  <dd class="tabular-nums">{{ formatDateTime(store.task.created_at) }}</dd>
                </div>
                <div
                  class="flex items-center justify-between gap-2 rounded-lg bg-muted/40 px-3 py-2"
                >
                  <dt class="text-muted-foreground">开始时间</dt>
                  <dd class="tabular-nums">{{ formatDateTime(store.task.started_at) }}</dd>
                </div>
                <div
                  class="flex items-center justify-between gap-2 rounded-lg bg-muted/40 px-3 py-2"
                >
                  <dt class="text-muted-foreground">结束时间</dt>
                  <dd class="tabular-nums">{{ formatDateTime(store.task.completed_at) }}</dd>
                </div>
              </dl>

              <p class="flex items-start gap-1.5 text-[10px] leading-relaxed text-muted-foreground">
                <CalendarClock class="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                结束时间为后端终态时间；仅凭创建时间不推算执行耗时。
              </p>
            </CardContent>
          </Card>

          <TaskApprovalCard
            v-if="store.waitingApproval && store.task"
            class="order-1 min-w-0"
            :task-id="store.task.id"
            :approval-id="stream.pendingApprovalId"
            @decided="onApprovalDecided"
          />

          <Card class="order-9 min-w-0">
            <CardHeader class="border-b bg-muted/30">
              <CardTitle class="flex items-center gap-2 text-sm">
                <FolderOpen class="h-4 w-4 text-muted-foreground" aria-hidden="true" />
                上下文文件
              </CardTitle>
            </CardHeader>
            <CardContent class="pt-4">
              <p
                class="rounded-lg border border-dashed px-3 py-3 text-[11px] leading-relaxed text-muted-foreground"
              >
                暂未开放：当前后端没有附件查询或上传 API，不展示任何虚构文件。
              </p>
            </CardContent>
          </Card>

          <RunHistory
            class="order-8 min-w-0"
            :runs="store.runs"
            :selected-run-id="store.selectedRunId"
            :total="store.runsTotal"
            :loading="store.runsLoading"
            :error="store.runsError"
            :truncated="store.runsTruncated"
            @select="selectRun"
            @retry="onRefresh"
          />
        </div>

        <div class="contents xl:block xl:space-y-4">
          <div
            v-if="failureInfo"
            data-failure-summary
            class="order-1 min-w-0 flex items-start gap-2.5 rounded-xl border border-destructive/25 bg-destructive/5 px-3 py-3"
          >
            <CircleAlert class="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-hidden="true" />
            <div class="min-w-0 flex-1 space-y-1.5">
              <p class="text-xs font-semibold text-destructive">任务执行失败</p>
              <template v-if="failureInfo.message">
                <p v-if="failureInfo.source" class="text-[10px] text-muted-foreground">
                  {{ failureInfo.source }}
                </p>
                <p
                  v-if="!failureInfo.long"
                  class="whitespace-pre-wrap break-words text-[11px] leading-relaxed text-destructive"
                  data-failure-message
                >
                  {{ failureInfo.message }}
                </p>
                <details v-else class="text-[11px] text-destructive" data-failure-message>
                  <summary class="cursor-pointer list-none">
                    <span class="line-clamp-2">{{ failureInfo.message }}</span>
                    <span class="mt-1 inline-block text-[10px] font-medium text-primary">
                      展开完整失败原因
                    </span>
                  </summary>
                  <pre
                    class="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md border border-destructive/20 bg-background/70 p-2 font-mono text-[10px] leading-relaxed"
                    >{{ failureInfo.message }}</pre>
                </details>
                <Button variant="outline" size="sm" @click="locateFailure"> 定位到执行步骤 </Button>
              </template>
              <p v-else class="text-[11px] leading-relaxed text-muted-foreground">
                后端未返回可确认的失败原因；以下执行步骤与工具结果来自权威持久化记录，请据此判断。
              </p>
            </div>
          </div>

          <div
            v-if="store.taskError"
            class="order-0 min-w-0 flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
            role="status"
          >
            <CircleAlert class="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            {{ store.taskError }}
          </div>

          <RealtimeStatus
            class="order-3 min-w-0"
            :status="displayedRealtimeStatus"
            :error-message="stream.errorMessage"
            :retry-attempt="stream.retryAttempt"
            :retry-delay-ms="stream.retryDelayMs"
            :last-event-at="stream.lastEventAt"
            :last-event-id="stream.lastEventId"
            :last-event-name="stream.lastEventName"
            :task-status="store.task?.status ?? null"
            @retry="stream.retryNow()"
          />

          <p
            v-if="store.lastUpdated"
            class="order-3 min-w-0 text-right text-[10px] text-muted-foreground"
            data-last-updated
          >
            {{ lastSyncedText }}
          </p>

          <RealtimeEvents
            v-if="stream.recentEvents.length > 0"
            class="order-3 min-w-0"
            :events="stream.recentEvents"
          />

          <RunSummary
            class="order-4 min-w-0"
            :run="store.run"
            :loading="store.runLoading"
            :error="store.runError"
            @retry="onRefresh"
          />

          <TokenUsageCard
            class="order-5 min-w-0"
            :usage="store.run?.token_usage ?? null"
            :run-number="store.run?.run_number ?? null"
          />

          <FinalAnswerCard class="order-2 min-w-0" :task="store.task" />

          <ExecutionTimeline
            class="order-6 min-w-0"
            :steps="store.steps"
            :total="store.stepsTotal"
            :run="store.run"
            :loading="store.stepsLoading"
            :error="store.stepsError"
            :has-more="store.stepsHasMore"
            :focus-step-id="failureInfo?.stepId ?? null"
            :focus-request="focusFailureRequest"
            @retry="onRefresh"
            @load-more="store.loadMoreSteps"
          />

          <ToolCallsPanel
            class="order-7 min-w-0"
            :calls="store.toolCalls"
            :results="store.toolResults"
            :calls-total="store.callsTotal"
            :results-total="store.resultsTotal"
            :loading="store.callsLoading || store.resultsLoading"
            :error="store.callsError"
            :results-error="store.resultsError"
            :has-more-calls="store.callsHasMore"
            :has-more-results="store.resultsHasMore"
            :history-status="store.run?.tool_history_status ?? 'available'"
            @retry="onRefresh"
            @load-more-calls="store.loadMoreCalls"
            @load-more-results="store.loadMoreResults"
          />
        </div>
      </div>

      <p class="text-[11px] leading-relaxed text-muted-foreground">
        {{ footerHint }}
      </p>
    </template>

    <ErrorState v-else-if="store.taskError" :description="store.taskError" @retry="load" />

    <Dialog
      :open="cancelOpen"
      title="取消任务"
      description="取消后任务进入已取消终态；历史执行记录仍可查看，外部工具副作用不会被回滚。"
      size="sm"
      @update:open="cancelOpen = $event"
    >
      <div class="space-y-4">
        <div class="rounded-lg bg-muted/60 px-3 py-2">
          <p class="line-clamp-3 text-xs leading-relaxed" :title="store.task?.objective">
            {{ store.task?.objective }}
          </p>
        </div>
        <div
          v-if="cancelError"
          class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          role="alert"
        >
          {{ cancelError }}
        </div>
        <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" :disabled="store.cancelling" @click="cancelOpen = false"
            >返回</Button
          >
          <Button variant="destructive" :loading="store.cancelling" @click="confirmCancel">
            确认取消
          </Button>
        </div>
      </div>
    </Dialog>

    <Dialog
      :open="deleteOpen"
      title="删除任务"
      description="删除后任务从列表与详情中隐藏；执行记录、工具结果与最终答案仍保留在服务端。"
      size="sm"
      @update:open="deleteOpen = $event"
    >
      <div class="space-y-4">
        <p class="line-clamp-3 text-xs leading-relaxed">{{ store.task?.objective }}</p>
        <div
          v-if="deleteError"
          class="rounded-lg border border-destructive/25 bg-destructive/5 px-3 py-2 text-xs text-destructive"
          role="alert"
        >
          {{ deleteError }}
        </div>
        <div class="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" :disabled="store.deleting" @click="deleteOpen = false">
            返回
          </Button>
          <Button variant="destructive" :loading="store.deleting" @click="confirmDelete">
            确认删除
          </Button>
        </div>
      </div>
    </Dialog>
  </div>
</template>
