export type ThemeMode = 'light' | 'dark' | 'system'

export const THEME_STORAGE_KEY = 'taskforge.theme'
export const THEMES: readonly ThemeMode[] = ['light', 'dark', 'system'] as const

export function isThemeMode(value: unknown): value is ThemeMode {
  return value === 'light' || value === 'dark' || value === 'system'
}

export function readStoredTheme(storage: Storage | undefined = getStorage()): ThemeMode {
  try {
    const value = storage?.getItem(THEME_STORAGE_KEY)
    return isThemeMode(value) ? value : 'system'
  } catch {
    return 'system'
  }
}

export function writeStoredTheme(
  mode: ThemeMode,
  storage: Storage | undefined = getStorage(),
): void {
  try {
    storage?.setItem(THEME_STORAGE_KEY, mode)
  } catch {
    // 隐私模式或存储被禁用时静默降级；主题仍作用于当前页面。
  }
}

export function resolveTheme(mode: ThemeMode, systemDark: boolean): 'light' | 'dark' {
  if (mode === 'system') {
    return systemDark ? 'dark' : 'light'
  }
  return mode
}

export function systemPrefersDark(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches
}

export function applyDocumentTheme(resolved: 'light' | 'dark'): void {
  if (typeof document === 'undefined') {
    return
  }
  const root = document.documentElement
  root.classList.toggle('dark', resolved === 'dark')
  root.style.colorScheme = resolved
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) {
    meta.setAttribute('content', resolved === 'dark' ? '#0b1120' : '#f8fafc')
  }
}

function getStorage(): Storage | undefined {
  try {
    return typeof window === 'undefined' ? undefined : window.localStorage
  } catch {
    return undefined
  }
}
