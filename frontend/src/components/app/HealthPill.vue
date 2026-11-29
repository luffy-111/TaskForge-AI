<script setup lang="ts">
import { computed } from 'vue'
import { useHealthStore } from '@/stores/health'
import {
  HEALTH_STATUS_LABELS,
  HEALTH_STATUS_TONES,
  CHECK_LABELS,
  CHECK_VALUE_LABELS,
  RUNTIME_STATUS,
} from '@/lib/health'
import { Tooltip } from '@/components/ui/tooltip'

const health = useHealthStore()

const statusLabel = computed(() => HEALTH_STATUS_LABELS[health.status] ?? '检测中')
const dotClass = computed(() => HEALTH_STATUS_TONES[health.status] ?? 'bg-slate-400')

const detail = computed(() => {
  const entries = Object.entries(health.checks)
  const base =
    entries.length === 0
      ? health.status === 'unreachable'
        ? '无法连接健康检查端点'
        : '尚未获取检查结果'
      : entries
          .map(
            ([key, value]) => `${CHECK_LABELS[key] ?? key}：${CHECK_VALUE_LABELS[value] ?? value}`,
          )
          .join(' · ')
  return `${base} · Agent Runtime：${RUNTIME_STATUS.label}`
})
</script>

<template>
  <Tooltip :content="detail">
    <template #trigger>
      <div
        class="inline-flex h-8 cursor-help items-center gap-2 rounded-full border bg-card px-3 text-xs text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        role="status"
        tabindex="0"
        :aria-label="`基础服务状态：${statusLabel}`"
      >
        <span
          :class="[
            'h-1.5 w-1.5 rounded-full',
            dotClass,
            health.status === 'ready' ? 'animate-pulse' : '',
          ]"
          aria-hidden="true"
        />
        <span class="hidden sm:inline">{{ statusLabel }}</span>
      </div>
    </template>
  </Tooltip>
</template>
