import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { approvalApi } from '@/api/approvals'
import { errorMessage, isAxiosError } from '@/lib/errors'
import { useAuthStore } from '@/stores/auth'
import type { ApprovalDetail, ApprovalListItem, ApprovalStatus } from '@/types/api'

const LIST_PAGE_SIZE = 20
const TASK_SCAN_PAGE_SIZE = 100
const TASK_SCAN_MAX_PAGES = 10

export interface DecisionOutcome {
  ok: boolean
  message: string
  conflict?: boolean
}

export const useApprovalStore = defineStore('approvals', () => {
  const auth = useAuthStore()
  const listStatus = ref<ApprovalStatus>('pending')
  const listItems = ref<ApprovalListItem[]>([])
  const listTotal = ref(0)
  const listPage = ref(1)
  const listPageSize = ref(LIST_PAGE_SIZE)
  const listTotalPages = ref(0)
  const listLoading = ref(false)
  const listError = ref<string | null>(null)

  const detail = ref<ApprovalDetail | null>(null)
  const detailLoading = ref(false)
  const detailError = ref<string | null>(null)

  const taskApproval = ref<ApprovalDetail | null>(null)
  const taskApprovalLoading = ref(false)
  const taskApprovalError = ref<string | null>(null)
  const taskApprovalTruncated = ref(false)

  const decidingId = ref<string | null>(null)
  const decisionError = ref<string | null>(null)

  // 请求代际：慢响应不得覆盖后来切换的状态页或记录。
  let listRequest = 0
  let detailRequest = 0
  let taskApprovalRequest = 0

  const listHasMore = computed(() => listPage.value < listTotalPages.value)
  const listIsEmpty = computed(() => !listLoading.value && listItems.value.length === 0)

  async function loadList(status: ApprovalStatus = listStatus.value, page = 1): Promise<void> {
    const request = ++listRequest
    listStatus.value = status
    listLoading.value = true
    listError.value = null
    try {
      const data = await approvalApi.list(status, page, LIST_PAGE_SIZE)
      if (request !== listRequest) {
        return
      }
      listItems.value = data.items
      listTotal.value = data.total
      listPage.value = data.page
      listTotalPages.value = data.total_pages
      listPageSize.value = data.page_size
    } catch (cause) {
      if (request !== listRequest) {
        return
      }
      listError.value = errorMessage(cause, '审批列表加载失败，请稍后重试。')
    } finally {
      if (request === listRequest) {
        listLoading.value = false
      }
    }
  }

  function selectListStatus(status: ApprovalStatus): void {
    void loadList(status, 1)
  }

  async function nextListPage(): Promise<void> {
    if (!listHasMore.value || listLoading.value) {
      return
    }
    await loadList(listStatus.value, listPage.value + 1)
  }

  async function loadDetail(id: string): Promise<ApprovalDetail | null> {
    const request = ++detailRequest
    detail.value = null
    detailLoading.value = true
    detailError.value = null
    try {
      const data = await approvalApi.get(id)
      if (request !== detailRequest) {
        return null
      }
      detail.value = data
      return data
    } catch (cause) {
      if (request !== detailRequest) {
        return null
      }
      detail.value = null
      detailError.value = errorMessage(cause, '审批详情加载失败，请稍后重试。')
      return null
    } finally {
      if (request === detailRequest) {
        detailLoading.value = false
      }
    }
  }

  function clearDetail(): void {
    detail.value = null
    detailError.value = null
  }

  /**
   * 关联指定任务的审批。
   *
   * 优先使用 SSE approval_requested 提供的 approval_id，并校验 task_id；
   * 否则对有界 pending 分页按 task_id 匹配。公开列表不支持任务过滤，因此
   * 超过扫描上限时明确标记“可能还有更多”，不宣称不存在审批。
   */
  async function loadTaskApproval(taskId: string, approvalId?: string | null): Promise<void> {
    const request = ++taskApprovalRequest
    const current = (): boolean => request === taskApprovalRequest
    // 切换任务/用户时必须立即清空旧记录，不能在加载期间继续展示上一条审批。
    taskApproval.value = null
    taskApprovalLoading.value = true
    taskApprovalError.value = null
    taskApprovalTruncated.value = false
    try {
      if (approvalId) {
        const data = await approvalApi.get(approvalId)
        if (!current()) {
          return
        }
        if (data.task_id !== taskId) {
          taskApproval.value = null
          taskApprovalError.value = '审批记录与当前任务不匹配，未展示该记录。'
          return
        }
        taskApproval.value = data
        return
      }

      let found: ApprovalListItem | undefined
      let scanned = 0
      let total = 0
      let page = 1
      while (page <= TASK_SCAN_MAX_PAGES) {
        const data = await approvalApi.list('pending', page, TASK_SCAN_PAGE_SIZE)
        if (!current()) {
          return
        }
        total = data.total
        scanned += data.items.length
        found = data.items.find((item) => item.task_id === taskId)
        if (found || page >= data.total_pages) {
          break
        }
        page += 1
      }
      if (!found) {
        taskApproval.value = null
        taskApprovalTruncated.value = scanned < total
        if (taskApprovalTruncated.value) {
          taskApprovalError.value =
            '已检查最近 ' + scanned + ' 条待审批记录，未找到当前任务的审批；可能仍有更多记录。'
        }
        return
      }
      const data = await approvalApi.get(found.id)
      if (!current()) {
        return
      }
      if (data.task_id !== taskId) {
        taskApproval.value = null
        taskApprovalError.value = '审批记录与当前任务不匹配，未展示该记录。'
        return
      }
      taskApproval.value = data
    } catch (cause) {
      if (!current()) {
        return
      }
      taskApproval.value = null
      taskApprovalError.value = errorMessage(cause, '审批信息加载失败，请稍后重试。')
    } finally {
      if (current()) {
        taskApprovalLoading.value = false
      }
    }
  }

  function clearTaskApproval(): void {
    taskApproval.value = null
    taskApprovalError.value = null
    taskApprovalTruncated.value = false
  }

  function applyDecision(status: ApprovalStatus, decidedAt: string | null): void {
    if (detail.value && detail.value.id === decidingId.value) {
      detail.value = { ...detail.value, status, decided_at: decidedAt }
    }
    if (taskApproval.value && taskApproval.value.id === decidingId.value) {
      taskApproval.value = { ...taskApproval.value, status, decided_at: decidedAt }
    }
    listItems.value = listItems.value.map((item) =>
      item.id === decidingId.value ? { ...item, status } : item,
    )
  }

  async function refreshAfterDecision(id: string): Promise<void> {
    const fresh = await approvalApi.get(id).catch(() => null)
    if (fresh) {
      if (detail.value?.id === id) {
        detail.value = fresh
      }
      if (taskApproval.value?.id === id) {
        taskApproval.value = fresh
      }
      listItems.value = listItems.value.map((item) =>
        item.id === id ? { ...item, status: fresh.status } : item,
      )
    }
    await loadList(listStatus.value, 1)
  }

  function decisionLabel(decision: 'approve' | 'reject'): string {
    return decision === 'approve' ? '批准' : '拒绝'
  }

  async function decide(
    id: string,
    decision: 'approve' | 'reject',
    reason = '',
  ): Promise<DecisionOutcome> {
    if (decidingId.value !== null) {
      return { ok: false, message: '正在提交另一个审批决策，请稍候。' }
    }
    const trimmed = reason.trim()
    if (trimmed.length > 2000) {
      return { ok: false, message: '决策备注不能超过 2000 个字符。' }
    }
    decidingId.value = id
    decisionError.value = null
    try {
      const result = await approvalApi.decide(id, decision, trimmed ? { reason: trimmed } : {})
      applyDecision(result.status, result.decided_at)
      await refreshAfterDecision(id)
      return {
        ok: true,
        message:
          decision === 'approve'
            ? `审批已${decisionLabel(decision)}；授权成功不代表工具已执行，Agent 恢复后以最新执行记录为准。`
            : `审批已${decisionLabel(decision)}；任务后续状态以 Runtime 与权威数据为准。`,
      }
    } catch (cause) {
      if (isAxiosError(cause) && cause.response?.status === 409) {
        await refreshAfterDecision(id)
        const message = '该审批已被处理或已过期，已刷新最新状态。'
        decisionError.value = message
        return { ok: false, conflict: true, message }
      }
      if (isAxiosError(cause) && cause.response?.status === 404) {
        const message = '审批不存在或无权访问。'
        decisionError.value = message
        return { ok: false, message }
      }
      // 网络中断时提交结果未知：重新读取一次真实状态，避免用户误以为决策未生效。
      await refreshAfterDecision(id)
      const expected = decision === 'approve' ? 'approved' : 'rejected'
      const confirmed =
        detail.value?.id === id
          ? detail.value.status
          : taskApproval.value?.id === id
            ? taskApproval.value.status
            : null
      if (confirmed === expected) {
        return {
          ok: true,
          message: `审批已${decisionLabel(decision)}；提交响应中断，已按权威状态确认。`,
        }
      }
      const message = errorMessage(cause, `审批${decisionLabel(decision)}失败，请稍后重试。`)
      decisionError.value = message
      return { ok: false, message }
    } finally {
      decidingId.value = null
    }
  }

  function reset(): void {
    listRequest += 1
    detailRequest += 1
    taskApprovalRequest += 1
    listStatus.value = 'pending'
    listItems.value = []
    listTotal.value = 0
    listPage.value = 1
    listTotalPages.value = 0
    listLoading.value = false
    listError.value = null
    clearDetail()
    clearTaskApproval()
    decidingId.value = null
    decisionError.value = null
  }

  // 退出登录/Token 清空后不得保留上一账户的审批列表或任务审批缓存。
  watch(
    () => auth.accessToken,
    (token) => {
      if (!token) {
        reset()
      }
    },
  )

  watch(
    () => auth.sessionEpoch,
    () => reset(),
  )

  return {
    listStatus,
    listItems,
    listTotal,
    listPage,
    listPageSize,
    listTotalPages,
    listLoading,
    listError,
    listHasMore,
    listIsEmpty,
    detail,
    detailLoading,
    detailError,
    taskApproval,
    taskApprovalLoading,
    taskApprovalError,
    taskApprovalTruncated,
    decidingId,
    decisionError,
    loadList,
    selectListStatus,
    nextListPage,
    loadDetail,
    clearDetail,
    loadTaskApproval,
    clearTaskApproval,
    decide,
    reset,
  }
})
