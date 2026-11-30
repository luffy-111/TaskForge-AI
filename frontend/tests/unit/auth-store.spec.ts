import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { LoginResult, TokenPair } from '@/types/api'

vi.mock('@/api/auth', () => ({
  authApi: {
    login: vi.fn(),
    register: vi.fn(),
    refresh: vi.fn(),
    logout: vi.fn(),
  },
}))

import { authApi } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const loginResult: LoginResult = {
  access_token: 'access-1',
  refresh_token: 'refresh-1',
  token_type: 'Bearer',
  expires_in: 900,
  user: {
    id: 'user-1',
    email: 'user@example.com',
    nickname: '测试用户',
    created_at: '2026-01-01T00:00:00Z',
  },
}

const refreshed: TokenPair = {
  access_token: 'access-2',
  refresh_token: 'refresh-2',
  token_type: 'Bearer',
  expires_in: 900,
}

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(authApi.login).mockReset()
  vi.mocked(authApi.refresh).mockReset()
  vi.mocked(authApi.logout).mockReset()
})

describe('auth store', () => {
  it('keeps tokens in memory only', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    expect(store.accessToken).toBe('access-1')
    expect(store.refreshToken).toBe('refresh-1')
    expect(store.user?.nickname).toBe('测试用户')
    expect(store.isAuthenticated).toBe(true)
    expect(localStorage.length).toBe(0)
    expect(sessionStorage.length).toBe(0)
  })

  it('shares one refresh request between concurrent callers', async () => {
    const pending = deferred<TokenPair>()
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockReturnValue(pending.promise)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    const first = store.refreshSession()
    const second = store.refreshSession()
    expect(authApi.refresh).toHaveBeenCalledTimes(1)
    expect(authApi.refresh).toHaveBeenCalledWith('refresh-1')
    pending.resolve(refreshed)

    await expect(first).resolves.toBe('access-2')
    await expect(second).resolves.toBe('access-2')
    expect(store.accessToken).toBe('access-2')
    expect(store.refreshToken).toBe('refresh-2')
  })

  it('discards a refresh response that arrives after logout', async () => {
    const pending = deferred<TokenPair>()
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockReturnValue(pending.promise)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    const refresh = store.refreshSession()
    store.clear()
    pending.resolve(refreshed)

    await expect(refresh).resolves.toBeNull()
    expect(store.accessToken).toBeNull()
    expect(store.isAuthenticated).toBe(false)
  })

  it('clears local state before calling logout and disables the session', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.logout).mockResolvedValue(null)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    const loggingOut = store.logout()
    expect(store.accessToken).toBeNull()
    expect(store.refreshToken).toBeNull()
    expect(store.user).toBeNull()
    await loggingOut

    expect(authApi.logout).toHaveBeenCalledWith('refresh-1', 'access-1')
  })

  it('clears tokens when refresh fails', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockRejectedValue(new Error('expired'))
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.refreshSession()).resolves.toBeNull()
    expect(store.accessToken).toBeNull()
    expect(store.isAuthenticated).toBe(false)
  })
})

describe('auth session epoch', () => {
  it('changes on login/logout but not on an ordinary token refresh', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockResolvedValue(refreshed)
    const store = useAuthStore()
    const initial = store.sessionEpoch
    await store.login('user@example.com', 'password1')
    expect(store.sessionEpoch).toBe(initial + 1)

    await store.refreshSession()
    expect(store.sessionEpoch).toBe(initial + 1)

    store.clear()
    expect(store.sessionEpoch).toBe(initial + 2)
  })
})
