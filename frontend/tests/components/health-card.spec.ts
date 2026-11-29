import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import HealthCard from '@/components/app/HealthCard.vue'
import { useHealthStore } from '@/stores/health'
import type { HealthSnapshot } from '@/types/api'

vi.mock('@/api/health', () => ({
  healthApi: { ready: vi.fn() },
}))

import { healthApi } from '@/api/health'

function mountHealth(snapshot: HealthSnapshot) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const health = useHealthStore()
  health.snapshot = snapshot
  const wrapper = mount(HealthCard, { global: { plugins: [pinia] } })
  return { wrapper, health }
}

beforeEach(() => {
  vi.mocked(healthApi.ready).mockReset()
})

describe('HealthCard', () => {
  it('separates healthy base services from an unavailable Runtime status', () => {
    const { wrapper } = mountHealth({
      status: 'ready',
      checks: { postgres: 'ok', redis: 'ok', checkpoint: 'disabled' },
      checked_at: Date.now(),
    })
    expect(wrapper.text()).toContain('基础服务正常')
    expect(wrapper.text()).toContain('PostgreSQL')
    expect(wrapper.text()).toContain('Checkpoint')
    expect(wrapper.text()).toContain('未启用')
    expect(wrapper.text()).toContain('不代表基础服务故障')
    expect(wrapper.text()).toContain('Agent Runtime')
    expect(wrapper.text()).toContain('未提供')
    expect(wrapper.text()).toContain('未公开 Agent Runtime 启用状态')
    expect(wrapper.get('[data-runtime-status]').attributes('data-runtime-status')).toBe(
      'not_provided',
    )
    wrapper.unmount()
  })

  it('shows degraded base services while keeping Runtime unknown', () => {
    const { wrapper } = mountHealth({
      status: 'degraded',
      checks: { postgres: 'ok', redis: 'unavailable', checkpoint: 'disabled' },
      checked_at: Date.now(),
    })
    expect(wrapper.text()).toContain('基础服务降级')
    expect(wrapper.text()).toContain('Redis')
    expect(wrapper.text()).toContain('不可用')
    expect(wrapper.text()).toContain('未提供')
    expect(wrapper.get('[data-health-status]').attributes('data-health-status')).toBe('degraded')
    wrapper.unmount()
  })

  it('refreshes base health without inferring Runtime state', async () => {
    const { wrapper, health } = mountHealth({
      status: 'ready',
      checks: { postgres: 'ok', redis: 'ok', checkpoint: 'disabled' },
      checked_at: Date.now(),
    })
    const refresh = vi.spyOn(health, 'refresh').mockResolvedValue()
    await wrapper.get('[aria-label="刷新系统状态"]').trigger('click')
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('未提供')
    wrapper.unmount()
  })
})
