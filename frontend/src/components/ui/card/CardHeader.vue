<script setup lang="ts">
import { cn } from '@/lib/utils'
</script>

<template>
  <div :class="cn('flex flex-col gap-1.5 p-5', $attrs.class)">
    <slot />
  </div>
</template>
