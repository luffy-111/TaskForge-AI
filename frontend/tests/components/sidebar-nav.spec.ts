import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import SidebarNav from '@/components/app/SidebarNav.vue'
import { useAuthStore } from '@/stores/auth'

const Empty = { template: '<div />' }

async function mountSidebar(path = '/tasks') {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.user = {
    id: 'user-1',
    email: 'user@example.com',
    nickname: '测试用户',
    created_at: '2026-01-01T00:00:00Z',
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: Empty },
      { path: '/tasks', name: 'tasks', component: Empty },
      { path: '/approvals', name: 'approvals', component: Empty },
      { path: '/agents', name: 'agents', component: Empty },
      { path: '/knowledge', name: 'knowledge', component: Empty },
      { path: '/logs', name: 'logs', component: Empty },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(SidebarNav, {
    global: { plugins: [pinia, router] },
  })
  return { wrapper, router }
}

beforeEach(() => {
  localStorage.clear()
})

describe('SidebarNav', () => {
  it('renders the full Chinese navigation and marks the active route', async () => {
    const { wrapper } = await mountSidebar('/tasks')
    const text = wrapper.text()
    for (const label of ['总览', '任务管理', 'Agent 引擎', '人工审批', '知识库', '执行日志']) {
      expect(text).toContain(label)
    }
    expect(text).toContain('即将开放')
    expect(text).toContain('实时执行 · 人工审批')
    expect(text).not.toContain('04-C-3')
    const active = wrapper.findAll('a').find((link) => link.attributes('aria-current') === 'page')
    expect(active?.text()).toContain('任务管理')
    wrapper.unmount()
  })

  it('shows the current user without persisting tokens', async () => {
    const { wrapper } = await mountSidebar('/')
    expect(wrapper.text()).toContain('测试用户')
    expect(wrapper.text()).toContain('user@example.com')
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    wrapper.unmount()
  })
})
