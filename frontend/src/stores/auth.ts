import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { authApi, type RegisterPayload } from '@/api/auth'
import type { LoginResult, TokenPair, UserPublic } from '@/types/api'

/**
 * 访问令牌与刷新令牌仅保存在内存中，绝不写入 localStorage/sessionStorage。
 * 页面刷新后需要重新登录；刷新令牌轮换由后端负责。
 */
export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string | null>(null)
  const refreshToken = ref<string | null>(null)
  const user = ref<UserPublic | null>(null)
  // Login/logout changes the private-data generation; token refresh does not.
  const sessionEpoch = ref(0)
  const isAuthenticated = computed(() => accessToken.value !== null)

  /**
   * 每次登录/退出都会递增；异步刷新返回后若代际已变化，
   * 说明期间发生了退出或重新登录，必须丢弃晚到的结果。
   */
  let generation = 0
  let refreshPromise: Promise<string | null> | null = null

  function setSession(result: LoginResult): void {
    generation += 1
    sessionEpoch.value += 1
    accessToken.value = result.access_token
    refreshToken.value = result.refresh_token
    user.value = result.user
  }

  function applyTokens(pair: TokenPair): void {
    accessToken.value = pair.access_token
    refreshToken.value = pair.refresh_token
  }

  function clear(): void {
    generation += 1
    sessionEpoch.value += 1
    refreshPromise = null
    accessToken.value = null
    refreshToken.value = null
    user.value = null
  }

  async function login(email: string, password: string): Promise<void> {
    const result = await authApi.login({ email, password })
    setSession(result)
  }

  async function register(payload: RegisterPayload): Promise<void> {
    await authApi.register(payload)
  }

  async function refreshSession(): Promise<string | null> {
    if (refreshPromise) {
      return refreshPromise
    }
    const token = refreshToken.value
    if (!token) {
      return null
    }
    const startedAt = generation
    refreshPromise = (async () => {
      try {
        const pair = await authApi.refresh(token)
        if (generation !== startedAt) {
          return null
        }
        applyTokens(pair)
        return pair.access_token
      } catch {
        if (generation === startedAt) {
          clear()
        }
        return null
      } finally {
        refreshPromise = null
      }
    })()
    return refreshPromise
  }

  async function logout(): Promise<void> {
    const token = refreshToken.value
    const access = accessToken.value
    clear()
    if (token && access) {
      try {
        await authApi.logout(token, access)
      } catch {
        // 后端只撤销 refresh session；本地状态已清理，退出仍视为完成。
      }
    }
  }

  return {
    accessToken,
    refreshToken,
    user,
    sessionEpoch,
    isAuthenticated,
    login,
    register,
    refreshSession,
    logout,
    clear,
  }
})
