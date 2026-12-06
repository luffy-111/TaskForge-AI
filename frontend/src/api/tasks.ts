import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  CreateTaskPayload,
  PageData,
  TaskCancelled,
  TaskCreated,
  TaskDetail,
  TaskListItem,
  TaskStatus,
} from '@/types/api'

export const taskApi = {
  create(payload: CreateTaskPayload, idempotencyKey: string): Promise<TaskCreated> {
    return unwrap<TaskCreated>(
      http.post<ApiEnvelope<TaskCreated>>('/tasks', payload, {
        headers: { 'Idempotency-Key': idempotencyKey },
        silent: true,
      }),
    )
  },

  list(status?: TaskStatus, page = 1, pageSize = 20): Promise<PageData<TaskListItem>> {
    return unwrap<PageData<TaskListItem>>(
      http.get<ApiEnvelope<PageData<TaskListItem>>>('/tasks', {
        params: { page, page_size: pageSize, ...(status ? { status } : {}) },
        silent: true,
      }),
    )
  },

  get(id: string, signal?: AbortSignal): Promise<TaskDetail> {
    return unwrap<TaskDetail>(
      http.get<ApiEnvelope<TaskDetail>>(`/tasks/${id}`, { silent: true, signal }),
    )
  },

  cancel(id: string): Promise<TaskCancelled> {
    return unwrap<TaskCancelled>(
      http.post<ApiEnvelope<TaskCancelled>>(`/tasks/${id}/cancel`, undefined, { silent: true }),
    )
  },

  async delete(id: string): Promise<void> {
    await http.delete(`/tasks/${id}`, { silent: true })
  },
}
