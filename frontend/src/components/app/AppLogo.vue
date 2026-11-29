<script setup lang="ts">
import { computed } from 'vue'
import { Sparkles } from 'lucide-vue-next'
import { cn } from '@/lib/utils'

const props = withDefaults(
  defineProps<{
    size?: 'sm' | 'md' | 'lg'
    showText?: boolean
  }>(),
  { size: 'md', showText: true },
)

const box = computed(() => {
  if (props.size === 'sm') return 'h-8 w-8 rounded-lg'
  if (props.size === 'lg') return 'h-11 w-11 rounded-xl'
  return 'h-9 w-9 rounded-xl'
})

const icon = computed(() => {
  if (props.size === 'sm') return 'h-4 w-4'
  if (props.size === 'lg') return 'h-6 w-6'
  return 'h-5 w-5'
})
</script>

<template>
  <div class="flex items-center gap-2.5">
    <div
      :class="
        cn(
          'relative flex shrink-0 items-center justify-center bg-gradient-to-br from-indigo-500 via-violet-500 to-sky-500 text-white shadow-lg shadow-indigo-500/25',
          box,
        )
      "
      aria-hidden="true"
    >
      <Sparkles :class="icon" />
      <span class="absolute inset-0 rounded-[inherit] ring-1 ring-inset ring-white/25" />
    </div>
    <div v-if="showText" class="min-w-0 leading-tight">
      <div class="truncate text-[15px] font-semibold tracking-tight">TaskForge AI</div>
      <div class="truncate text-[11px] text-muted-foreground">智能任务工作台</div>
    </div>
  </div>
</template>
