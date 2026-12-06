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
   * Refresh-only logout：不依赖 Access Token，撤销该 Refresh Token 所属的
   * Session Family。接口对不存在/已过期/已撤销的 Token 返回同样的成功信封。
   */
  logout(refreshToken: string): Promise<null> {
    return unwrap<null>(
      http.post<ApiEnvelope<null>>(
        '/auth/logout',
        { refresh_token: refreshToken },
        { skipAuth: true, skipAuthRefresh: true, silent: true },
      ),
    )
  },

  changePassword(oldPassword: string, newPassword: string): Promise<null> {
    return unwrap<null>(
      http.post<ApiEnvelope<null>>(
        '/auth/password',
        { old_password: oldPassword, new_password: newPassword },
        { skipAuthRefresh: true, silent: true },
      ),
    )
  },
}
