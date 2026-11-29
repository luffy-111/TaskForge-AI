<script setup lang="ts">
import { computed } from 'vue'
import { Cpu, RefreshCw, ServerCog } from 'lucide-vue-next'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { useHealthStore } from '@/stores/health'
import {
  HEALTH_STATUS_LABELS,
  HEALTH_STATUS_TONES,
  CHECK_LABELS,
  CHECK_VALUE_LABELS,
  RUNTIME_STATUS,
} from '@/lib/health'

const health = useHealthStore()

const statusLabel = computed(() => HEALTH_STATUS_LABELS[health.status] ?? '检测中')
const dotClass = computed(() => HEALTH_STATUS_TONES[health.status] ?? 'bg-slate-400')
const checkEntries = computed(() => Object.entries(health.checks))
const checkpointDisabled = computed(() => health.checks.checkpoint === 'disabled')
const lastChecked = computed(() => {
  const at = health.snapshot?.checked_at
  return at ? new Date(at).toLocaleTimeString('zh-CN', { hour12: false }) : '—'
})
</script>

<template>
  <Card>
    <CardHeader class="flex flex-row items-start justify-between gap-3 space-y-0">
      <div class="space-y-1">
        <CardTitle class="flex items-center gap-2 text-sm">
          <ServerCog class="h-4 w-4 text-primary" aria-hidden="true" />
          系统状态
        </CardTitle>
        <p class="text-xs text-muted-foreground">基础服务就绪检查与 Agent 执行引擎状态分离展示</p>
      </div>
      <Button
        variant="ghost"
        size="icon"
        aria-label="刷新系统状态"
        :disabled="health.loading"
        @click="health.refresh()"
      >
        <RefreshCw :class="['h-4 w-4', health.loading ? 'animate-spin' : '']" aria-hidden="true" />
      </Button>
    </CardHeader>
    <CardContent class="space-y-4">
      <section class="space-y-3" aria-labelledby="base-health-heading">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2 text-sm font-medium">
            <span :class="['h-2 w-2 rounded-full', dotClass]" aria-hidden="true" />
            <span id="base-health-heading">基础服务</span>
            <span class="text-muted-foreground">·</span>
            <span :data-health-status="health.status">{{ statusLabel }}</span>
          </div>
          <span class="text-[11px] tabular-nums text-muted-foreground">{{ lastChecked }}</span>
        </div>

        <dl class="space-y-2">
          <div
            v-for="[key, value] in checkEntries"
            :key="key"
            class="flex items-center justify-between rounded-lg bg-muted/50 px-3 py-2 text-xs"
          >
            <dt class="font-medium text-muted-foreground">{{ CHECK_LABELS[key] ?? key }}</dt>
            <dd
              :class="[
                'font-medium',
                value === 'ok'
                  ? 'text-success dark:text-emerald-300'
                  : value === 'disabled'
                    ? 'text-muted-foreground'
                    : 'text-destructive',
              ]"
            >
              {{ CHECK_VALUE_LABELS[value] ?? value }}
            </dd>
          </div>
          <div
            v-if="checkEntries.length === 0"
            class="rounded-lg bg-muted/50 px-3 py-3 text-xs text-muted-foreground"
          >
            暂无基础服务检查结果。
          </div>
        </dl>

        <p
          v-if="checkpointDisabled"
          class="rounded-lg border border-border bg-background px-3 py-2 text-[11px] leading-relaxed text-muted-foreground"
        >
          Checkpoint 未启用表示该可选组件关闭，不代表基础服务故障。
        </p>
      </section>

      <div class="h-px bg-border" role="presentation" />

      <section class="space-y-2" aria-labelledby="runtime-heading">
        <div class="flex items-center justify-between gap-2">
          <p id="runtime-heading" class="flex items-center gap-2 text-xs font-semibold">
            <Cpu class="h-3.5 w-3.5 text-muted-foreground" aria-hidden="true" />
            Agent Runtime
          </p>
          <Badge variant="muted" data-runtime-status="not_provided">
            {{ RUNTIME_STATUS.label }}
          </Badge>
        </div>
        <p class="text-[11px] leading-relaxed text-muted-foreground">
          {{ RUNTIME_STATUS.description }}
        </p>
      </section>

      <p class="text-[11px] leading-relaxed text-muted-foreground">
        最近检查 {{ lastChecked }} · 每 30 秒轮询，页面隐藏时暂停。
      </p>
    </CardContent>
  </Card>
</template>
