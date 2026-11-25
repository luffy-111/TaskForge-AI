import axios, { AxiosError, type AxiosInstance } from 'axios'
import { ElMessage } from 'element-plus'
import type { ApiEnvelope } from '@/types/api'

const baseURL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'

export const http: AxiosInstance = axios.create({
  baseURL,
  timeout: 30000,
  headers: { 'Content-Type': 'application/json' },
})

let accessTokenProvider: () => string | null = () => null
let unauthorizedHandler: () => void = () => undefined

export function configureHttp(options: {
  getAccessToken: () => string | null
  onUnauthorized: () => void
}): void {
  accessTokenProvider = options.getAccessToken
  unauthorizedHandler = options.onUnauthorized
}

http.interceptors.request.use((config) => {
  const token = accessTokenProvider()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

http.interceptors.response.use(
  (response) => response,
  (error: AxiosError<ApiEnvelope<unknown>>) => {
    const payload = error.response?.data
    const message = payload?.message ?? '请求失败，请稍后重试'
    ElMessage.error(message)
    if (error.response?.status === 401) {
      unauthorizedHandler()
    }
    return Promise.reject(error)
  },
)

export async function unwrap<T>(request: Promise<{ data: ApiEnvelope<T> }>): Promise<T> {
  const response = await request
  return response.data.data
}