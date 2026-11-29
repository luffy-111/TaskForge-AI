<script setup lang="ts">
import { computed, type Component } from 'vue'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'
import { formatNumber } from '@/lib/format'

const props = withDefaults(
  defineProps<{
    label: string
    value: number | null
    icon: Component
    hint?: string
    tone?: 'primary' | 'success' | 'warning' | 'info'
    loading?: boolean
  }>(),
  { hint: undefined, tone: 'primary', loading: false },
)

const TONES: Record<string, string> = {
  primary: 'bg-primary/10 text-primary',
  success: 'bg-success/10 text-success dark:text-emerald-300',
  warning: 'bg-warning/10 text-amber-600 dark:text-amber-300',
  info: 'bg-info/10 text-info dark:text-sky-300',
}

const display = computed(() => (props.value === null ? '—' : formatNumber(props.value)))
</script>

<template>
  <div
    class="relative overflow-hidden rounded-xl border bg-card p-4 shadow-sm sm:p-5"
    :data-kpi="label"
    :data-value="value === null ? 'unknown' : value"
  >
    <div class="flex items-start justify-between gap-3">
      <div class="min-w-0">
        <p class="text-xs font-medium text-muted-foreground">{{ label }}</p>
        <Skeleton v-if="loading" class="mt-2 h-8 w-16" />
        <p v-else class="mt-1.5 text-2xl font-semibold tracking-tight tabular-nums">
          {{ display }}
        </p>
      </div>
      <div
        :class="
          cn(
            'flex h-9 w-9 shrink-0 items-center justify-center rounded-lg',
            TONES[tone] ?? TONES.primary,
          )
        "
      >
        <component :is="icon" class="h-4 w-4" aria-hidden="true" />
      </div>
    </div>
    <p v-if="hint" class="mt-2 text-[11px] leading-relaxed text-muted-foreground">{{ hint }}</p>
  </div>
</template>
