import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { isAxiosError } from '@/lib/errors'
import { authApi, type RegisterPayload } from '@/api/auth'
import type { LoginResult, TokenPair, UserPublic } from '@/types/api'

export type RefreshFailure = 'auth' | 'transient' | null

export interface LogoutResult {
  /** 只有服务端确认撤销后才为 true；本地清理本身不等于服务端成功。 */
  serverRevoked: boolean
}

function isDeterministicAuthFailure(error: unknown): boolean {
  if (!isAxiosError(error) || !error.response) {
    return false
  }
  return error.response.status === 401 || error.response.status === 403
}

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
  // Why the last refresh returned no Access Token. Transient failures keep the
  // Refresh Token so a later user action can recover instead of forcing logout.
  const refreshFailure = ref<RefreshFailure>(null)
  const isAuthenticated = computed(() => accessToken.value !== null)

  /**
   * 每次登录/退出都会递增；异步刷新返回后若代际已变化，
   * 说明期间发生了退出或重新登录，必须丢弃晚到的结果。
   */
  let generation = 0
  let refreshPromise: Promise<string | null> | null = null
  let logoutPromise: Promise<LogoutResult> | null = null

  function setSession(result: LoginResult): void {
    generation += 1
    sessionEpoch.value += 1
    accessToken.value = result.access_token
    refreshToken.value = result.refresh_token
    user.value = result.user
    refreshFailure.value = null
  }

  function applyTokens(pair: TokenPair): void {
    accessToken.value = pair.access_token
    refreshToken.value = pair.refresh_token
    refreshFailure.value = null
  }

  function clear(): void {
    generation += 1
    sessionEpoch.value += 1
    refreshPromise = null
    accessToken.value = null
    refreshToken.value = null
    user.value = null
    refreshFailure.value = null
  }

  /**
   * 服务暂时不可用时，Access Token 已不可信，但 Refresh Token 仍可能有效。
   * 停止一切受保护访问并递增代际，同时保留 Refresh Token 供后续恢复，
   * 不把临时故障伪装成服务端撤销或密码失效。
   */
  function markAccessUnavailable(): void {
    generation += 1
    sessionEpoch.value += 1
    accessToken.value = null
    refreshFailure.value = 'transient'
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
      refreshFailure.value = 'auth'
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
      } catch (error) {
        if (generation !== startedAt) {
          return null
        }
        if (isDeterministicAuthFailure(error)) {
          clear()
        } else {
          // 429 / 503 / 网络失败 / 超时：保留 Refresh Token，但不继续显示私有数据。
          markAccessUnavailable()
        }
        return null
      } finally {
        refreshPromise = null
      }
    })()
    return refreshPromise
  }

  async function logout(): Promise<LogoutResult> {
    if (logoutPromise) {
      return logoutPromise
    }
    const token = refreshToken.value
    clear()
    if (!token) {
      return { serverRevoked: true }
    }
    logoutPromise = (async () => {
      try {
        await authApi.logout(token)
        return { serverRevoked: true }
      } catch {
        // 本地已退出，但网络/限流/服务故障下无法确认服务端撤销。
        return { serverRevoked: false }
      } finally {
        logoutPromise = null
      }
    })()
    return logoutPromise
  }

  async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
    const startedAt = generation
    await authApi.changePassword(oldPassword, newPassword)
    // 服务端已撤销全部会话；除非期间已发生新的登录/退出，否则本地立即失效。
    if (generation === startedAt) {
      clear()
    }
  }

  return {
    accessToken,
    refreshToken,
    user,
    sessionEpoch,
    refreshFailure,
    isAuthenticated,
    login,
    register,
    refreshSession,
    logout,
    changePassword,
    clear,
  }
})
