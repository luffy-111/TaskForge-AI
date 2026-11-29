import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import TokenUsageCard from '@/components/app/TokenUsageCard.vue'

describe('TokenUsageCard', () => {
  it('shows real zero values as zero', () => {
    const wrapper = mount(TokenUsageCard, {
      props: { usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 }, runNumber: 1 },
    })
    expect(wrapper.find('[data-token="prompt_tokens"]').attributes('data-token-value')).toBe('0')
    expect(wrapper.find('[data-token="total_tokens"]').text()).toContain('0')
    expect(wrapper.text()).toContain('运行 #1')
  })

  it('shows null counters as unknown rather than zero', () => {
    const wrapper = mount(TokenUsageCard, {
      props: { usage: { prompt_tokens: null, completion_tokens: null, total_tokens: null } },
    })
    expect(wrapper.find('[data-token="prompt_tokens"]').attributes('data-token-value')).toBe(
      'unknown',
    )
    expect(wrapper.text()).toContain('未知')
    expect(wrapper.text()).not.toMatch(/^\s*0\s*$/)
  })

  it('shows a missing usage object as unavailable', () => {
    const wrapper = mount(TokenUsageCard, { props: { usage: null } })
    expect(wrapper.text()).toContain('后端未提供本次运行的 Token 用量')
    expect(wrapper.text()).toContain('不是任务全生命周期汇总')
  })

  it('labels values as the selected run, not task lifetime totals', () => {
    const wrapper = mount(TokenUsageCard, {
      props: {
        usage: { prompt_tokens: 120, completion_tokens: 30, total_tokens: 150 },
        runNumber: 2,
      },
    })
    expect(wrapper.text()).toContain('运行 #2')
    expect(wrapper.text()).toContain('120')
    expect(wrapper.text()).toContain('150')
    expect(wrapper.text()).toContain('不是任务全生命周期汇总')
  })
})
