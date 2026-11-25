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

export interface Paginated<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface Conversation {
  id: string
  title: string
  message_count: number
  last_message_at: string | null
  created_at: string
  updated_at: string
}

export interface ConversationCreated {
  id: string
  title: string
  created_at: string
}

export type MessageRole = 'user' | 'assistant' | 'system'
export type ContentType = 'text' | 'markdown'

export interface Message {
  id: string
  role: MessageRole
  content: string
  content_type: ContentType
  created_at: string
}

export type TaskStatus =
  | 'pending'
  | 'running'
  | 'waiting_approval'
  | 'completed'
  | 'failed'
  | 'cancelled'

export interface TaskCreated {
  id: string
  objective: string
  status: TaskStatus
  created_at: string
}

export interface TaskListItem {
  id: string
  objective: string
  status: TaskStatus
  total_tokens: number
  created_at: string
  completed_at: string | null
}

export type CostStatus =
  | 'unknown'
  | 'unpriced'
  | 'estimated'
  | 'actual'

export interface TaskDetail {
  id: string
  objective: string
  status: TaskStatus
  final_answer: string | null
  total_tokens: number
  total_cost: string | null
  cost_status: CostStatus
  created_at: string
  started_at: string | null
  completed_at: string | null
}

export interface TaskCancelled {
  id: string
  status: TaskStatus
}

export interface CreateTaskPayload {
  objective: string
  conversation_id?: string
  attachment_ids?: string[]
  config?: Record<string, unknown>
}