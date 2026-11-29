<script setup lang="ts">
import { computed } from 'vue'
import { AlertTriangle, ShieldCheck, Wrench } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import StatusBadge from '@/components/app/StatusBadge.vue'
import JsonViewer from '@/components/app/JsonViewer.vue'
import { RISK_LEVEL_LABELS } from '@/lib/labels'
import { durationBetween, formatDurationMs } from '@/lib/format'
import type { ToolCall, ToolResult, ToolOutcome } from '@/types/api'

const props = defineProps<{
  call: ToolCall
  results: ToolResult[]
  resultsUnavailable: boolean
}>()

const OUTCOME_LABELS: Record<ToolOutcome, string> = {
  succeeded: '成功',
  failed: '失败',
  uncertain: '结果未知',
}

const outcomeTone: Record<ToolOutcome, 'success' | 'destructive' | 'warning'> = {
  succeeded: 'success',
  failed: 'destructive',
  uncertain: 'warning',
}

const attempts = computed(() => {
  if (props.results.length > 0) {
    return Math.max(...props.results.map((result) => result.attempt_number))
  }
  return Math.max(props.call.retry_count + 1, 1)
})

const duration = computed(() => {
  const byCall = durationBetween(props.call.started_at, props.call.completed_at)
  if (byCall !== '—') {
    return byCall
  }
  const latest = props.results[props.results.length - 1]
  return formatDurationMs(latest?.execution_time_ms)
})

const pendingText = computed(() => {
  if (props.resultsUnavailable) {
    return '工具结果加载失败，无法确认本次调用的输出。'
  }
  if (props.call.status === 'pending' || props.call.status === 'running') {
    return '工具尚未返回结果。'
  }
  if (props.call.status === 'completed') {
    return '后端未返回工具结果记录。'
  }
  return '后端未返回结果记录；调用状态为失败、超时或未知。'
})
</script>

<template>
  <article
    class="rounded-xl border bg-background"
    :data-tool-call-id="call.id"
    :data-tool-status="call.status"
  >
    <header class="flex flex-wrap items-center gap-2 border-b bg-muted/20 px-3 py-2.5">
      <div
        class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
      >
        <Wrench class="h-3.5 w-3.5" aria-hidden="true" />
      </div>
      <span class="min-w-0 truncate font-mono text-xs font-semibold" :title="call.tool_name">
        {{ call.tool_name }}
      </span>
      <StatusBadge :status="call.status" kind="tool" />
      <Badge variant="outline">{{ RISK_LEVEL_LABELS[call.risk_level] }}</Badge>
      <Badge v-if="call.requires_approval" variant="warning">
        <ShieldCheck class="h-3 w-3" aria-hidden="true" />
        需审批
      </Badge>
      <span class="ml-auto text-[10px] tabular-nums text-muted-foreground">
        尝试 {{ attempts }} 次 · 耗时 {{ duration }}
      </span>
    </header>

    <div class="space-y-2.5 px-3 py-3">
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
        <span class="min-w-0 break-all font-mono">逻辑调用 {{ call.logical_call_id }}</span>
        <span v-if="call.tool_version" class="font-mono">v{{ call.tool_version }}</span>
        <span>重试次数 {{ call.retry_count }}</span>
      </div>

      <JsonViewer
        :value="call.input"
        label="输入"
        empty-text="后端未公开可展示的输入字段。"
        :default-open="true"
      />

      <div
        v-if="results.length === 0"
        class="rounded-lg border border-dashed px-3 py-2 text-[11px] leading-relaxed text-muted-foreground"
      >
        {{ pendingText }}
      </div>

      <ul v-else class="space-y-2">
        <li
          v-for="result in results"
          :key="result.id"
          class="rounded-lg border bg-muted/10 px-3 py-2.5"
          :data-tool-result-id="result.id"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span class="text-[11px] font-semibold">第 {{ result.attempt_number }} 次尝试</span>
            <Badge :variant="outcomeTone[result.outcome]">{{
              OUTCOME_LABELS[result.outcome]
            }}</Badge>
            <span
              v-if="result.execution_time_ms !== null"
              class="text-[10px] text-muted-foreground"
            >
              执行耗时 {{ formatDurationMs(result.execution_time_ms) }}
            </span>
            <span v-if="result.error_type" class="font-mono text-[10px] text-muted-foreground">
              {{ result.error_type }}
            </span>
          </div>
          <p
            v-if="result.error_message"
            class="mt-1.5 flex items-start gap-1.5 rounded-md border border-destructive/20 bg-destructive/5 px-2 py-1.5 text-[11px] leading-relaxed text-destructive"
          >
            <AlertTriangle class="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
            {{ result.error_message }}
          </p>
          <div class="mt-2">
            <JsonViewer
              :value="result.output"
              label="输出"
              empty-text="后端未公开可展示的输出字段。"
              :default-open="true"
            />
          </div>
        </li>
      </ul>
    </div>
  </article>
</template>
