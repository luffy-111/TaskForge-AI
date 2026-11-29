import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import RealtimeEvents from '@/components/app/RealtimeEvents.vue'
import type { RecentRealtimeEvent } from '@/stores/runStream'

function event(id: number, name: RecentRealtimeEvent['event']): RecentRealtimeEvent {
  return { id, event: name, receivedAt: Date.UTC(2026, 10, 29, 13, 33, id % 60) }
}

describe('RealtimeEvents', () => {
  it('renders only the public events it is given, in order', () => {
    const wrapper = mount(RealtimeEvents, {
      props: {
        events: [
          event(4, 'task_started'),
          event(9, 'approval_requested'),
          event(12, 'plan_created'),
        ],
      },
    })

    const rows = wrapper.findAll('[data-event-id]')
    expect(rows).toHaveLength(3)
    expect(rows.map((row) => row.attributes('data-event-id'))).toEqual(['4', '9', '12'])
    expect(rows.map((row) => row.attributes('data-event-name'))).toEqual([
      'task_started',
      'approval_requested',
      'plan_created',
    ])
    expect(wrapper.text()).toContain('任务开始')
    expect(wrapper.text()).toContain('请求人工审批')
    expect(wrapper.text()).toContain('计划已创建')
  })

  it('defaults to following the latest event and can pause/resume', async () => {
    const wrapper = mount(RealtimeEvents, {
      props: { events: [event(4, 'task_started')] },
    })
    const card = wrapper.get('[data-realtime-events]')
    const toggle = wrapper.get('[data-follow-toggle]')

    expect(card.attributes('data-follow')).toBe('on')
    expect(toggle.attributes('aria-pressed')).toBe('true')
    expect(toggle.text()).toContain('跟随最新')

    await toggle.trigger('click')
    expect(card.attributes('data-follow')).toBe('off')
    expect(toggle.attributes('aria-pressed')).toBe('false')
    expect(toggle.text()).toContain('已暂停跟随')

    await toggle.trigger('click')
    expect(card.attributes('data-follow')).toBe('on')
  })

  it('states that realtime events never replace authoritative REST data', () => {
    const wrapper = mount(RealtimeEvents, {
      props: { events: [event(4, 'task_started')] },
    })
    expect(wrapper.text()).toContain('以权威')
    expect(wrapper.text()).toContain('最近 100 条')
  })
})
