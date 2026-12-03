<script setup lang="ts">
import { Toaster } from 'vue-sonner'
import { useThemeStore } from '@/stores/theme'

const theme = useThemeStore()
</script>

<template>
  <RouterView />
  <Toaster
    position="bottom-right"
    :theme="theme.resolved"
    :rich-colors="true"
    close-button
    :duration="4000"
    :offset="{ bottom: '1.5rem', right: '1.5rem' }"
    :mobile-offset="{
      bottom: 'calc(1rem + env(safe-area-inset-bottom))',
      left: '1rem',
      right: '1rem',
    }"
    container-aria-label="通知"
  />
</template>
