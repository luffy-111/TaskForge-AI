import { http, unwrap } from '@/api/client'
import type {
  ApiEnvelope,
  ExecutionStep,
  PageData,
  RunDetail,
  RunListItem,
  ToolCall,
  ToolResult,
} from '@/types/api'

export const runApi = {
  listForTask(
    taskId: string,
    page = 1,
    pageSize = 20,
    signal?: AbortSignal,
  ): Promise<PageData<RunListItem>> {
    return unwrap<PageData<RunListItem>>(
      http.get<ApiEnvelope<PageData<RunListItem>>>(`/tasks/${taskId}/runs`, {
        params: { page, page_size: pageSize },
        silent: true,
        signal,
      }),
    )
  },

  get(runId: string, signal?: AbortSignal): Promise<RunDetail> {
    return unwrap<RunDetail>(
      http.get<ApiEnvelope<RunDetail>>(`/runs/${runId}`, { silent: true, signal }),
    )
  },

  listSteps(
    runId: string,
    planVersion?: number,
    page = 1,
    pageSize = 100,
    signal?: AbortSignal,
  ): Promise<PageData<ExecutionStep>> {
    return unwrap<PageData<ExecutionStep>>(
      http.get<ApiEnvelope<PageData<ExecutionStep>>>(`/runs/${runId}/steps`, {
        params: {
          page,
          page_size: pageSize,
          ...(planVersion ? { plan_version: planVersion } : {}),
        },
        silent: true,
        signal,
      }),
    )
  },

  listToolCalls(
    runId: string,
    page = 1,
    pageSize = 20,
    signal?: AbortSignal,
  ): Promise<PageData<ToolCall>> {
    return unwrap<PageData<ToolCall>>(
      http.get<ApiEnvelope<PageData<ToolCall>>>(`/runs/${runId}/tool-calls`, {
        params: { page, page_size: pageSize },
        silent: true,
        signal,
      }),
    )
  },

  listToolResults(
    runId: string,
    toolCallId?: string,
    page = 1,
    pageSize = 100,
    signal?: AbortSignal,
  ): Promise<PageData<ToolResult>> {
    return unwrap<PageData<ToolResult>>(
      http.get<ApiEnvelope<PageData<ToolResult>>>(`/runs/${runId}/tool-results`, {
        params: {
          page,
          page_size: pageSize,
          ...(toolCallId ? { tool_call_id: toolCallId } : {}),
        },
        silent: true,
        signal,
      }),
    )
  },
}
