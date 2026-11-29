import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { healthApi } from '@/api/health'
import { createVisibilityPoller } from '@/lib/poller'
import type { HealthSnapshot } from '@/types/api'

const POLL_INTERVAL_MS = 30_000

export const useHealthStore = defineStore('health', () => {
  const snapshot = ref<HealthSnapshot | null>(null)
  const loading = ref(false)
  const lastError = ref(false)

  let requestId = 0
  let poller: ReturnType<typeof createVisibilityPoller> | null = null

  const status = computed(() => snapshot.value?.status ?? 'unknown')
  const checks = computed(() => snapshot.value?.checks ?? {})

  async function refresh(): Promise<void> {
    const current = ++requestId
    if (!snapshot.value) {
      loading.value = true
    }
    try {
      const result = await healthApi.ready()
      if (current !== requestId) {
        return
      }
      snapshot.value = result
      lastError.value = result.status === 'unreachable'
    } finally {
      if (current === requestId) {
        loading.value = false
      }
    }
  }

  function start(): void {
    if (poller === null) {
      poller = createVisibilityPoller(refresh, POLL_INTERVAL_MS)
    }
    poller.start()
  }

  function stop(): void {
    poller?.stop()
  }

  return { snapshot, loading, lastError, status, checks, refresh, start, stop }
})
