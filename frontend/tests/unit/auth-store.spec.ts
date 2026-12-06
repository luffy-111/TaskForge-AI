import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { AxiosError, AxiosHeaders } from 'axios'
import type { LoginResult, TokenPair } from '@/types/api'

vi.mock('@/api/auth', () => ({
  authApi: {
    login: vi.fn(),
    register: vi.fn(),
    refresh: vi.fn(),
    logout: vi.fn(),
    changePassword: vi.fn(),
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
  vi.mocked(authApi.changePassword).mockReset()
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
    await expect(loggingOut).resolves.toEqual({ serverRevoked: true })

    // Refresh-only logout: no Access Token is sent or required.
    expect(authApi.logout).toHaveBeenCalledWith('refresh-1')
  })

  it('reports unconfirmed server revocation instead of claiming success', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.logout).mockRejectedValue(new Error('network down'))
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.logout()).resolves.toEqual({ serverRevoked: false })
    expect(store.accessToken).toBeNull()
    expect(store.refreshToken).toBeNull()
  })

  it('deduplicates repeated logout calls and is safe without a refresh token', async () => {
    const pending = deferred<null>()
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.logout).mockReturnValue(pending.promise as Promise<null>)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    const first = store.logout()
    const second = store.logout()
    expect(authApi.logout).toHaveBeenCalledTimes(1)
    pending.resolve(null)
    await expect(first).resolves.toEqual({ serverRevoked: true })
    await expect(second).resolves.toEqual({ serverRevoked: true })

    await expect(store.logout()).resolves.toEqual({ serverRevoked: true })
    expect(authApi.logout).toHaveBeenCalledTimes(1)
  })

  it('clears tokens on a deterministic refresh auth failure', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockRejectedValue(
      new AxiosError('invalid', 'ERR_BAD_REQUEST', undefined, undefined, {
        data: { code: 40103, message: 'invalid' },
        status: 401,
        statusText: 'Unauthorized',
        headers: new AxiosHeaders(),
        config: { headers: new AxiosHeaders() } as never,
      }),
    )
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.refreshSession()).resolves.toBeNull()
    expect(store.accessToken).toBeNull()
    expect(store.refreshToken).toBeNull()
    expect(store.isAuthenticated).toBe(false)
    expect(store.refreshFailure).toBeNull()
  })

  it('retains the refresh token on 503 and stops protected access', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockRejectedValue(
      new AxiosError('unavailable', 'ERR_BAD_RESPONSE', undefined, undefined, {
        data: { code: 50301, message: 'unavailable' },
        status: 503,
        statusText: 'Service Unavailable',
        headers: new AxiosHeaders(),
        config: { headers: new AxiosHeaders() } as never,
      }),
    )
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.refreshSession()).resolves.toBeNull()
    expect(store.accessToken).toBeNull()
    expect(store.refreshToken).toBe('refresh-1')
    expect(store.isAuthenticated).toBe(false)
    expect(store.refreshFailure).toBe('transient')
  })

  it('retains the refresh token on network failure', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.refresh).mockRejectedValue(new Error('network'))
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.refreshSession()).resolves.toBeNull()
    expect(store.refreshToken).toBe('refresh-1')
    expect(store.refreshFailure).toBe('transient')
  })

  it('clears local credentials only after a successful password change', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.changePassword).mockResolvedValue(null)
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await store.changePassword('Password123', 'NewPassword456')
    expect(authApi.changePassword).toHaveBeenCalledWith('Password123', 'NewPassword456')
    expect(store.accessToken).toBeNull()
    expect(store.refreshToken).toBeNull()
  })

  it('preserves the session when password change fails', async () => {
    vi.mocked(authApi.login).mockResolvedValue(loginResult)
    vi.mocked(authApi.changePassword).mockRejectedValue(new Error('wrong old password'))
    const store = useAuthStore()
    await store.login('user@example.com', 'password1')

    await expect(store.changePassword('WrongPassword1', 'NewPassword456')).rejects.toThrow()
    expect(store.accessToken).toBe('access-1')
    expect(store.refreshToken).toBe('refresh-1')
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
