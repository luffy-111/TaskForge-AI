<script setup lang="ts">
import { Toaster } from 'vue-sonner'
import { useThemeStore } from '@/stores/theme'

const theme = useThemeStore()
</script>

<template>
  <RouterView />
  <Toaster
    position="top-right"
    :theme="theme.resolved"
    :rich-colors="true"
    close-button
    :duration="4000"
  />
</template>
