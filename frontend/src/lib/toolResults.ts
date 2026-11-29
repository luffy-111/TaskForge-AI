import type { ToolCall, ToolResult } from '@/types/api'

export interface ToolCallWithResults {
  call: ToolCall
  /** 同一次工具调用的所有真实 attempt，按 attempt_number 升序。 */
  results: ToolResult[]
  latest: ToolResult | null
}

export interface GroupedToolResults {
  items: ToolCallWithResults[]
  /** 结果存在但对应 ToolCall 未加载/不存在时单独展示，绝不按工具名猜测关联。 */
  orphanResults: ToolResult[]
}

/**
 * 只按后端公开的 `tool_call_id` 关联；不用工具名称或顺序猜测。
 * 同一 ToolCall 的多个 attempt 全部保留。
 */
export function groupToolResults(calls: ToolCall[], results: ToolResult[]): GroupedToolResults {
  const byCall = new Map<string, ToolResult[]>()
  for (const result of results) {
    const list = byCall.get(result.tool_call_id)
    if (list) {
      list.push(result)
    } else {
      byCall.set(result.tool_call_id, [result])
    }
  }

  const known = new Set(calls.map((call) => call.id))
  const items = calls.map((call) => {
    const list = (byCall.get(call.id) ?? []).slice().sort((left, right) => {
      if (left.attempt_number !== right.attempt_number) {
        return left.attempt_number - right.attempt_number
      }
      return left.created_at.localeCompare(right.created_at)
    })
    return { call, results: list, latest: list.at(-1) ?? null }
  })

  const orphanResults = results
    .filter((result) => !known.has(result.tool_call_id))
    .slice()
    .sort((left, right) => left.created_at.localeCompare(right.created_at))

  return { items, orphanResults }
}

export function toolCallAttempts(call: ToolCall, results: ToolResult[]): number {
  if (results.length > 0) {
    return Math.max(...results.map((result) => result.attempt_number))
  }
  return Math.max(call.retry_count + 1, 1)
}
