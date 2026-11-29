<script setup lang="ts">
import { computed, type Component } from 'vue'
import { Inbox } from 'lucide-vue-next'

const props = defineProps<{
  icon?: Component
  title: string
  description?: string
}>()

const resolvedIcon = computed(() => props.icon ?? Inbox)
</script>

<template>
  <div class="flex flex-col items-center justify-center px-6 py-12 text-center">
    <div
      class="mb-3 flex h-11 w-11 items-center justify-center rounded-xl bg-muted text-muted-foreground"
    >
      <component :is="resolvedIcon" class="h-5 w-5" aria-hidden="true" />
    </div>
    <p class="text-sm font-medium">{{ title }}</p>
    <p v-if="description" class="mt-1 max-w-sm text-xs leading-relaxed text-muted-foreground">
      {{ description }}
    </p>
    <div v-if="$slots.action" class="mt-4">
      <slot name="action" />
    </div>
  </div>
</template>
