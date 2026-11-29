import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ThemeToggle from '@/components/app/ThemeToggle.vue'
import StatusBadge from '@/components/app/StatusBadge.vue'
import AppPagination from '@/components/app/AppPagination.vue'
import { useThemeStore } from '@/stores/theme'

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

describe('ThemeToggle', () => {
  it('exposes three accessible modes and applies the selected theme', async () => {
    const wrapper = mount(ThemeToggle)
    const radios = wrapper.findAll('[role="radio"]')
    expect(radios).toHaveLength(3)
    expect(radios.map((radio) => radio.attributes('aria-label'))).toEqual([
      '浅色模式',
      '深色模式',
      '跟随系统',
    ])

    await wrapper.get('[aria-label="深色模式"]').trigger('click')
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(localStorage.getItem('taskforge.theme')).toBe('dark')
    expect(wrapper.get('[aria-label="深色模式"]').attributes('aria-checked')).toBe('true')

    await wrapper.get('[aria-label="浅色模式"]').trigger('click')
    expect(document.documentElement.classList.contains('dark')).toBe(false)
    expect(localStorage.getItem('taskforge.theme')).toBe('light')
  })

  it('reflects the stored mode on mount', () => {
    localStorage.setItem('taskforge.theme', 'dark')
    const store = useThemeStore()
    store.init()
    const wrapper = mount(ThemeToggle)
    expect(wrapper.get('[aria-label="深色模式"]').attributes('aria-checked')).toBe('true')
  })

  it('supports arrow-key navigation with a roving tabindex', async () => {
    const wrapper = mount(ThemeToggle, { attachTo: document.body })
    const systemRadio = wrapper.get<HTMLButtonElement>('[aria-label="跟随系统"]')
    expect(systemRadio.attributes('tabindex')).toBe('0')
    ;(systemRadio.element as HTMLElement).focus()
    await systemRadio.trigger('keydown', { key: 'ArrowLeft' })

    expect(wrapper.get('[aria-label="深色模式"]').attributes('aria-checked')).toBe('true')
    expect(wrapper.get('[aria-label="深色模式"]').attributes('tabindex')).toBe('0')
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    wrapper.unmount()
  })
})

describe('StatusBadge', () => {
  it('renders Chinese labels for all status families', () => {
    const cases = [
      { status: 'running', kind: 'task' as const, label: '执行中' },
      { status: 'waiting_approval', kind: 'run' as const, label: '等待审批' },
      { status: 'skipped', kind: 'step' as const, label: '已跳过' },
      { status: 'uncertain', kind: 'tool' as const, label: '结果未知' },
      { status: 'expired', kind: 'approval' as const, label: '已过期' },
      { status: 'critical', kind: 'risk' as const, label: '严重风险' },
    ]
    for (const item of cases) {
      const wrapper = mount(StatusBadge, { props: { status: item.status, kind: item.kind } })
      expect(wrapper.text()).toContain(item.label)
      expect(wrapper.attributes('aria-label')).toBe(`状态：${item.label}`)
    }
  })

  it('falls back to a Chinese unknown label', () => {
    const wrapper = mount(StatusBadge, { props: { status: 'mystery', kind: 'task' } })
    expect(wrapper.text()).toContain('未知状态')
    expect(wrapper.text()).not.toContain('mystery')
  })
})

describe('AppPagination', () => {
  it('reports the visible range and disables boundary controls', async () => {
    const wrapper = mount(AppPagination, {
      props: {
        page: 1,
        totalPages: 3,
        total: 45,
        pageSize: 20,
        pageSizeOptions: [10, 20, 50],
      },
    })
    expect(wrapper.text()).toContain('第 1–20 条，共 45 条')
    expect(wrapper.text()).toContain('第 1 / 3 页')
    expect(wrapper.get('[aria-label="上一页"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[aria-label="下一页"]').attributes('disabled')).toBeUndefined()

    await wrapper.get('[aria-label="下一页"]').trigger('click')
    expect(wrapper.emitted('update:page')?.[0]).toEqual([2])
  })
})
