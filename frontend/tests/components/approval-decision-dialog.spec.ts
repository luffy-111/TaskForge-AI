import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ApprovalDecisionDialog from '@/components/app/ApprovalDecisionDialog.vue'
import type { ApprovalDetail } from '@/types/api'

function approval(status: ApprovalDetail['status']): ApprovalDetail {
  return {
    id: 'approval-1',
    task_id: 'task-1',
    title: '写入工作区文件',
    description: '工具请求写入文件',
    risk_level: 'medium',
    request_data: { tool_name: 'test_approval_tool', path: '/workspace/out.md' },
    status,
    expires_at: '2026-12-03T08:00:00Z',
    created_at: '2026-12-03T07:00:00Z',
    decided_at: status === 'pending' ? null : '2026-12-03T07:05:00Z',
    decision_reason: null,
  }
}

function mountDialog(
  status: ApprovalDetail['status'],
  options: { submitting?: boolean; decision?: 'approve' | 'reject' } = {},
) {
  return mount(ApprovalDecisionDialog, {
    props: {
      open: true,
      decision: options.decision ?? 'approve',
      approval: approval(status),
      submitting: options.submitting ?? false,
      error: null,
    },
    attachTo: document.body,
  })
}

function buttons(): HTMLButtonElement[] {
  return [...document.querySelectorAll('button')]
}

function buttonWithText(text: string): HTMLButtonElement | undefined {
  return buttons().find((button) => button.textContent?.includes(text))
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('ApprovalDecisionDialog', () => {
  it('confirms a pending approval explicitly', async () => {
    const wrapper = mountDialog('pending')
    await nextTick()
    const confirm = buttonWithText('确认批准')
    expect(confirm).toBeTruthy()
    confirm!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(wrapper.emitted('confirm')).toHaveLength(1)
    wrapper.unmount()
  })

  it('cannot resubmit an already processed or expired approval', async () => {
    const wrapper = mountDialog('approved')
    await nextTick()
    expect(document.body.textContent).toContain('该审批已处理或已过期，不能再次提交')
    expect(buttonWithText('确认批准')).toBeUndefined()
    expect(wrapper.emitted('confirm')).toBeUndefined()
    wrapper.unmount()
  })

  it('blocks a second submit while the first request is in flight', async () => {
    const wrapper = mountDialog('pending', { submitting: true })
    await nextTick()
    const confirm = buttonWithText('确认批准') as HTMLButtonElement | undefined
    expect(confirm).toBeTruthy()
    expect(confirm!.disabled).toBe(true)
    confirm!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(wrapper.emitted('confirm')).toBeUndefined()
    wrapper.unmount()
  })
})
