import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import StructuredFinalAnswer from '@/components/app/StructuredFinalAnswer.vue'
import FinalAnswerCard from '@/components/app/FinalAnswerCard.vue'
import { parseFinalAnswer } from '@/lib/finalAnswer'
import type { TaskDetail } from '@/types/api'
import { STRUCTURED_RAW } from '../fixtures/structured-answer'

function structured() {
  const parsed = parseFinalAnswer(STRUCTURED_RAW)
  if (!parsed) {
    throw new Error('fixture must parse')
  }
  return parsed
}

function task(finalAnswer: string | null, status: TaskDetail['status'] = 'completed'): TaskDetail {
  return {
    id: 'task-1',
    objective: '计算 (128 * 36) + 579',
    status,
    final_answer: finalAnswer,
    total_tokens: 0,
    total_cost: null,
    cost_status: 'unknown',
    created_at: '2026-11-29T06:00:00Z',
    started_at: '2026-11-29T06:00:01Z',
    completed_at: '2026-11-29T06:01:00Z',
  }
}

describe('StructuredFinalAnswer', () => {
  it('renders result, verification and collapsible raw JSON', () => {
    const wrapper = mount(StructuredFinalAnswer, {
      props: { answer: structured(), raw: STRUCTURED_RAW },
    })
    expect(wrapper.text()).toContain('任务结果')
    expect(wrapper.text()).toContain('calculator 的真实持久化结果为 5187。')
    expect(wrapper.text()).toContain('验证通过')
    expect(wrapper.text()).toContain('2 / 2 项检查通过')
    expect(wrapper.text()).toContain('calculator')
    expect(wrapper.text()).toContain('5187')
    expect(wrapper.find('[data-final-answer-json]').exists()).toBe(true)
    expect(wrapper.find('[data-final-answer-json]').text()).toContain('"stage": "03-c-verified"')
  })

  it('copies the original complete answer, not a reconstructed subset', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const wrapper = mount(FinalAnswerCard, { props: { task: task(STRUCTURED_RAW) } })
    const button = wrapper.findAll('button').find((item) => item.text().includes('复制原始回答'))
    expect(button).toBeTruthy()
    await button!.trigger('click')
    expect(writeText).toHaveBeenCalledWith(STRUCTURED_RAW)
  })

  it('does not execute malicious HTML from structured fields', () => {
    const answer = structured()
    answer.verification.summary = '<script>alert(1)</script>'
    answer.verification.answerBasis = ['<img src=x onerror=alert(1)>']
    const wrapper = mount(StructuredFinalAnswer, {
      props: { answer, raw: JSON.stringify(answer) },
    })
    expect(wrapper.html()).not.toContain('<script>alert(1)</script>')
    expect(wrapper.find('script').exists()).toBe(false)
    expect(wrapper.text()).toContain('<script>alert(1)</script>')
  })

  it('shows failed checks honestly', () => {
    const answer = structured()
    answer.verification.status = 'failed'
    answer.verification.checks = [
      { code: 'tool_evidence_complete', passed: false, message: '缺少工具证据' },
    ]
    const wrapper = mount(StructuredFinalAnswer, {
      props: { answer, raw: JSON.stringify(answer) },
    })
    expect(wrapper.text()).toContain('验证未通过')
    expect(wrapper.text()).toContain('0 / 1 项检查通过')
    expect(wrapper.text()).toContain('缺少工具证据')
  })
})

describe('FinalAnswerCard structured integration', () => {
  it('prefers the structured view for the real Finalize JSON', () => {
    const wrapper = mount(FinalAnswerCard, { props: { task: task(STRUCTURED_RAW) } })
    expect(wrapper.find('[data-final-answer="present"]').exists()).toBe(true)
    expect(wrapper.find('[data-final-answer-json]').exists()).toBe(true)
    expect(wrapper.text()).toContain('5187')
    expect(wrapper.text()).toContain('任务级最终回答')
  })

  it('falls back to safe Markdown for unknown JSON or plain text', () => {
    const unknown = JSON.stringify({ value: 5187 })
    const wrapper = mount(FinalAnswerCard, { props: { task: task(unknown) } })
    expect(wrapper.find('[data-final-answer-json]').exists()).toBe(false)
    expect(wrapper.find('[data-markdown-body]').exists()).toBe(true)
    expect(wrapper.text()).toContain('5187')

    const plain = mount(FinalAnswerCard, { props: { task: task('普通文本回答') } })
    expect(plain.find('[data-markdown-body]').exists()).toBe(true)
    expect(plain.text()).toContain('普通文本回答')
  })
})
