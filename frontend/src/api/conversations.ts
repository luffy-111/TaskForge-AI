import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  Conversation,
  ConversationCreated,
  Message,
  Paginated,
} from '@/types/api'

export const conversationApi = {
  list(page = 1, pageSize = 20): Promise<Paginated<Conversation>> {
    return unwrap<Paginated<Conversation>>(
      http.get<ApiEnvelope<Paginated<Conversation>>>('/conversations', {
        params: { page, page_size: pageSize },
      }),
    )
  },

  create(title?: string): Promise<ConversationCreated> {
    return unwrap<ConversationCreated>(
      http.post<ApiEnvelope<ConversationCreated>>(
        '/conversations',
        title ? { title } : {},
      ),
    )
  },

  get(id: string): Promise<Conversation> {
    return unwrap<Conversation>(
      http.get<ApiEnvelope<Conversation>>(`/conversations/${id}`),
    )
  },

  listMessages(
    id: string,
    page = 1,
    pageSize = 50,
    before?: string,
  ): Promise<Paginated<Message>> {
    return unwrap<Paginated<Message>>(
      http.get<ApiEnvelope<Paginated<Message>>>(`/conversations/${id}/messages`, {
        params: { page, page_size: pageSize, ...(before ? { before } : {}) },
      }),
    )
  },
}