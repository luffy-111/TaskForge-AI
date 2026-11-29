import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError } from 'axios'
import { createPinia, setActivePinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import type { ApprovalDetail, ApprovalListItem, PageData } from '@/types/api'

vi.mock('@/api/approvals', () => ({
  approvalApi: {
    list: vi.fn(),
    get: vi.fn(),
    decide: vi.fn(),
  },
}))

import { approvalApi } from '@/api/approvals'
import { useApprovalStore } from '@/stores/approvals'
import { useAuthStore } from '@/stores/auth'

function page<T>(items: T[], total = items.length, pageNumber = 1, totalPages = 1): PageData<T> {
  return {
    items,
    total,
    page: pageNumber,
    page_size: 100,
    total_pages: totalPages,
  }
}

function item(id: string, taskId = 'task-1', status: ApprovalListItem['status'] = 'pending') {
  return {
    id,
    task_id: taskId,
    title: `工具 ${id} 需要审批`,
    description: '受控测试工具',
    risk_level: 'medium' as const,
    request_data: { tool_name: 'test_approval_tool', value: 'ok' },
    status,
    expires_at: '2026-11-29T07:00:00Z',
    created_at: '2026-11-29T06:00:00Z',
  }
}

function detail(id: string, taskId = 'task-1', status: ApprovalDetail['status'] = 'pending') {
  return {
    ...item(id, taskId, status),
    decided_at: status === 'pending' ? null : '2026-11-29T06:05:00Z',
    decision_reason: null,
  }
}

function httpError(status: number): AxiosError {
  const error = new AxiosError('request failed')
  error.response = {
    status,
    statusText: '',
    headers: {},
    config: { headers: {} },
    data: { code: status, message: 'request failed' },
  } as never
  return error
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(approvalApi.list).mockReset()
  vi.mocked(approvalApi.get).mockReset()
  vi.mocked(approvalApi.decide).mockReset()
  vi.mocked(approvalApi.list).mockResolvedValue(page([]))
})

describe('approval store', () => {
  it('loads the paginated list for the selected status', async () => {
    vi.mocked(approvalApi.list).mockResolvedValue(
      page([item('a-1'), item('a-2', 'task-2')], 42, 2, 3),
    )
    const store = useApprovalStore()
    await store.loadList('pending', 2)
    expect(approvalApi.list).toHaveBeenCalledWith('pending', 2, 20)
    expect(store.listItems).toHaveLength(2)
    expect(store.listTotal).toBe(42)
    expect(store.listPage).toBe(2)
    expect(store.listHasMore).toBe(true)
  })

  it('associates an SSE approval id only when task_id matches', async () => {
    vi.mocked(approvalApi.get).mockResolvedValueOnce(detail('a-1'))
    const store = useApprovalStore()
    await store.loadTaskApproval('task-1', 'a-1')
    expect(store.taskApproval?.id).toBe('a-1')

    vi.mocked(approvalApi.get).mockResolvedValueOnce(detail('a-2', 'other-task'))
    await store.loadTaskApproval('task-1', 'a-2')
    expect(store.taskApproval).toBeNull()
    expect(store.taskApprovalError).toContain('不匹配')
  })

  it('scans bounded pending pages for a reliable task_id association', async () => {
    vi.mocked(approvalApi.list).mockImplementation(async (_status, pageNumber) => {
      if (pageNumber === 1) {
        return page([item('a-1', 'task-9')], 2, 1, 2)
      }
      return page([item('a-2', 'task-1')], 2, 2, 2)
    })
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-2'))
    const store = useApprovalStore()
    await store.loadTaskApproval('task-1')
    expect(approvalApi.list).toHaveBeenCalledTimes(2)
    expect(store.taskApproval?.id).toBe('a-2')
  })

  it('states truncation honestly instead of claiming no approval exists', async () => {
    vi.mocked(approvalApi.list).mockImplementation(async (_status, pageNumber) =>
      page([item(`a-${pageNumber}`, 'task-9')], 1200, pageNumber, 12),
    )
    const store = useApprovalStore()
    await store.loadTaskApproval('task-1')
    expect(approvalApi.list).toHaveBeenCalledTimes(10)
    expect(store.taskApproval).toBeNull()
    expect(store.taskApprovalTruncated).toBe(true)
    expect(store.taskApprovalError).toContain('可能仍有更多记录')
  })

  it('approves through the real API and never claims the tool executed', async () => {
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-1', 'task-1', 'approved'))
    vi.mocked(approvalApi.decide).mockResolvedValue({
      id: 'a-1',
      status: 'approved',
      decided_at: '2026-11-29T06:05:00Z',
    })
    const store = useApprovalStore()
    store.taskApproval = detail('a-1')
    const outcome = await store.decide('a-1', 'approve', '确认')
    expect(approvalApi.decide).toHaveBeenCalledWith('a-1', 'approve', { reason: '确认' })
    expect(outcome.ok).toBe(true)
    expect(outcome.message).toContain('不代表工具已执行')
    expect(store.taskApproval?.status).toBe('approved')
  })

  it('refreshes the real status after a 409 conflict', async () => {
    vi.mocked(approvalApi.decide).mockRejectedValue(httpError(409))
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-1', 'task-1', 'rejected'))
    const store = useApprovalStore()
    store.taskApproval = detail('a-1')
    const outcome = await store.decide('a-1', 'approve')
    expect(outcome.ok).toBe(false)
    expect(outcome.conflict).toBe(true)
    expect(outcome.message).toContain('已刷新最新状态')
    expect(store.taskApproval?.status).toBe('rejected')
  })

  it('prevents duplicate submissions and overlong reasons', async () => {
    let release: (() => void) | undefined
    vi.mocked(approvalApi.decide).mockImplementation(
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({ id: 'a-1', status: 'approved', decided_at: '2026-11-29T06:05:00Z' })
        }),
    )
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-1', 'task-1', 'approved'))
    const store = useApprovalStore()
    const first = store.decide('a-1', 'approve')
    const second = await store.decide('a-2', 'approve')
    expect(second.ok).toBe(false)
    expect(second.message).toContain('正在提交')
    release?.()
    await first

    const longReason = 'x'.repeat(2001)
    const rejected = await store.decide('a-1', 'approve', longReason)
    expect(rejected.ok).toBe(false)
    expect(rejected.message).toContain('2000')
  })

  it('reports a missing approval without inventing success', async () => {
    vi.mocked(approvalApi.decide).mockRejectedValue(httpError(404))
    const store = useApprovalStore()
    const outcome = await store.decide('missing', 'reject')
    expect(outcome.ok).toBe(false)
    expect(outcome.message).toContain('不存在或无权访问')
  })

  it('clears the cached task approval immediately and ignores stale responses', async () => {
    const store = useApprovalStore()
    store.taskApproval = detail('old', 'task-a')

    let resolveOld!: (value: ApprovalDetail) => void
    const old = new Promise<ApprovalDetail>((resolve) => {
      resolveOld = resolve
    })
    vi.mocked(approvalApi.get)
      .mockImplementationOnce(() => old)
      .mockResolvedValueOnce(detail('a-new', 'task-b'))

    const first = store.loadTaskApproval('task-a', 'a-old')
    expect(store.taskApproval).toBeNull()

    const second = store.loadTaskApproval('task-b', 'a-new')
    resolveOld(detail('a-old', 'task-a'))
    await Promise.all([first, second])

    expect(store.taskApproval?.id).toBe('a-new')
    expect(store.taskApproval?.task_id).toBe('task-b')
  })

  it('clears cached approvals when the session token is removed', async () => {
    const auth = useAuthStore()
    auth.accessToken = 'session-token'
    const store = useApprovalStore()
    store.listItems = [item('a-1')]
    store.taskApproval = detail('a-1')

    auth.accessToken = null
    await flushPromises()

    expect(store.listItems).toHaveLength(0)
    expect(store.taskApproval).toBeNull()
  })

  it('reconciles an unknown submission result against authoritative status', async () => {
    vi.mocked(approvalApi.decide).mockRejectedValue(new Error('network interrupted'))
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-1', 'task-1', 'approved'))
    const store = useApprovalStore()
    store.taskApproval = detail('a-1')

    const outcome = await store.decide('a-1', 'approve')

    expect(outcome.ok).toBe(true)
    expect(outcome.message).toContain('权威状态')
    expect(approvalApi.get).toHaveBeenCalledWith('a-1')
    expect(store.taskApproval?.status).toBe('approved')
  })

  it('reports failure when the refreshed status does not confirm the decision', async () => {
    vi.mocked(approvalApi.decide).mockRejectedValue(new Error('network interrupted'))
    vi.mocked(approvalApi.get).mockResolvedValue(detail('a-1', 'task-1', 'pending'))
    const store = useApprovalStore()
    store.taskApproval = detail('a-1')

    const outcome = await store.decide('a-1', 'approve')

    expect(outcome.ok).toBe(false)
    expect(store.taskApproval?.status).toBe('pending')
  })
})
