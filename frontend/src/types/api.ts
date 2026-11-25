export interface ApiEnvelope<T> {
  code: number
  message: string
  data: T
  details?: Record<string, unknown>
}

export interface UserPublic {
  id: string
  email: string
  nickname: string | null
  created_at: string
}

export interface TokenPair {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface LoginResult extends TokenPair {
  user: UserPublic
}

export interface RegisterResult {
  id: string
  email: string
  nickname: string | null
  created_at: string
}