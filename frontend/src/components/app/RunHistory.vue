<script setup lang="ts">
import { computed } from 'vue'
import { History, RotateCcw } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import EmptyState from '@/components/app/EmptyState.vue'
import { sortRuns } from '@/lib/runSelection'
import { formatDateTime } from '@/lib/format'
import type { RunListItem } from '@/types/api'

const props = withDefaults(
  defineProps<{
    runs: RunListItem[]
    selectedRunId: string | null
    total: number
    loading?: boolean
    error?: string | null
    truncated?: boolean
  }>(),
  { loading: false, error: null, truncated: false },
)

const emit = defineEmits<{
  select: [runId: string]
  retry: []
}>()

const displayRuns = computed(() => sortRuns(props.runs).reverse())
</script>

<template>
  <Card data-run-history>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <History class="h-4 w-4 text-primary" aria-hidden="true" />
          执行记录
        </CardTitle>
        <p class="text-xs text-muted-foreground">选择运行查看其步骤、工具调用与 Token</p>
      </div>
      <Badge variant="outline">{{ total }} 次运行</Badge>
    </CardHeader>

    <CardContent class="space-y-3 pt-4">
      <div v-if="loading && runs.length === 0" class="space-y-2" aria-busy="true">
        <Skeleton v-for="index in 3" :key="index" class="h-14" />
      </div>

      <div
        v-else-if="error && runs.length === 0"
        class="rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-4 text-center"
        role="alert"
      >
        <p class="text-xs font-medium">执行记录加载失败</p>
        <p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">{{ error }}</p>
        <Button variant="outline" size="sm" class="mt-3" @click="emit('retry')">
          <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      </div>

      <EmptyState
        v-else-if="runs.length === 0"
        title="尚无执行记录"
        description="任务还没有产生可查询的 Run；创建后由调度器接管执行。"
      />

      <template v-else>
        <div
          v-if="error"
          class="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ error }}
        </div>

        <ul class="space-y-2">
          <li v-for="runItem in displayRuns" :key="runItem.id">
            <button
              type="button"
              :aria-pressed="runItem.id === selectedRunId"
              :data-run-id="runItem.id"
              :data-selected="runItem.id === selectedRunId ? 'true' : 'false'"
              :class="[
                'w-full rounded-lg border px-3 py-2.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                runItem.id === selectedRunId
                  ? 'border-primary/40 bg-primary/5'
                  : 'bg-background hover:bg-muted/40',
              ]"
              @click="emit('select', runItem.id)"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-xs font-semibold">运行 #{{ runItem.run_number }}</span>
                <StatusBadge :status="runItem.status" kind="run" />
                <span
                  v-if="runItem.id === selectedRunId"
                  class="ml-auto text-[10px] font-medium text-primary"
                >
                  当前查看
                </span>
              </div>
              <div class="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
                <span>开始 {{ formatDateTime(runItem.started_at) }}</span>
                <span>结束 {{ formatDateTime(runItem.completed_at) }}</span>
              </div>
              <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
                <span>重试 {{ runItem.retry_count }} 次</span>
                <span>重规划 {{ runItem.replan_count }} 次</span>
              </div>
            </button>
          </li>
        </ul>

        <p v-if="truncated" class="text-[10px] leading-relaxed text-muted-foreground">
          运行历史超过当前加载上限；列表可能不完整，不代表全部 Run 已展示。
        </p>
      </template>
    </CardContent>
  </Card>
</template>
