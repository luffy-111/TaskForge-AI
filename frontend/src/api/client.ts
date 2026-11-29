import axios, {
  AxiosError,
  AxiosHeaders,
  type AxiosInstance,
  type InternalAxiosRequestConfig,
} from 'axios'
import type { ApiEnvelope } from '@/types/api'
import { errorMessage } from '@/lib/errors'

export interface HttpConfiguration {
  getAccessToken: () => string | null
  refreshSession: () => Promise<string | null>
  onAuthFailure: () => void
  onError: (message: string) => void
}

const baseURL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'

/** SSE Transport 必须复用同一 API 前缀；仅路径，不含令牌。 */
export const API_BASE_URL = baseURL

export const http: AxiosInstance = axios.create({
  baseURL,
  timeout: 30000,
  headers: { 'Content-Type': 'application/json' },
})

let accessTokenProvider: () => string | null = () => null
let refreshHandler: (() => Promise<string | null>) | null = null
let authFailureHandler: () => void = () => undefined
let errorHandler: (message: string) => void = () => undefined

let refreshPromise: Promise<string | null> | null = null
let authFailureNotified = false

export function configureHttp(options: HttpConfiguration): void {
  accessTokenProvider = options.getAccessToken
  refreshHandler = options.refreshSession
  authFailureHandler = options.onAuthFailure
  errorHandler = options.onError
}

function isAuthRecoveryExcluded(url: string | undefined): boolean {
  if (!url) {
    return false
  }
  return (
    url.includes('/auth/login') || url.includes('/auth/register') || url.includes('/auth/refresh')
  )
}

function hasIdempotencyKey(config: InternalAxiosRequestConfig): boolean {
  const headers = AxiosHeaders.from(config.headers)
  return headers.has('Idempotency-Key')
}

/**
 * 只对可安全重放的请求做认证恢复后的重试：
 * GET/HEAD/OPTIONS，或带 Idempotency-Key 的 POST。
 */
function canRetryAfterRefresh(config: InternalAxiosRequestConfig): boolean {
  const method = (config.method ?? 'get').toLowerCase()
  if (method === 'get' || method === 'head' || method === 'options') {
    return true
  }
  return method === 'post' && hasIdempotencyKey(config)
}

async function refreshOnce(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = Promise.resolve()
      .then(() => (refreshHandler ? refreshHandler() : null))
      .catch(() => null)
      .finally(() => {
        refreshPromise = null
      })
  }
  const token = await refreshPromise
  if (token) {
    authFailureNotified = false
  } else if (!authFailureNotified) {
    authFailureNotified = true
    authFailureHandler()
  }
  return token
}

http.interceptors.request.use((config) => {
  if (!config.skipAuth) {
    const token = accessTokenProvider()
    if (token) {
      config.headers.set('Authorization', `Bearer ${token}`)
    }
  }
  return config
})

http.interceptors.response.use(
  (response) => {
    // 任意一次成功请求都意味着会话已恢复；允许下一次失效再次触发全局登出。
    authFailureNotified = false
    return response
  },
  async (error: AxiosError<unknown>) => {
    const config = error.config
    const status = error.response?.status

    if (
      status === 401 &&
      config &&
      !config._authRetried &&
      !config.skipAuthRefresh &&
      !isAuthRecoveryExcluded(config.url)
    ) {
      config._authRetried = true
      const token = await refreshOnce()
      if (token) {
        if (canRetryAfterRefresh(config)) {
          const headers = AxiosHeaders.from(config.headers)
          headers.set('Authorization', `Bearer ${token}`)
          config.headers = headers
          return http.request(config)
        }
        if (!config.silent) {
          errorHandler('登录状态已更新，请重新提交本次操作。')
        }
      }
      return Promise.reject(error)
    }

    if (!config?.silent) {
      errorHandler(errorMessage(error))
    }
    return Promise.reject(error)
  },
)

export async function unwrap<T>(request: Promise<{ data: ApiEnvelope<T> }>): Promise<T> {
  const response = await request
  return response.data.data
}
