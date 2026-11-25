import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  CreateTaskPayload,
  Paginated,
  TaskCancelled,
  TaskCreated,
  TaskDetail,
  TaskListItem,
  TaskStatus,
} from '@/types/api'

export const taskApi = {
  create(payload: CreateTaskPayload, idempotencyKey?: string): Promise<TaskCreated> {
    return unwrap<TaskCreated>(
      http.post<ApiEnvelope<TaskCreated>>('/tasks', payload, {
        headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      }),
    )
  },

  list(
    status?: TaskStatus,
    page = 1,
    pageSize = 20,
  ): Promise<Paginated<TaskListItem>> {
    return unwrap<Paginated<TaskListItem>>(
      http.get<ApiEnvelope<Paginated<TaskListItem>>>('/tasks', {
        params: { page, page_size: pageSize, ...(status ? { status } : {}) },
      }),
    )
  },

  get(id: string): Promise<TaskDetail> {
    return unwrap<TaskDetail>(http.get<ApiEnvelope<TaskDetail>>(`/tasks/${id}`))
  },

  cancel(id: string): Promise<TaskCancelled> {
    return unwrap<TaskCancelled>(
      http.post<ApiEnvelope<TaskCancelled>>(`/tasks/${id}/cancel`),
    )
  },
}