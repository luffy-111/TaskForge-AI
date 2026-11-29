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
    return unwrap<RegisterResult>(
      http.post<ApiEnvelope<RegisterResult>>('/auth/register', payload, {
        skipAuth: true,
        skipAuthRefresh: true,
        silent: true,
      }),
    )
  },

  login(payload: LoginPayload): Promise<LoginResult> {
    return unwrap<LoginResult>(
      http.post<ApiEnvelope<LoginResult>>('/auth/login', payload, {
        skipAuth: true,
        skipAuthRefresh: true,
        silent: true,
      }),
    )
  },

  refresh(refreshToken: string): Promise<TokenPair> {
    return unwrap<TokenPair>(
      http.post<ApiEnvelope<TokenPair>>(
        '/auth/refresh',
        { refresh_token: refreshToken },
        { skipAuth: true, skipAuthRefresh: true, silent: true },
      ),
    )
  },

  /**
   * 退出时本地会先清除 Token，因此显式携带捕获到的 access token；
   * 后端只撤销 refresh session，access token 在到期前仍然有效。
   */
  logout(refreshToken: string, accessToken: string): Promise<null> {
    return unwrap<null>(
      http.post<ApiEnvelope<null>>(
        '/auth/logout',
        { refresh_token: refreshToken },
        {
          skipAuth: true,
          skipAuthRefresh: true,
          silent: true,
          headers: { Authorization: `Bearer ${accessToken}` },
        },
      ),
    )
  },
}
