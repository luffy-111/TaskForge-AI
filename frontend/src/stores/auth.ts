import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { authApi, type RegisterPayload } from '@/api/auth'
import type { LoginResult, TokenPair, UserPublic } from '@/types/api'

/**
 * Access and refresh tokens are held in memory only (SECURITY.md 1.1/1.2:
 * never localStorage). A page reload therefore requires re-authentication in
 * this skeleton; persistent storage will be revisited with the cookie-based
 * refresh flow in a later batch.
 */
export const useAuthStore = defineStore('auth', () => {
  const accessToken = ref<string | null>(null)
  const refreshToken = ref<string | null>(null)
  const user = ref<UserPublic | null>(null)
  const isAuthenticated = computed(() => accessToken.value !== null)

  function setSession(result: LoginResult): void {
    accessToken.value = result.access_token
    refreshToken.value = result.refresh_token
    user.value = result.user
  }

  function setTokens(pair: TokenPair): void {
    accessToken.value = pair.access_token
    refreshToken.value = pair.refresh_token
  }

  function clear(): void {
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

  async function logout(): Promise<void> {
    const token = refreshToken.value
    if (token) {
      try {
        await authApi.logout(token)
      } catch {
        // logout is idempotent server-side; clearing local state is enough
      }
    }
    clear()
  }

  return {
    accessToken,
    refreshToken,
    user,
    isAuthenticated,
    login,
    register,
    logout,
    clear,
    setTokens,
  }
})