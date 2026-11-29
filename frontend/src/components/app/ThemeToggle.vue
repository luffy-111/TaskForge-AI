<script setup lang="ts">
import { ref } from 'vue'
import { Monitor, Moon, Sun } from 'lucide-vue-next'
import { useThemeStore } from '@/stores/theme'
import { THEME_LABELS } from '@/lib/labels'
import type { ThemeMode } from '@/lib/theme'

const theme = useThemeStore()
const container = ref<HTMLElement | null>(null)

const OPTIONS: { value: ThemeMode; label: string; icon: typeof Sun }[] = [
  { value: 'light', label: THEME_LABELS.light, icon: Sun },
  { value: 'dark', label: THEME_LABELS.dark, icon: Moon },
  { value: 'system', label: THEME_LABELS.system, icon: Monitor },
]

function onKeydown(event: KeyboardEvent): void {
  const keys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End']
  if (!keys.includes(event.key)) {
    return
  }
  const radios = Array.from(
    container.value?.querySelectorAll<HTMLButtonElement>('[role="radio"]') ?? [],
  )
  const currentIndex = radios.indexOf(event.target as HTMLButtonElement)
  if (currentIndex < 0) {
    return
  }
  event.preventDefault()
  let nextIndex = currentIndex
  if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
    nextIndex = (currentIndex - 1 + OPTIONS.length) % OPTIONS.length
  } else if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
    nextIndex = (currentIndex + 1) % OPTIONS.length
  } else if (event.key === 'Home') {
    nextIndex = 0
  } else if (event.key === 'End') {
    nextIndex = OPTIONS.length - 1
  }
  const next = OPTIONS[nextIndex]
  if (next) {
    theme.setMode(next.value)
    radios[nextIndex]?.focus()
  }
}
</script>

<template>
  <div
    ref="container"
    class="inline-flex items-center gap-0.5 rounded-lg border bg-muted/60 p-0.5"
    role="radiogroup"
    aria-label="主题模式"
    @keydown="onKeydown"
  >
    <button
      v-for="option in OPTIONS"
      :key="option.value"
      type="button"
      role="radio"
      :aria-checked="theme.mode === option.value"
      :aria-label="option.label"
      :title="option.label"
      :tabindex="theme.mode === option.value ? 0 : -1"
      :class="[
        'inline-flex h-7 w-8 items-center justify-center rounded-md transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        theme.mode === option.value
          ? 'bg-background text-foreground shadow-sm ring-1 ring-border'
          : 'text-muted-foreground hover:text-foreground',
      ]"
      @click="theme.setMode(option.value)"
    >
      <component :is="option.icon" class="h-3.5 w-3.5" aria-hidden="true" />
    </button>
  </div>
</template>
