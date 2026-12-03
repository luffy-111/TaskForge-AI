<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  CheckCircle2,
  ChevronDown,
  CircleAlert,
  Clock3,
  ListTodo,
  Plus,
  RefreshCw,
  ShieldCheck,
} from 'lucide-vue-next'
import PageHeader from '@/components/app/PageHeader.vue'
import KpiCard from '@/components/app/KpiCard.vue'
import RecentTasks from '@/components/app/RecentTasks.vue'
import AgentPipeline from '@/components/app/AgentPipeline.vue'
import ToolActivity from '@/components/app/ToolActivity.vue'
import HealthCard from '@/components/app/HealthCard.vue'
import TaskCreateDialog from '@/components/app/TaskCreateDialog.vue'
import ErrorState from '@/components/app/ErrorState.vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { useDashboardStore } from '@/stores/dashboard'
import { formatDateTime, formatNumber } from '@/lib/format'

const dashboard = useDashboardStore()
const createOpen = ref(false)

const lastUpdated = computed(() =>
  dashboard.updatedAt ? formatDateTime(new Date(dashboard.updatedAt).toISOString()) : '—',
)

onMounted(() => dashboard.start())
onUnmounted(() => dashboard.stop())

async function refresh(): Promise<void> {
  await dashboard.refresh()
}

function onCreated(): void {
  void dashboard.refresh()
}
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="运营总览"
      title="任务工作台"
      description="查看任务总量、未完成任务、待审批事项与基础服务就绪状态。所有指标均来自实时 API。"
    >
      <template #actions>
        <Button variant="outline" :disabled="dashboard.refreshing" @click="refresh">
          <RefreshCw
            :class="['h-4 w-4', dashboard.refreshing ? 'animate-spin' : '']"
            aria-hidden="true"
          />
          刷新
        </Button>
        <Button @click="createOpen = true">
          <Plus class="h-4 w-4" aria-hidden="true" />
          新建任务
        </Button>
      </template>
    </PageHeader>

    <ErrorState
      v-if="dashboard.error && !dashboard.initialized"
      :description="dashboard.error"
      @retry="refresh"
    />

    <template v-else>
      <div
        v-if="dashboard.error"
        class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
        role="status"
      >
        <CircleAlert class="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        {{ dashboard.error }} 部分指标显示为 “—”。
      </div>

      <section aria-label="关键指标">
        <div class="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
          <KpiCard
            label="全部任务"
            :value="dashboard.summary.total"
            :icon="ListTodo"
            hint="当前账户的全部历史任务"
            :loading="dashboard.loading"
          />
          <KpiCard
            label="未完成任务"
            :value="dashboard.summary.unfinished"
            :icon="Clock3"
            tone="info"
            hint="待执行 + 执行中 + 等待审批"
            :loading="dashboard.loading"
          />
          <KpiCard
            label="待审批"
            :value="dashboard.summary.pendingApprovals"
            :icon="ShieldCheck"
            tone="warning"
            hint="等待人工处理的审批请求"
            :loading="dashboard.loading"
          />
          <KpiCard
            label="已完成"
            :value="dashboard.summary.completed"
            :icon="CheckCircle2"
            tone="success"
            hint="全部已成功完成的任务"
            :loading="dashboard.loading"
          />
        </div>
      </section>

      <div class="grid gap-4 xl:grid-cols-3">
        <div class="space-y-4 xl:col-span-2">
          <RecentTasks
            :tasks="dashboard.recentTasks"
            :loading="dashboard.loading"
            @create="createOpen = true"
          />
          <AgentPipeline
            :task="dashboard.focusTask"
            :run="dashboard.focusRun"
            :steps="dashboard.focusSteps"
            :tool-calls="dashboard.focusToolCalls"
            :loading="dashboard.loading"
          />
        </div>

        <div class="space-y-4">
          <HealthCard />
          <ToolActivity
            :calls="dashboard.focusToolCalls"
            :task="dashboard.focusTask"
            :error="dashboard.focusToolCallsError"
            :loading="
              dashboard.loading || (dashboard.focusLoading && dashboard.focusToolCalls.length === 0)
            "
            @retry="refresh"
          />
          <Card>
            <CardContent class="space-y-2 pt-5">
              <p class="text-xs font-semibold">本批次能力边界</p>
              <p class="text-[11px] leading-relaxed text-muted-foreground">
                任务详情、Run 级 SSE
                实时执行与人工审批已开放；知识库仍在后续批次。工作台指标只展示已有 REST API
                的真实数据，不填充演示指标。
              </p>
              <p class="text-[10px] text-muted-foreground">
                数据更新于 {{ lastUpdated }} · 每 15 秒轮询，页面隐藏时暂停。
              </p>
            </CardContent>
          </Card>
        </div>
      </div>

      <div class="space-y-1.5 text-[11px] text-muted-foreground">
        <p>
          未完成任务为待执行、执行中、等待审批三项合计；待审批为审批请求计数，口径不同。最近任务
          {{ formatNumber(dashboard.recentTasks.length) }} 条。
        </p>
        <details class="group rounded-lg border bg-muted/20 px-3 py-2">
          <summary
            class="flex cursor-pointer list-none items-center justify-between gap-2 font-medium text-foreground/80"
          >
            指标口径说明
            <ChevronDown
              class="h-3.5 w-3.5 text-muted-foreground transition-transform group-open:rotate-180"
              aria-hidden="true"
            />
          </summary>
          <div class="mt-2 space-y-1 leading-relaxed">
            <p>全部任务：当前账户的全部历史任务。</p>
            <p>未完成任务：待执行、执行中、等待审批三个互斥状态的合计。</p>
            <p>待审批：审批请求计数，与任务状态口径不同，独立展示，不与任务数相加。</p>
            <p>已完成：全部已成功完成的任务。</p>
            <p>
              Token：Task.total_tokens 当前不会被后端更新，因此工作台不展示任务级 Token 汇总；运行级
              Token 仅在选中 Run 可用时显示。
            </p>
          </div>
        </details>
      </div>
    </template>

    <TaskCreateDialog v-model:open="createOpen" @created="onCreated" />
  </div>
</template>
