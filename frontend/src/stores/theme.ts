import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  applyDocumentTheme,
  readStoredTheme,
  resolveTheme,
  systemPrefersDark,
  writeStoredTheme,
  type ThemeMode,
} from '@/lib/theme'

const QUERY = '(prefers-color-scheme: dark)'

/**
 * 主题状态。持久化仅使用 localStorage 的 `taskforge.theme`，
 * 不涉及任何认证数据。系统主题监听器只注册一次。
 */
export const useThemeStore = defineStore('theme', () => {
  const mode = ref<ThemeMode>(readStoredTheme())
  const systemDark = ref(systemPrefersDark())
  const resolved = computed(() => resolveTheme(mode.value, systemDark.value))

  let mediaQuery: MediaQueryList | null = null
  let initialized = false

  function onSystemChange(event: MediaQueryListEvent): void {
    systemDark.value = event.matches
    if (mode.value === 'system') {
      applyDocumentTheme(resolved.value)
    }
  }

  function syncSystemListener(): void {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return
    }
    if (mediaQuery === null) {
      mediaQuery = window.matchMedia(QUERY)
      if (typeof mediaQuery.addEventListener === 'function') {
        mediaQuery.addEventListener('change', onSystemChange)
      } else {
        // Safari < 14 回退。
        mediaQuery.addListener(onSystemChange)
      }
    }
  }

  function init(): void {
    if (initialized) {
      return
    }
    initialized = true
    syncSystemListener()
    applyDocumentTheme(resolved.value)
  }

  function apply(): void {
    applyDocumentTheme(resolved.value)
  }

  function setMode(next: ThemeMode): void {
    mode.value = next
    writeStoredTheme(next)
    apply()
  }

  function cycle(): void {
    const order: ThemeMode[] = ['light', 'dark', 'system']
    const index = order.indexOf(mode.value)
    setMode(order[(index + 1) % order.length] ?? 'system')
  }

  /** 仅供测试或未来设置页使用；应用正常运行期间不会调用。 */
  function dispose(): void {
    if (mediaQuery) {
      if (typeof mediaQuery.removeEventListener === 'function') {
        mediaQuery.removeEventListener('change', onSystemChange)
      } else {
        mediaQuery.removeListener(onSystemChange)
      }
    }
    mediaQuery = null
    initialized = false
  }

  return {
    mode,
    resolved,
    systemDark,
    init,
    apply,
    setMode,
    cycle,
    dispose,
  }
})
