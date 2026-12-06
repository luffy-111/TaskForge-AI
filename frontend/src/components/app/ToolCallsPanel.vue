<script setup lang="ts">
import { computed } from 'vue'
import { RotateCcw, Wrench } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import EmptyState from '@/components/app/EmptyState.vue'
import ToolCallItem from '@/components/app/ToolCallItem.vue'
import JsonViewer from '@/components/app/JsonViewer.vue'
import { groupToolResults } from '@/lib/toolResults'
import type { ToolCall, ToolHistoryStatus, ToolResult, ToolOutcome } from '@/types/api'

const props = withDefaults(
  defineProps<{
    calls: ToolCall[]
    results: ToolResult[]
    callsTotal: number
    resultsTotal: number
    loading?: boolean
    error?: string | null
    resultsError?: string | null
    hasMoreCalls?: boolean
    hasMoreResults?: boolean
    historyStatus?: ToolHistoryStatus
  }>(),
  {
    loading: false,
    error: null,
    resultsError: null,
    hasMoreCalls: false,
    hasMoreResults: false,
    historyStatus: 'available',
  },
)

const emit = defineEmits<{
  retry: []
  loadMoreCalls: []
  loadMoreResults: []
}>()

const OUTCOME_LABELS: Record<ToolOutcome, string> = {
  succeeded: '成功',
  failed: '失败',
  uncertain: '结果未知',
}

const grouped = computed(() => groupToolResults(props.calls, props.results))
</script>

<template>
  <Card data-tool-calls-panel>
    <CardHeader
      class="flex flex-row items-start justify-between gap-3 space-y-0 border-b bg-muted/30"
    >
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <Wrench class="h-4 w-4 text-primary" aria-hidden="true" />
          工具调用
        </CardTitle>
        <p
          class="text-xs text-muted-foreground"
          title="输入与输出默认折叠；展开可查看完整 JSON。数据为后端白名单投影，按 tool_call_id + attempt_number 精确关联。"
        >
          输入与输出默认折叠，展开后可查看完整 JSON；调用参数与结果为后端白名单投影。
        </p>
      </div>
      <Badge variant="outline">{{ callsTotal }} 次调用</Badge>
    </CardHeader>

    <CardContent class="space-y-4 pt-4">
      <div v-if="loading && calls.length === 0" class="space-y-3" aria-busy="true">
        <Skeleton v-for="index in 3" :key="index" class="h-28" />
        <span class="sr-only" role="status">正在加载工具调用…</span>
      </div>

      <div
        v-else-if="error && calls.length === 0"
        class="rounded-lg border border-destructive/20 bg-destructive/5 px-4 py-6 text-center"
        role="alert"
      >
        <p class="text-sm font-medium">工具调用加载失败</p>
        <p class="mt-1 text-xs leading-relaxed text-muted-foreground">
          {{ error }} 这不代表本次运行没有调用记录。
        </p>
        <Button variant="outline" size="sm" class="mt-3" @click="emit('retry')">
          <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      </div>

      <EmptyState
        v-else-if="calls.length === 0"
        :icon="Wrench"
        :title="historyStatus === 'cleared' ? '工具日志已清理' : '本次运行没有工具调用'"
        :description="
          historyStatus === 'cleared'
            ? '该运行已结束超过保留期，历史工具日志已清理；这不代表运行从未调用工具，任务终态与最终答案仍以权威数据为准。'
            : historyStatus === 'retained'
              ? '工具日志因审批审计依赖被保留，未按常规保留期清理。'
              : 'Agent 使用纯推理完成或该运行尚未产生工具调用；不会用演示数据填充。'
        "
      />

      <template v-else>
        <div
          v-if="historyStatus === 'partial' || historyStatus === 'cleared'"
          class="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{
            historyStatus === 'cleared'
              ? '该运行的历史工具日志已清理。'
              : '部分历史工具日志已清理，剩余记录可能不完整。'
          }}
          这不代表运行从未调用工具；Task/Run 终态与最终答案不受影响。
        </div>
        <div
          v-if="error"
          class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ error }}
        </div>
        <div
          v-if="resultsError"
          class="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-amber-700 dark:text-amber-300"
          role="status"
        >
          {{ resultsError }}
          这不代表本次运行没有调用记录；输出可能不完整，失败状态不会被当作“没有结果”。
        </div>

        <div class="space-y-3">
          <ToolCallItem
            v-for="item in grouped.items"
            :key="item.call.id"
            :call="item.call"
            :results="item.results"
            :results-unavailable="Boolean(resultsError)"
          />
        </div>

        <section v-if="grouped.orphanResults.length > 0" class="space-y-2">
          <h3 class="text-xs font-semibold">未关联的工具结果</h3>
          <p class="text-[11px] leading-relaxed text-muted-foreground">
            以下结果存在真实的 tool_call_id，但对应调用未被当前分页加载；不按工具名称猜测归属。
          </p>
          <article
            v-for="result in grouped.orphanResults"
            :key="result.id"
            class="rounded-lg border border-dashed px-3 py-2.5"
          >
            <div class="flex flex-wrap items-center gap-2 text-[11px]">
              <span class="font-mono text-muted-foreground">
                tool_call_id {{ result.tool_call_id.slice(0, 8) }}
              </span>
              <Badge variant="outline">第 {{ result.attempt_number }} 次尝试</Badge>
              <Badge
                :variant="
                  result.outcome === 'succeeded'
                    ? 'success'
                    : result.outcome === 'failed'
                      ? 'destructive'
                      : 'warning'
                "
              >
                {{ OUTCOME_LABELS[result.outcome] }}
              </Badge>
            </div>
            <div class="mt-2">
              <JsonViewer :value="result.output" label="输出" />
            </div>
          </article>
        </section>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="text-[11px] text-muted-foreground">
            调用 {{ calls.length }} / {{ callsTotal }} 条 · 结果 {{ results.length }} /
            {{ resultsTotal }} 条
          </p>
          <div class="flex flex-wrap gap-2">
            <Button
              v-if="hasMoreCalls"
              variant="outline"
              size="sm"
              :loading="loading"
              @click="emit('loadMoreCalls')"
            >
              加载更多调用
            </Button>
            <Button
              v-if="hasMoreResults"
              variant="outline"
              size="sm"
              :loading="loading"
              @click="emit('loadMoreResults')"
            >
              加载更多结果
            </Button>
          </div>
        </div>
      </template>
    </CardContent>
  </Card>
</template>
