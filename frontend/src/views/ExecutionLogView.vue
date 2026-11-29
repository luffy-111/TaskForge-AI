<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { ArrowRight, ChevronDown, ListTodo, ScrollText } from 'lucide-vue-next'
import PageHeader from '@/components/app/PageHeader.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import ErrorState from '@/components/app/ErrorState.vue'
import { Button, buttonVariants } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { taskApi } from '@/api/tasks'
import { errorMessage } from '@/lib/errors'
import { formatDateTime } from '@/lib/format'
import type { TaskListItem } from '@/types/api'

const PAGE_SIZE = 20
const router = useRouter()

const tasks = ref<TaskListItem[]>([])
const total = ref(0)
const page = ref(0)
const loading = ref(false)
const error = ref<string | null>(null)
const initialized = ref(false)

const hasMore = computed(() => tasks.value.length < total.value)

async function fetchPage(nextPage: number): Promise<void> {
  loading.value = true
  error.value = null
  try {
    const result = await taskApi.list(undefined, nextPage, PAGE_SIZE)
    const seen = new Set(tasks.value.map((task) => task.id))
    tasks.value = tasks.value.concat(result.items.filter((task) => !seen.has(task.id)))
    total.value = result.total
    page.value = nextPage
  } catch (cause) {
    error.value = errorMessage(cause, '任务列表加载失败，请稍后重试。')
  } finally {
    loading.value = false
    initialized.value = true
  }
}

function openTask(task: TaskListItem): void {
  void router.push({ name: 'task-detail', params: { taskId: task.id } })
}

onMounted(() => {
  void fetchPage(1)
})
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="执行日志"
      title="执行日志"
      description="当前后端不提供全局 Run 或日志查询 API；请先选择任务，再查看该任务真实 Run 的执行步骤与工具记录。"
    />

    <div
      class="flex items-start gap-2 rounded-lg border border-border bg-muted/30 px-3 py-2.5 text-[11px] leading-relaxed text-muted-foreground"
      role="note"
    >
      <ScrollText class="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      本页只做任务选择，不虚构全局日志或实时事件流；执行日志来自 REST 历史记录。
    </div>

    <ErrorState v-if="error && tasks.length === 0" :description="error" @retry="fetchPage(1)" />

    <Card v-else>
      <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
        <div class="space-y-1">
          <CardTitle class="flex items-center gap-2 text-sm">
            <ListTodo class="h-4 w-4 text-primary" aria-hidden="true" />
            选择任务
          </CardTitle>
          <p class="text-xs text-muted-foreground">
            按创建时间倒序，进入任务详情后查看 Run 执行记录
          </p>
        </div>
        <span class="text-xs text-muted-foreground">
          共 <span class="font-medium tabular-nums text-foreground">{{ total }}</span> 条
        </span>
      </CardHeader>

      <CardContent class="space-y-3 pt-4">
        <div v-if="loading && tasks.length === 0" class="space-y-2" aria-busy="true">
          <Skeleton v-for="index in 5" :key="index" class="h-16" />
        </div>

        <div
          v-else-if="error"
          class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ error }}
        </div>

        <EmptyState
          v-if="initialized && tasks.length === 0"
          :icon="ScrollText"
          title="还没有可查看的任务"
          description="创建任务后，可在此选择任务并查看其 Run 执行记录。"
        >
          <template #action>
            <RouterLink to="/tasks" :class="buttonVariants({ variant: 'default' })">
              前往任务管理
            </RouterLink>
          </template>
        </EmptyState>

        <template v-else-if="tasks.length > 0">
          <ul class="divide-y">
            <li v-for="task in tasks" :key="task.id">
              <button
                type="button"
                class="flex w-full flex-wrap items-center gap-3 px-1 py-3 text-left transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                :data-log-task-id="task.id"
                @click="openTask(task)"
              >
                <div
                  class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-muted text-muted-foreground"
                >
                  <ListTodo class="h-4 w-4" aria-hidden="true" />
                </div>
                <div class="min-w-0 flex-1">
                  <p class="line-clamp-2 text-sm font-medium leading-snug" :title="task.objective">
                    {{ task.objective }}
                  </p>
                  <p class="mt-0.5 text-[11px] text-muted-foreground">
                    <span class="font-mono">#{{ task.id.slice(0, 8) }}</span>
                    <span class="mx-1.5">·</span>
                    {{ formatDateTime(task.created_at) }}
                  </p>
                </div>
                <StatusBadge :status="task.status" kind="task" class="shrink-0" />
                <ArrowRight class="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              </button>
            </li>
          </ul>

          <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
            <p class="text-[11px] text-muted-foreground">
              已加载 {{ tasks.length }} / {{ total }} 条任务
            </p>
            <Button
              v-if="hasMore"
              variant="outline"
              size="sm"
              :loading="loading"
              @click="fetchPage(page + 1)"
            >
              <ChevronDown class="h-3.5 w-3.5" aria-hidden="true" />
              加载更多任务
            </Button>
          </div>
        </template>
      </CardContent>
    </Card>
  </div>
</template>
