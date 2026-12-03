<script setup lang="ts">
import { RotateCcw, Timer, Workflow } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import StatusBadge from '@/components/app/StatusBadge.vue'
import { formatDateTime } from '@/lib/format'
import type { RunDetail } from '@/types/api'

withDefaults(
  defineProps<{
    run: RunDetail | null
    loading?: boolean
    error?: string | null
  }>(),
  { loading: false, error: null },
)

const emit = defineEmits<{
  retry: []
}>()
</script>

<template>
  <Card data-run-summary>
    <CardHeader class="flex flex-row items-center justify-between space-y-0 border-b bg-muted/30">
      <CardTitle class="flex items-center gap-2 text-sm">
        <Workflow class="h-4 w-4 text-primary" aria-hidden="true" />
        运行概览
      </CardTitle>
      <Badge v-if="run" variant="outline">运行 #{{ run.run_number }}</Badge>
    </CardHeader>
    <CardContent class="pt-4">
      <div v-if="loading && !run" class="space-y-2" aria-busy="true">
        <Skeleton class="h-5 w-1/3" />
        <Skeleton class="h-4 w-2/3" />
        <Skeleton class="h-4 w-1/2" />
      </div>

      <div
        v-else-if="error && !run"
        class="rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-4 text-center"
        role="alert"
      >
        <p class="text-xs font-medium">运行详情加载失败</p>
        <p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">{{ error }}</p>
        <Button variant="outline" size="sm" class="mt-3" @click="emit('retry')">
          <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
          重试
        </Button>
      </div>

      <p v-else-if="!run" class="text-xs text-muted-foreground">尚无执行运行。</p>

      <template v-else>
        <div class="flex flex-wrap items-center gap-2">
          <StatusBadge :status="run.status" kind="run" />
          <Badge variant="muted">重试 {{ run.retry_count }} 次</Badge>
          <Badge v-if="run.replan_count > 0" variant="warning">
            重规划 {{ run.replan_count }} 次
          </Badge>
        </div>

        <dl class="mt-3 grid gap-2 text-[11px] sm:grid-cols-2">
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">开始时间</dt>
            <dd class="mt-0.5 font-medium tabular-nums">{{ formatDateTime(run.started_at) }}</dd>
          </div>
          <div class="rounded-lg bg-muted/40 px-3 py-2">
            <dt class="text-muted-foreground">结束时间</dt>
            <dd class="mt-0.5 font-medium tabular-nums">{{ formatDateTime(run.completed_at) }}</dd>
          </div>
        </dl>

        <div class="mt-3 flex items-start gap-2 rounded-lg border bg-background px-3 py-2">
          <Timer class="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <p class="text-[11px] leading-relaxed text-muted-foreground">
            这是选中 Run 的记录；重试与重规划次数来自后端公开字段。
          </p>
        </div>
      </template>
    </CardContent>
  </Card>
</template>
