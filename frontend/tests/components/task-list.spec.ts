import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { PageData, TaskListItem } from '@/types/api'

vi.mock('@/api/tasks', () => ({
  taskApi: {
    list: vi.fn(),
    cancel: vi.fn(),
    delete: vi.fn(),
    create: vi.fn(),
    get: vi.fn(),
  },
}))

import { taskApi } from '@/api/tasks'
import TaskList from '@/views/TaskList.vue'
import { useTaskListStore } from '@/stores/taskList'
import { formatDateTime } from '@/lib/format'

const tasks: TaskListItem[] = [
  {
    id: '11111111-1111-4111-8111-111111111111',
    objective: '整理本周 AI 行业动态并输出摘要',
    status: 'running',
    total_tokens: 0,
    created_at: '2026-11-29T06:00:00Z',
    completed_at: null,
  },
  {
    id: '22222222-2222-4222-8222-222222222222',
    objective: '对比向量数据库选型',
    status: 'completed',
    total_tokens: 0,
    created_at: '2026-11-28T06:00:00Z',
    completed_at: '2026-11-28T07:00:00Z',
  },
]

function page(items: TaskListItem[]): PageData<TaskListItem> {
  return {
    items,
    total: items.length,
    page: 1,
    page_size: 20,
    total_pages: 1,
  }
}

async function mountTaskList() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(TaskList, {
    global: {
      plugins: [pinia],
      stubs: { RouterLink: true },
    },
  })
  await flushPromises()
  return { wrapper, store: useTaskListStore() }
}

beforeEach(() => {
  vi.mocked(taskApi.list).mockReset()
  vi.mocked(taskApi.list).mockResolvedValue(page(tasks))
})

describe('TaskList view', () => {
  it('renders real task data, Chinese statuses and pagination', async () => {
    const { wrapper, store } = await mountTaskList()
    expect(taskApi.list).toHaveBeenCalledWith(undefined, 1, 20)
    expect(store.items).toHaveLength(2)
    expect(wrapper.text()).toContain('整理本周 AI 行业动态并输出摘要')
    expect(wrapper.text()).toContain('执行中')
    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('第 1–2 条，共 2 条')
    // Task.total_tokens is not a reliable execution metric, so it is not shown as 0.
    expect(wrapper.text()).not.toContain('0 Token')
    expect(wrapper.text()).toContain('结束时间')
    expect(wrapper.text()).not.toContain('完成时间')
    wrapper.unmount()
  })

  it('maps every backend task status to Chinese without raw enum values', async () => {
    const statuses = [
      'pending',
      'running',
      'waiting_approval',
      'completed',
      'failed',
      'cancelled',
    ] as const
    const labels = ['待执行', '执行中', '等待审批', '已完成', '执行失败', '已取消']
    vi.mocked(taskApi.list).mockResolvedValue(
      page(
        statuses.map((status, index) => ({
          ...tasks[0]!,
          id: `status-${index}`,
          objective: `状态 ${index}`,
          status,
        })),
      ),
    )
    const { wrapper } = await mountTaskList()
    for (const label of labels) {
      expect(wrapper.text()).toContain(label)
    }
    for (const raw of statuses) {
      expect(wrapper.text()).not.toContain(raw)
    }
    wrapper.unmount()
  })

  it('keeps view as the primary mobile action and cancel as secondary', async () => {
    const { wrapper } = await mountTaskList()
    const view = wrapper.get('[data-mobile-action="view"]')
    expect(view.classes()).toContain('bg-primary')
    const cancel = wrapper.get('[data-mobile-action="cancel"]')
    expect(cancel.classes()).toContain('text-destructive')
    expect(cancel.classes()).not.toContain('flex-1')
    wrapper.unmount()
  })

  it('shows a cancelled task using the backend terminal end time, never created_at', async () => {
    const cancelled: TaskListItem = {
      id: '33333333-3333-4333-8333-333333333333',
      objective: '已取消任务',
      status: 'cancelled',
      total_tokens: 0,
      created_at: '2026-11-29T06:00:00Z',
      completed_at: '2026-11-29T08:30:00Z',
    }
    vi.mocked(taskApi.list).mockResolvedValue(page([cancelled]))
    const { wrapper } = await mountTaskList()
    const row = wrapper.get('tbody tr')
    const cells = row.findAll('td')
    expect(row.text()).toContain('已取消')
    expect(cells[2]?.text()).toBe(formatDateTime(cancelled.created_at))
    expect(cells[3]?.text()).toBe(formatDateTime(cancelled.completed_at))
    expect(cells[3]?.text()).not.toBe(cells[2]?.text())
    wrapper.unmount()
  })

  it('shows an em dash when a terminal task has no end timestamp', async () => {
    const cancelled: TaskListItem = {
      id: '44444444-4444-4444-8444-444444444444',
      objective: '无结束时间任务',
      status: 'cancelled',
      total_tokens: 0,
      created_at: '2026-11-29T06:00:00Z',
      completed_at: null,
    }
    vi.mocked(taskApi.list).mockResolvedValue(page([cancelled]))
    const { wrapper } = await mountTaskList()
    const row = wrapper.get('tbody tr')
    const cells = row.findAll('td')
    expect(cells[3]?.text()).toBe('—')
    wrapper.unmount()
  })

  it('keeps long objectives clamped in both desktop and mobile layouts', async () => {
    const longTask: TaskListItem = { ...tasks[0]!, objective: '很长的任务目标'.repeat(100) }
    vi.mocked(taskApi.list).mockResolvedValue(page([longTask]))
    const { wrapper } = await mountTaskList()
    expect(wrapper.find('tbody .line-clamp-2').exists()).toBe(true)
    expect(wrapper.find('ul .line-clamp-3').exists()).toBe(true)
    wrapper.unmount()
  })

  it('passes the selected status filter to the backend', async () => {
    const { wrapper } = await mountTaskList()
    const runningChip = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === '执行中')
    expect(runningChip).toBeTruthy()
    await runningChip!.trigger('click')
    await flushPromises()

    expect(taskApi.list).toHaveBeenLastCalledWith('running', 1, 20)
    wrapper.unmount()
  })

  it('shows an honest empty state when the API returns no tasks', async () => {
    vi.mocked(taskApi.list).mockResolvedValue(page([]))
    const { wrapper } = await mountTaskList()
    expect(wrapper.text()).toContain('还没有任务')
    expect(wrapper.text()).toContain('创建第一个任务')
    wrapper.unmount()
  })

  it('shows a retryable Chinese error when loading fails', async () => {
    vi.mocked(taskApi.list).mockRejectedValue(new Error('network'))
    const { wrapper, store } = await mountTaskList()
    expect(store.error).toBe('任务列表加载失败，请稍后重试。')
    expect(wrapper.text()).toContain('加载失败')
    expect(wrapper.text()).toContain('任务列表加载失败，请稍后重试。')
    expect(wrapper.get('[role="alert"]')).toBeTruthy()
    // A failed first load is unknown, not a real zero count.
    expect(wrapper.get('[data-task-total]').text()).toBe('—')
    expect(wrapper.text()).not.toContain('还没有任务')
    wrapper.unmount()
  })

  it('opens the creation dialog with idempotency messaging', async () => {
    const { wrapper } = await mountTaskList()
    const createButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim().includes('新建任务'))
    await createButton!.trigger('click')
    await flushPromises()

    expect(document.body.textContent).toContain('任务目标')
    expect(document.body.textContent).toContain('Idempotency-Key')
    expect(document.body.textContent).toContain('网络重试不会重复创建任务')
    wrapper.unmount()
  })
})

describe('TaskList delete lifecycle', () => {
  it('offers delete only for terminal tasks and never fake-removes on failure', async () => {
    vi.mocked(taskApi.delete).mockRejectedValue(new Error('network down'))
    const { wrapper, store } = await mountTaskList()
    expect(wrapper.findAll('[data-mobile-action="delete"]')).toHaveLength(1)
    expect(wrapper.get('[data-mobile-action="delete"]').text()).toContain('删除任务')

    const result = await store.remove('22222222-2222-4222-8222-222222222222')
    expect(result.ok).toBe(false)
    expect(taskApi.delete).toHaveBeenCalledWith('22222222-2222-4222-8222-222222222222')
    expect(store.items).toHaveLength(2)
    wrapper.unmount()
  })

  it('refreshes the authoritative list after a successful delete', async () => {
    vi.mocked(taskApi.delete).mockResolvedValue(undefined)
    vi.mocked(taskApi.list)
      .mockResolvedValueOnce(page(tasks))
      .mockResolvedValueOnce(page([tasks[0]!]))
    const { store } = await mountTaskList()
    const result = await store.remove('22222222-2222-4222-8222-222222222222')
    expect(result.ok).toBe(true)
    expect(store.items).toHaveLength(1)
    expect(store.deletingId).toBeNull()
  })
})
