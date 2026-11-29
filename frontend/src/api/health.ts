import axios from 'axios'
import type { ApiEnvelope, ApiErrorBody, HealthSnapshot } from '@/types/api'

const healthBaseURL = import.meta.env.VITE_HEALTH_BASE_URL ?? ''

const healthHttp = axios.create({
  baseURL: healthBaseURL,
  timeout: 6000,
})

interface ReadyData {
  status: string
  checks?: Record<string, string>
}

export const healthApi = {
  async ready(): Promise<HealthSnapshot> {
    try {
      const response = await healthHttp.get<ApiEnvelope<ReadyData>>('/health/ready')
      return {
        status: 'ready',
        checks: response.data.data.checks ?? {},
        checked_at: Date.now(),
      }
    } catch (error) {
      if (
        axios.isAxiosError<ApiErrorBody & { details?: { checks?: Record<string, string> } }>(error)
      ) {
        const body = error.response?.data
        const checks =
          body && typeof body === 'object' && body.details && typeof body.details === 'object'
            ? (body.details.checks ?? {})
            : {}
        if (error.response?.status === 503) {
          return { status: 'degraded', checks, checked_at: Date.now() }
        }
      }
      return { status: 'unreachable', checks: {}, checked_at: Date.now() }
    }
  },
}

export type { HealthSnapshot }
