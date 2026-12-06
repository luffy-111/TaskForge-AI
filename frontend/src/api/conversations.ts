import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  ConversationCreated,
  ConversationDetail,
  ConversationListItem,
  Message,
  PageData,
} from '@/types/api'

export const conversationApi = {
  list(page = 1, pageSize = 20): Promise<PageData<ConversationListItem>> {
    return unwrap<PageData<ConversationListItem>>(
      http.get<ApiEnvelope<PageData<ConversationListItem>>>('/conversations', {
        params: { page, page_size: pageSize },
        silent: true,
      }),
    )
  },

  create(title?: string): Promise<ConversationCreated> {
    return unwrap<ConversationCreated>(
      http.post<ApiEnvelope<ConversationCreated>>('/conversations', title ? { title } : {}, {
        silent: true,
      }),
    )
  },

  get(id: string): Promise<ConversationDetail> {
    return unwrap<ConversationDetail>(
      http.get<ApiEnvelope<ConversationDetail>>(`/conversations/${id}`, { silent: true }),
    )
  },

  async delete(id: string): Promise<void> {
    await http.delete(`/conversations/${id}`, { silent: true })
  },

  /**
   * 后端契约：before 存在时仅使用 page=1（服务端当前未强制校验，
   * 前端必须自行遵守，避免“先过滤再分页”的歧义）。
   */
  listMessages(
    id: string,
    options: { page?: number; pageSize?: number; before?: string } = {},
  ): Promise<PageData<Message>> {
    const { page = 1, pageSize = 50, before } = options
    if (before && page !== 1) {
      throw new Error('before 仅允许与 page=1 一起使用')
    }
    return unwrap<PageData<Message>>(
      http.get<ApiEnvelope<PageData<Message>>>(`/conversations/${id}/messages`, {
        params: { page, page_size: pageSize, ...(before ? { before } : {}) },
        silent: true,
      }),
    )
  },
}
