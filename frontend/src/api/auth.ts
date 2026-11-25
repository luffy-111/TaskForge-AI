import { http, unwrap } from '@/api/client'
import type { ApiEnvelope, LoginResult, RegisterResult, TokenPair } from '@/types/api'

export interface RegisterPayload {
  email: string
  password: string
  nickname?: string
}

export interface LoginPayload {
  email: string
  password: string
}

export const authApi = {
  register(payload: RegisterPayload): Promise<RegisterResult> {
    return unwrap<RegisterResult>(http.post<ApiEnvelope<RegisterResult>>('/auth/register', payload))
  },

  login(payload: LoginPayload): Promise<LoginResult> {
    return unwrap<LoginResult>(http.post<ApiEnvelope<LoginResult>>('/auth/login', payload))
  },

  refresh(refreshToken: string): Promise<TokenPair> {
    return unwrap<TokenPair>(
      http.post<ApiEnvelope<TokenPair>>('/auth/refresh', { refresh_token: refreshToken }),
    )
  },

  logout(refreshToken: string): Promise<null> {
    return unwrap<null>(
      http.post<ApiEnvelope<null>>('/auth/logout', { refresh_token: refreshToken }),
    )
  },
}