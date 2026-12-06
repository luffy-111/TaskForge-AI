import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/api/conversations', () => ({
  conversationApi: {
    list: vi.fn(),
    delete: vi.fn(),
  },
}))

import { conversationApi } from '@/api/conversations'
import ConversationManageDialog from '@/components/app/ConversationManageDialog.vue'

const page = {
  items: [
    {
      id: 'conv-1',
      title: '待删除会话',
      message_count: 2,
      last_message_at: '2026-12-06T10:00:00Z',
      created_at: '2026-12-06T09:00:00Z',
      updated_at: '2026-12-06T10:00:00Z',
    },
  ],
  total: 1,
  page: 1,
  page_size: 100,
  total_pages: 1,
}

function button(text: string): HTMLButtonElement {
  return [...document.querySelectorAll('button')].find((item) =>
    item.textContent?.includes(text),
  ) as HTMLButtonElement
}

async function mountDialog() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const wrapper = mount(ConversationManageDialog, {
    props: { open: true },
    global: { plugins: [pinia] },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.mocked(conversationApi.list).mockReset()
  vi.mocked(conversationApi.delete).mockReset()
  vi.mocked(conversationApi.list).mockResolvedValue(page)
})

describe('ConversationManageDialog', () => {
  it('requires confirmation before deleting and refreshes after success', async () => {
    vi.mocked(conversationApi.delete).mockResolvedValue(undefined)
    const wrapper = await mountDialog()
    expect(document.body.textContent).toContain('待删除会话')
    button('删除').click()
    await flushPromises()
    expect(conversationApi.delete).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('确认删除')
    button('确认删除').click()
    await flushPromises()
    expect(conversationApi.delete).toHaveBeenCalledWith('conv-1')
    expect(conversationApi.list).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('keeps the conversation visible when deletion fails', async () => {
    vi.mocked(conversationApi.delete).mockRejectedValue(new Error('network down'))
    const wrapper = await mountDialog()
    button('删除').click()
    await flushPromises()
    button('确认删除').click()
    await flushPromises()
    expect(conversationApi.delete).toHaveBeenCalledWith('conv-1')
    expect(document.body.textContent).toContain('待删除会话')
    wrapper.unmount()
  })
})
