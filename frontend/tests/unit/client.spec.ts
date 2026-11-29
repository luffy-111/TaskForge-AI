import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  AxiosError,
  AxiosHeaders,
  type AxiosAdapter,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from 'axios'
import type { AxiosInstance } from 'axios'

type ClientModule = typeof import('@/api/client')

let client: ClientModule
let http: AxiosInstance
let token: string

interface Envelope<T> {
  code: number
  message: string
  data: T
}

function ok<T>(config: InternalAxiosRequestConfig, data: T): AxiosResponse<Envelope<T>> {
  return {
    data: { code: 0, message: 'ok', data },
    status: 200,
    statusText: 'OK',
    headers: new AxiosHeaders(),
    config,
  }
}

function unauthorized(config: InternalAxiosRequestConfig): AxiosError {
  const response: AxiosResponse = {
    data: { code: 40102, message: 'expired' },
    status: 401,
    statusText: 'Unauthorized',
    headers: new AxiosHeaders(),
    config,
  }
  return new AxiosError('unauthorized', 'ERR_BAD_REQUEST', config, undefined, response)
}

function headerValue(config: InternalAxiosRequestConfig, name: string): string | undefined {
  return AxiosHeaders.from(config.headers).get(name)?.toString()
}

beforeEach(async () => {
  vi.resetModules()
  client = await import('@/api/client')
  http = client.http
  token = 'access-old'
})

describe('HTTP client authentication', () => {
  it('injects the in-memory Bearer token', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => ok(config, { ok: true }))
    http.defaults.adapter = adapter
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession: vi.fn(async () => null),
      onAuthFailure: vi.fn(),
      onError: vi.fn(),
    })

    await http.get('/tasks')
    expect(headerValue(adapter.mock.calls[0]![0], 'Authorization')).toBe('Bearer access-old')
  })

  it('refreshes once for concurrent 401s and retries GET with the new token', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      if (headerValue(config, 'Authorization') === 'Bearer access-new') {
        return ok(config, { ok: true })
      }
      throw unauthorized(config)
    })
    http.defaults.adapter = adapter
    const refreshSession = vi.fn(async () => {
      await new Promise((resolve) => setTimeout(resolve, 5))
      token = 'access-new'
      return token
    })
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession,
      onAuthFailure: vi.fn(),
      onError: vi.fn(),
    })

    const [first, second] = await Promise.all([http.get('/tasks'), http.get('/tasks')])
    expect(first.data.data).toEqual({ ok: true })
    expect(second.data.data).toEqual({ ok: true })
    expect(refreshSession).toHaveBeenCalledTimes(1)
    expect(adapter).toHaveBeenCalledTimes(4)
  })

  it('does not replay non-idempotent POST after a refresh', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      throw unauthorized(config)
    })
    http.defaults.adapter = adapter
    const refreshSession = vi.fn(async () => {
      token = 'access-new'
      return token
    })
    const onError = vi.fn()
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession,
      onAuthFailure: vi.fn(),
      onError,
    })

    await expect(http.post('/tasks', { objective: 'x' })).rejects.toBeInstanceOf(AxiosError)
    expect(refreshSession).toHaveBeenCalledTimes(1)
    expect(adapter).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledWith('登录状态已更新，请重新提交本次操作。')
  })

  it('retries POST when an Idempotency-Key is present', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      if (headerValue(config, 'Authorization') === 'Bearer access-new') {
        return ok(config, { id: 'task-1' })
      }
      throw unauthorized(config)
    })
    http.defaults.adapter = adapter
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession: vi.fn(async () => {
        token = 'access-new'
        return token
      }),
      onAuthFailure: vi.fn(),
      onError: vi.fn(),
    })

    const response = await http.post(
      '/tasks',
      { objective: 'x' },
      {
        headers: { 'Idempotency-Key': 'key-1' },
      },
    )
    expect(response.data.data).toEqual({ id: 'task-1' })
    expect(adapter).toHaveBeenCalledTimes(2)
  })

  it('never refreshes on the login endpoint', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      throw unauthorized(config)
    })
    http.defaults.adapter = adapter
    const refreshSession = vi.fn(async () => 'new')
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession,
      onAuthFailure: vi.fn(),
      onError: vi.fn(),
    })

    await expect(http.post('/auth/login', { email: 'a', password: 'b' })).rejects.toBeTruthy()
    expect(refreshSession).not.toHaveBeenCalled()
  })

  it('clears the session once when refresh fails', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      throw unauthorized(config)
    })
    http.defaults.adapter = adapter
    const onAuthFailure = vi.fn()
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession: vi.fn(async () => null),
      onAuthFailure,
      onError: vi.fn(),
    })

    await expect(http.get('/tasks')).rejects.toBeTruthy()
    expect(onAuthFailure).toHaveBeenCalledTimes(1)
  })

  it('suppresses errors for silent requests and maps network failures otherwise', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => {
      throw new AxiosError('network', 'ERR_NETWORK', config)
    })
    http.defaults.adapter = adapter
    const onError = vi.fn()
    client.configureHttp({
      getAccessToken: () => token,
      refreshSession: vi.fn(async () => null),
      onAuthFailure: vi.fn(),
      onError,
    })

    await expect(http.get('/tasks', { silent: true })).rejects.toBeTruthy()
    expect(onError).not.toHaveBeenCalled()
    await expect(http.get('/tasks')).rejects.toBeTruthy()
    expect(onError).toHaveBeenCalledWith('无法连接服务，请检查网络或稍后重试。')
  })

  it('unwraps the standard response envelope', async () => {
    const adapter = vi.fn<AxiosAdapter>(async (config) => ok(config, { value: 42 }))
    http.defaults.adapter = adapter
    const result = await client.unwrap<{ value: number }>(http.get('/anything'))
    expect(result).toEqual({ value: 42 })
  })
})
