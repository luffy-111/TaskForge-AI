import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import FinalAnswerCard from '@/components/app/FinalAnswerCard.vue'
import type { TaskDetail } from '@/types/api'
import { STRUCTURED_RAW } from '../fixtures/structured-answer'

function task(overrides: Partial<TaskDetail> = {}): TaskDetail {
  return {
    id: 'task-1',
    objective: '计算 (128 * 36) + 579',
    status: 'completed',
    final_answer: '# 结果\n\n最终值为 5187。\n\n```json\n{"value": 5187}\n```',
    total_tokens: 0,
    total_cost: null,
    cost_status: 'unknown',
    created_at: '2026-11-29T06:00:00Z',
    started_at: '2026-11-29T06:00:01Z',
    completed_at: '2026-11-29T06:01:00Z',
    ...overrides,
  }
}

describe('FinalAnswerCard', () => {
  it('renders a completed task answer as safe markdown', () => {
    const wrapper = mount(FinalAnswerCard, { props: { task: task() } })
    expect(wrapper.find('[data-final-answer="present"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('最终值为 5187')
    expect(wrapper.find('h1').text()).toBe('结果')
    expect(wrapper.find('pre code').exists()).toBe(true)
  })

  it('does not render raw HTML or scripts from the answer', () => {
    const wrapper = mount(FinalAnswerCard, {
      props: { task: task({ final_answer: '<script>alert(1)</script>[x](javascript:alert(1))' }) },
    })
    expect(wrapper.html()).not.toContain('<script>alert(1)</script>')
    expect(wrapper.html()).not.toContain('href="javascript:')
  })

  it('copies the original complete answer', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = mount(FinalAnswerCard, { props: { task: task() } })
    const button = wrapper.findAll('button').find((item) => item.text().includes('复制原始回答'))
    expect(button).toBeTruthy()
    await button!.trigger('click')
    expect(writeText).toHaveBeenCalledWith(task().final_answer)
  })

  it('copies readable task results separately from the raw answer', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = mount(FinalAnswerCard, {
      props: { task: task({ final_answer: STRUCTURED_RAW }) },
    })
    const buttons = wrapper.findAll('button')
    const readable = buttons.find((item) => item.text().includes('复制任务结果'))
    const raw = buttons.find((item) => item.text().includes('复制原始回答'))
    expect(readable).toBeTruthy()
    expect(raw).toBeTruthy()

    await readable!.trigger('click')
    expect(writeText).toHaveBeenLastCalledWith(
      'calculator 的真实持久化结果为 5187。\n\ncalculator 返回 5187，计算正确。',
    )
    await raw!.trigger('click')
    expect(writeText).toHaveBeenLastCalledWith(STRUCTURED_RAW)
  })

  it('keeps Markdown structure when copying a plain Markdown result', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = mount(FinalAnswerCard, { props: { task: task() } })
    const readable = wrapper.findAll('button').find((item) => item.text().includes('复制任务结果'))
    await readable!.trigger('click')
    expect(writeText).toHaveBeenCalledWith(task().final_answer)
  })

  it('does not offer copy actions when there is no final answer', () => {
    const wrapper = mount(FinalAnswerCard, {
      props: { task: task({ final_answer: null }) },
    })
    expect(wrapper.find('[data-final-answer-actions]').exists()).toBe(false)
    expect(wrapper.findAll('button')).toHaveLength(0)
  })

  it('does not fabricate an answer for failed, cancelled or unfinished tasks', () => {
    const failed = mount(FinalAnswerCard, {
      props: { task: task({ status: 'failed', final_answer: '不应展示' }) },
    })
    expect(failed.find('[data-final-answer="absent"]').exists()).toBe(true)
    expect(failed.text()).toContain('任务执行失败')
    expect(failed.text()).not.toContain('不应展示')

    const cancelled = mount(FinalAnswerCard, {
      props: { task: task({ status: 'cancelled', final_answer: null }) },
    })
    expect(cancelled.text()).toContain('任务已取消')

    const running = mount(FinalAnswerCard, {
      props: { task: task({ status: 'running', final_answer: null }) },
    })
    expect(running.text()).toContain('任务尚未进入终态')
  })

  it('handles a completed task with a missing answer honestly', () => {
    const wrapper = mount(FinalAnswerCard, {
      props: { task: task({ final_answer: null }) },
    })
    expect(wrapper.text()).toContain('后端未返回最终回答')
  })
})
