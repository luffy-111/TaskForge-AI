<script setup lang="ts">
import { AlertTriangle, RotateCcw } from 'lucide-vue-next'
import { Button } from '@/components/ui/button'

withDefaults(
  defineProps<{
    title?: string
    description: string
    retryLabel?: string
  }>(),
  { title: '加载失败', retryLabel: '重试' },
)

defineEmits<{
  retry: []
}>()
</script>

<template>
  <div
    class="flex flex-col items-center justify-center rounded-xl border border-destructive/20 bg-destructive/5 px-6 py-10 text-center"
    role="alert"
  >
    <div
      class="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-destructive/10 text-destructive"
    >
      <AlertTriangle class="h-5 w-5" aria-hidden="true" />
    </div>
    <p class="text-sm font-medium">{{ title }}</p>
    <p class="mt-1 max-w-md text-xs leading-relaxed text-muted-foreground">{{ description }}</p>
    <Button variant="outline" size="sm" class="mt-4" @click="$emit('retry')">
      <RotateCcw class="h-3.5 w-3.5" aria-hidden="true" />
      {{ retryLabel }}
    </Button>
  </div>
</template>
