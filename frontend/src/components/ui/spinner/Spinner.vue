<script setup lang="ts">
import { Loader2 } from 'lucide-vue-next'
import { cn } from '@/lib/utils'

defineProps<{
  label?: string
}>()
</script>

<template>
  <div class="inline-flex items-center gap-2 text-sm text-muted-foreground">
    <Loader2 :class="cn('h-4 w-4 animate-spin')" aria-hidden="true" />
    <span>{{ label ?? '加载中…' }}</span>
  </div>
</template>
